"""The local and durable orchestrators must call the same isolated stage APIs."""

import pytest
from postgres_test_support import postgres_test_url

from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
from knowledge_docs.runtime.security import Principal
from knowledge_docs.runtime.stages import StageRequest


def test_document_stage_envelopes_name_actual_resource_boundaries():
    for name, resource in [
        ("route", "native"),
        ("route_assist", "model"),
        ("prepare", "layout"),
        ("extract", "model"),
        ("integrate", "graph"),
        ("activate", "native"),
    ]:
        request = StageRequest(
            tenant_id="t", operation_id="job", stage=name, resource_class=resource
        )
        assert request.stage == name


def test_preparation_is_reusable_without_extracting_integrating_or_activating(tmp_path):
    from knowledge_docs.runtime.document_stages import DocumentStageRunner

    runtime = DocumentRuntime(
        RuntimeSettings(
            data_dir=tmp_path,
            parser_configuration={"bridges": [], "native_layout": False},
            database_url=postgres_test_url("runtime"),
        )
    )
    principal = Principal(tenant_id="t", actor_id="author", roles=["curator"])
    job = runtime.submit_files(
        [("source.txt", "text/plain", b"Keep the accepted source for seven years.")], principal
    )[0]
    runner = DocumentStageRunner(runtime)
    route = runner.run(
        StageRequest(tenant_id="t", actor_id="author", operation_id=job["id"], stage="route"),
        principal,
    )
    assert route.next_resource_class == "native"
    prepared = runner.run(
        StageRequest(tenant_id="t", actor_id="author", operation_id=job["id"], stage="prepare"),
        principal,
    )
    assert prepared.artifact and "seven years" not in prepared.model_dump_json()
    assert (
        runtime.ledger.get("document", job["document_id"], tenant="t")["payload"]["status"]
        == "prepared"
    )
    runtime.executor.process = lambda *a, **k: pytest.fail("accepted preparation was recomputed")
    assert (
        runner.run(
            StageRequest(tenant_id="t", actor_id="author", operation_id=job["id"], stage="prepare"),
            principal,
        )
        == prepared
    )
    assert runtime.ledger.get("job", job["id"], tenant="t")["payload"]["state"] != "complete"
    revoked = principal.model_copy(update={"roles": ["viewer"]})
    with pytest.raises(Exception, match="role|author|curator|operator"):
        runner.run(
            StageRequest(tenant_id="t", actor_id="author", operation_id=job["id"], stage="prepare"),
            revoked,
        )


def test_local_coordinator_uses_independent_stage_claims_and_reconciles_missing_receipt(tmp_path):
    runtime = DocumentRuntime(
        RuntimeSettings(
            data_dir=tmp_path,
            parser_configuration={"bridges": [], "native_layout": False},
            database_url=postgres_test_url("runtime"),
        )
    )
    principal = Principal(tenant_id="t", actor_id="author", roles=["curator"])
    job = runtime.submit_files(
        [("source.txt", "text/plain", b"A staged local source.")], principal
    )[0]
    runtime.run_pending()
    stages = runtime.ledger.list("document_stage", tenant="t")
    assert {row["payload"]["stage"] for row in stages} == {
        "route",
        "prepare",
        "extract",
        "integrate",
        "activate",
    }
    for row in stages:
        assert row["payload"]["artifact"]["sha256"]
        assert runtime.ledger.get("work_checkpoint", row["id"], tenant="t") is None
    accepted = runtime._get("document", job["document_id"], principal)
    old = runtime._get("job", job["id"], principal)
    runtime.ledger.put("job", job["id"], {**old["payload"], "state": "running"}, tenant="t")
    # Capture-to-receipt repair must never repeat parsing or integration.
    runtime.executor.process = lambda *a, **k: pytest.fail("accepted document parsed again")
    claim = runtime.ledger.acquire_claim(
        "repair-operation", tenant="t", kind="repair", owner="repair"
    )
    runtime._execution.claim = claim
    runtime._execute_job(
        {"id": job["id"], "tenant": "t", "owner": claim.owner, "fence": claim.fence},
        claim.owner,
        principal=principal,
    )
    assert runtime._get("job", job["id"], principal)["payload"]["state"] == "complete"
    assert runtime._get("document", job["document_id"], principal) == accepted


