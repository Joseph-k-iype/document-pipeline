import pytest
from postgres_test_support import postgres_test_url

from knowledge_docs import DocumentClient
from knowledge_docs.contracts import ProcessingContext
from knowledge_docs.errors import SecurityPolicyError
from knowledge_docs.intelligence.openrouter import Completion
from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
from knowledge_docs.runtime.extensions import RuntimeAdapters
from knowledge_docs.runtime.security import Principal


class Executor:
    def process(self, payload, *, timeout_seconds, **kwargs):
        return DocumentClient().process(payload, **kwargs)


class Model:
    capabilities = {"model": "fake", "embedding_model": None, "dimensions": None}
    calls = 0
    on_call = None

    async def complete_json(self, system, user, schema, *, context):
        self.calls += 1
        if self.on_call:
            self.on_call()
        return Completion(content={"entities": [], "assertions": []}, model="fake")


def runtime_fixture(tmp_path, *, policy=None, ledger_clock=None):
    from knowledge_docs.runtime.ledger import Ledger

    model = Model()
    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime")),
        adapters=RuntimeAdapters(
            ledger=Ledger(postgres_test_url("runtime"), clock=ledger_clock),
            model=model,
            executor=Executor(),
            host_policy=policy,
        ),
    )
    actor = Principal(tenant_id="t", actor_id="operator", roles=["operator"])
    ontology = runtime.import_ontology(
        {
            "name": "test",
            "content": "<https://ex/Company> a <http://www.w3.org/2002/07/owl#Class> .",
        },
        actor,
    )
    job = runtime.submit_files(
        [("a.txt", "text/plain", b"Sensitive Acme facts.")],
        actor,
        ontology_version_id=ontology["version_id"],
        allow_external_processing=True,
    )[0]
    return runtime, model, actor, job


def test_revoked_queued_source_never_reaches_provider(tmp_path):
    runtime, model, actor, job = runtime_fixture(tmp_path)
    runtime.authorization.set_acl(job["document_id"], tenant="t", readers=[])
    runtime.run_pending()
    assert model.calls == 0
    assert runtime._get("job", job["id"], actor)["payload"]["state"] == "failed"


def test_revoked_result_cannot_be_accepted(tmp_path):
    runtime, model, actor, job = runtime_fixture(tmp_path)
    model.on_call = lambda: runtime.authorization.set_acl(
        job["document_id"], tenant="t", readers=[]
    )
    runtime.run_pending()
    assert model.calls == 1
    assert runtime._get("job", job["id"], actor)["payload"]["state"] == "failed"
    assert runtime.ledger.list("extraction_window", tenant="t") == []
    assert runtime.ledger.list("candidates", tenant="t") == []


def test_current_host_model_policy_overrides_captured_consent(tmp_path):
    class Policy:
        permitted = True

        def require_authoring(self, principal, corpus_id):
            pass

        def processing_context(
            self, principal, *, document_ids, corpus_id, allow_external_requested
        ):
            return ProcessingContext(
                tenant_id=principal.tenant_id,
                actor_id=principal.actor_id,
                workspace_id="w",
                corpus_id=corpus_id,
                source_policy_ref="live",
                allow_external_processing=allow_external_requested and self.permitted,
                allowed_models=["fake"] if self.permitted else [],
            )

    policy = Policy()
    runtime, model, actor, job = runtime_fixture(tmp_path, policy=policy)
    policy.permitted = False
    runtime.run_pending()
    assert model.calls == 0
    assert runtime._get("job", job["id"], actor)["payload"]["state"] == "failed"