def test_expired_stage_cannot_accept_late_output_or_cancel_successor(tmp_path):
    from knowledge_docs.runtime.document_stages import DocumentStageRunner, StageBusyError

    runtime = DocumentRuntime(
        RuntimeSettings(
            data_dir=tmp_path,
            parser_configuration={"bridges": [], "native_layout": False},
            database_url=postgres_test_url("runtime"),
        )
    )
    principal = Principal(tenant_id="t", actor_id="a", roles=["curator"])
    job = runtime.submit_files([("source.txt", "text/plain", b"Fenced late source.")], principal)[0]
    clock = [100.0]
    runtime.ledger.clock = lambda: clock[0]
    runner = DocumentStageRunner(runtime)
    request = StageRequest(tenant_id="t", actor_id="a", operation_id=job["id"], stage="route")
    runner.run(request, principal)
    original = runtime.executor.process
    successor = []

    def expired(*args, **kwargs):
        result = original(*args, **kwargs)
        old = runtime._execution.claim
        clock[0] += 61
        successor.append(
            runtime.ledger.acquire_claim(
                old.id,
                tenant="t",
                kind="document.stage.prepare",
                owner="successor",
                payload={"operation_id": job["id"], "stage": "prepare"},
                max_attempts=20,
            )
        )
        return result

    runtime.executor.process = expired
    with pytest.raises(StageBusyError) as failure:
        runner.run(request.model_copy(update={"stage": "prepare"}), principal)
    assert successor, repr(failure.value.__cause__)
    runtime.ledger.assert_claim(successor[0])
    assert runtime.ledger.get("document_stage", successor[0].id, tenant="t") is None
    assert runtime.ledger.get("document", job["document_id"], tenant="t") is None


def test_accepted_stage_reuse_still_rejects_wrong_resource_partition(tmp_path):
    from knowledge_docs.errors import ValidationFailure
    from knowledge_docs.runtime.document_stages import DocumentStageRunner

    runtime = DocumentRuntime(
        RuntimeSettings(
            data_dir=tmp_path,
            parser_configuration={"bridges": [], "native_layout": False},
            database_url=postgres_test_url("runtime"),
        )
    )
    principal = Principal(tenant_id="t", actor_id="a", roles=["curator"])
    job = runtime.submit_files([("source.txt", "text/plain", b"Native resource.")], principal)[0]
    runner = DocumentStageRunner(runtime)
    request = StageRequest(tenant_id="t", actor_id="a", operation_id=job["id"], stage="route")
    runner.run(request, principal)
    with pytest.raises(ValidationFailure, match="resource"):
        runner.run(request.model_copy(update={"resource_class": "model"}), principal)


def test_stage_output_ack_cannot_admit_a_source_revoked_during_artifact_write(tmp_path):
    from knowledge_docs.errors import SecurityPolicyError
    from knowledge_docs.runtime.document_stages import DocumentStageRunner

    runtime = DocumentRuntime(
        RuntimeSettings(
            data_dir=tmp_path,
            parser_configuration={"bridges": [], "native_layout": False},
            database_url=postgres_test_url("runtime"),
        )
    )
    principal = Principal(tenant_id="t", actor_id="a", roles=["curator"])
    job = runtime.submit_files(
        [("source.txt", "text/plain", b"Revoke at artifact ACK.")], principal
    )[0]
    original = runtime.artifacts.put

    def revoke(*args, **kwargs):
        ref = original(*args, **kwargs)
        if kwargs.get("kind") == "stage-outputs":
            runtime.authorization.set_acl(job["document_id"], tenant="t", readers=[])
        return ref

    runtime.artifacts.put = revoke
    with pytest.raises(SecurityPolicyError):
        DocumentStageRunner(runtime).run(
            StageRequest(tenant_id="t", actor_id="a", operation_id=job["id"], stage="route"),
            principal,
        )
    assert runtime.ledger.list("document_stage", tenant="t") == []


def test_accepted_stage_rechecks_authorization_after_dependency_read(tmp_path):
    from knowledge_docs.errors import SecurityPolicyError
    from knowledge_docs.runtime.document_stages import DocumentStageRunner

    runtime = DocumentRuntime(
        RuntimeSettings(
            data_dir=tmp_path,
            parser_configuration={"bridges": [], "native_layout": False},
            database_url=postgres_test_url("runtime"),
        )
    )
    principal = Principal(tenant_id="t", actor_id="a", roles=["curator"])
    job = runtime.submit_files(
        [("source.txt", "text/plain", b"Revoke during accepted read.")], principal
    )[0]
    runner = DocumentStageRunner(runtime)
    request = StageRequest(tenant_id="t", actor_id="a", operation_id=job["id"], stage="route")
    runner.run(request, principal)
    prepared = request.model_copy(update={"stage": "prepare"})
    runner.run(prepared, principal)
    original = runtime.artifacts.get

    def revoke(ref):
        value = original(ref)
        if "/results/" in ref.key:
            runtime.authorization.set_acl(job["document_id"], tenant="t", readers=[])
        return value

    runtime.artifacts.get = revoke
    with pytest.raises(SecurityPolicyError):
        runner.run(prepared, principal)


def test_partial_extraction_activation_receipt_does_not_claim_complete(tmp_path):
    from test_disclosure import runtime_fixture

    runtime, model, actor, job = runtime_fixture(tmp_path)

    async def unavailable(*args, **kwargs):
        raise ConnectionError("Temporary model failure")

    model.complete_json = unavailable
    runtime.run_pending()
    assert runtime._get("job", job["id"], actor)["payload"]["state"] == "failed"
    receipts = runtime.ledger.list("document_stage", tenant=actor.tenant_id)
    activation = next(row["payload"] for row in receipts if row["payload"]["stage"] == "activate")
    assert activation["state"] == "partial"


@pytest.mark.parametrize("semantic", [False, True])
def test_model_policy_revocation_at_stage_artifact_ack_blocks_extraction_acceptance(
    tmp_path, semantic
):
    from test_disclosure import runtime_fixture

    from knowledge_docs.errors import SecurityPolicyError
    from knowledge_docs.runtime.document_stages import DocumentStageRunner

    runtime, model, actor, job = runtime_fixture(tmp_path)
    if semantic:
        from knowledge_docs.intelligence.openrouter import Embeddings

        model.capabilities = {
            "model": "fake",
            "embedding_model": "embedding-fixture",
            "dimensions": 2,
        }

        async def embed(texts, *, context):
            model.calls += 1
            return Embeddings(
                vectors=[[1.0, 0.0] for _ in texts], model="embedding-fixture", dimensions=2
            )

        model.embed_documents = embed
        row = runtime._get("job", job["id"], actor)
        runtime._save(
            "job",
            job["id"],
            {
                **row["payload"],
                "ontology_version_id": None,
                "chunk_strategy": "semantic",
                "context": runtime.context(
                    actor, allow_external=True, document_ids=[job["document_id"]]
                ).model_dump(),
            },
            actor,
        )
    runner = DocumentStageRunner(runtime)
    request = StageRequest(
        tenant_id=actor.tenant_id, actor_id=actor.actor_id, operation_id=job["id"], stage="route"
    )
    runner.run(request, actor)
    runner.run(request.model_copy(update={"stage": "prepare"}), actor)
    denied = [False]
    original_context = runtime.context

    def context(*args, **kwargs):
        result = original_context(*args, **kwargs)
        return (
            result.model_copy(update={"allow_external_processing": False}) if denied[0] else result
        )

    runtime.context = context
    original_put = runtime.artifacts.put

    def revoke(*args, **kwargs):
        ref = original_put(*args, **kwargs)
        if kwargs.get("kind") == "stage-outputs":
            denied[0] = True
        return ref

    runtime.artifacts.put = revoke
    with pytest.raises(SecurityPolicyError):
        runner.run(
            request.model_copy(update={"stage": "extract", "resource_class": "model"}), actor
        )
    assert model.calls == (2 if semantic else 1)
    assert "extract" not in {
        row["payload"]["stage"]
        for row in runtime.ledger.list("document_stage", tenant=actor.tenant_id)
    }
    assert runtime._get("document", job["document_id"], actor)["payload"]["status"] == "prepared"