@pytest.mark.asyncio
async def test_revocation_between_windows_stops_subsequent_calls(tmp_path):
    from knowledge_docs.intelligence.extraction import Extractor
    from knowledge_docs.ontology import OntologyBundle

    runtime, model, actor, job = runtime_fixture(tmp_path)
    model.on_call = lambda: runtime.authorization.set_acl(
        job["document_id"], tenant="t", readers=[]
    )
    document = DocumentClient().parse(
        b"Acme " * 100, media_type="text/plain", document_id=job["document_id"]
    )
    bundle = OntologyBundle.model_validate(
        runtime._get("ontology", runtime.ledger.list("ontology", tenant="t")[0]["id"], actor)[
            "payload"
        ]
    )
    guarded = runtime._provider_for(actor, document_ids=[job["document_id"]], allow_external=True)
    with pytest.raises(SecurityPolicyError):
        await Extractor(guarded, window_chars=128, concurrency=1).extract(
            document, bundle, context=runtime.context(actor, allow_external=True)
        )
    assert model.calls == 1


@pytest.mark.asyncio
async def test_openrouter_reauthorizes_before_http_retry(tmp_path):
    import httpx

    from knowledge_docs.errors import SecurityPolicyError
    from knowledge_docs.intelligence.openrouter import OpenRouter, OpenRouterConfig

    runtime, model, actor, job = runtime_fixture(tmp_path)
    calls = []

    def respond(request):
        calls.append(request.url.path)
        runtime.authorization.set_acl(job["document_id"], tenant="t", readers=[])
        return httpx.Response(429, json={"error": {"code": 429}})

    runtime.provider = OpenRouter(
        OpenRouterConfig(api_key="fixture", model="fake", max_attempts=2),
        transport=httpx.MockTransport(respond),
    )
    guarded = runtime._provider_for(actor, document_ids=[job["document_id"]], allow_external=True)
    with pytest.raises(SecurityPolicyError):
        await guarded.complete_json(
            "system", "source", {}, context=runtime.context(actor, allow_external=True)
        )
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_guarded_provider_cannot_bypass_exhausted_fleet_capacity(tmp_path):
    from knowledge_docs.errors import ResourceLimitError
    from knowledge_docs.runtime.scheduling import DistributedProviderAdmission

    runtime, model, actor, job = runtime_fixture(tmp_path)
    runtime.provider_admission = DistributedProviderAdmission(
        runtime.ledger,
        global_limit=1,
        tenant_limit=1,
        model_limit=1,
        wait_seconds=0.01,
    )
    guarded = runtime._provider_for(actor, document_ids=[job["document_id"]], allow_external=True)
    async with runtime.provider_admission.permit(tenant_id="other", model="fake"):
        with pytest.raises(ResourceLimitError):
            await guarded.complete_json(
                "system", "source", {}, context=runtime.context(actor, allow_external=True)
            )
    assert model.calls == 0
    await guarded.complete_json(
        "system", "source", {}, context=runtime.context(actor, allow_external=True)
    )
    assert model.calls == 1


@pytest.mark.asyncio
async def test_openrouter_retry_requires_live_fleet_permit(tmp_path):
    import httpx

    from knowledge_docs.errors import ConflictError
    from knowledge_docs.intelligence.openrouter import OpenRouter, OpenRouterConfig
    from knowledge_docs.runtime.scheduling import DistributedProviderAdmission

    current = [100.0]
    runtime, _, actor, job = runtime_fixture(tmp_path, ledger_clock=lambda: current[0])
    runtime.provider_admission = DistributedProviderAdmission(
        runtime.ledger,
        global_limit=1,
        tenant_limit=1,
        model_limit=1,
        lease_seconds=1,
    )
    calls = []

    def respond(request):
        calls.append(request.url.path)
        current[0] = 102.0
        return httpx.Response(429, json={"error": {"code": 429}})

    runtime.provider = OpenRouter(
        OpenRouterConfig(api_key="fixture", model="fake", max_attempts=2),
        transport=httpx.MockTransport(respond),
    )
    guarded = runtime._provider_for(actor, document_ids=[job["document_id"]], allow_external=True)
    with pytest.raises(ConflictError):
        await guarded.complete_json(
            "system", "source", {}, context=runtime.context(actor, allow_external=True)
        )
    assert len(calls) == 1