def test_semantic_upload_embeddings_execute_in_model_stage_after_native_preparation(tmp_path):
    from test_disclosure import Executor

    from knowledge_docs.intelligence.openrouter import Embeddings
    from knowledge_docs.runtime.document_stages import DocumentStageRunner
    from knowledge_docs.runtime.extensions import RuntimeAdapters

    calls = []

    class Model:
        capabilities = {
            "model": "completion-fixture",
            "embedding_model": "embedding-fixture",
            "dimensions": 2,
        }

        async def embed_documents(self, texts, *, context):
            calls.append(runtime._execution.claim.id)
            return Embeddings(
                vectors=[[1.0, 0.0] for _ in texts], model="embedding-fixture", dimensions=2
            )

        async def complete_json(self, system, user, schema, *, context):
            from knowledge_docs.intelligence.openrouter import Completion

            calls.append(runtime._execution.claim.id)
            return Completion(
                content={"entities": [], "assertions": []}, model="completion-fixture"
            )

    runtime = DocumentRuntime(
        RuntimeSettings(
            data_dir=tmp_path,
            parser_configuration={"bridges": [], "native_layout": False},
            database_url=postgres_test_url("runtime"),
        ),
        adapters=RuntimeAdapters(executor=Executor(), model=Model()),
    )
    actor = Principal(tenant_id="t", actor_id="a", roles=["curator"])
    job = runtime.submit_files(
        [("source.txt", "text/plain", b"First exact sentence. Another native sentence.")],
        actor,
        strategy="semantic",
        allow_external_processing=True,
    )[0]
    runtime.run_pending()
    completed = runtime._get("job", job["id"], actor)["payload"]
    assert completed["state"] == "complete", completed.get("error")
    detail = runtime.document(job["document_id"], actor)
    assert detail["chunks"]["options"]["strategy"] == "semantic"
    assert detail["metadata"]["requested_chunk_strategy"] == "semantic"
    assert detail["metadata"]["executed_chunk_strategy"] == "semantic"
    assert detail["metadata"]["model_dependencies"] == ["embedding-fixture"]
    assert calls and all(
        claim == DocumentStageRunner(runtime)._id(job["id"], "extract") for claim in calls
    )


def test_local_missing_receipt_reconciliation_rechecks_source_after_artifact_read(tmp_path):
    runtime = DocumentRuntime(
        RuntimeSettings(
            data_dir=tmp_path,
            parser_configuration={"bridges": [], "native_layout": False},
            database_url=postgres_test_url("runtime"),
        )
    )
    actor = Principal(tenant_id="t", actor_id="a", roles=["curator"])
    job = runtime.submit_files(
        [("source.txt", "text/plain", b"Accepted but current source access required.")], actor
    )[0]
    runtime.run_pending()
    row = runtime._get("job", job["id"], actor)
    runtime.ledger.put("job", job["id"], {**row["payload"], "state": "running"}, tenant="t")
    original = runtime.artifacts.get

    def revoke(ref):
        value = original(ref)
        if "/results/" in ref.key:
            runtime.authorization.set_acl(job["document_id"], tenant="t", readers=[])
        return value

    runtime.artifacts.get = revoke
    claim = runtime.ledger.acquire_claim("repair", tenant="t", kind="repair", owner="repair")
    runtime._execution.claim = claim
    runtime._execute_job(
        {"id": job["id"], "tenant": "t", "owner": claim.owner, "fence": claim.fence},
        claim.owner,
        principal=actor,
    )
    failed = runtime._get("job", job["id"], actor)["payload"]
    assert failed["state"] == "failed" and failed["error"]["code"] == "policy_denied"
