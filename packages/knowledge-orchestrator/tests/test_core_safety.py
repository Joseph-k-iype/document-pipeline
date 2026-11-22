import time

import pytest
from knowledge_orchestrator import (
    CapturePolicy,
    ExecutionPolicy,
    Orchestrator,
    OrchestratorConfig,
    PluginRegistry,
    ProductSpec,
    RunBudget,
    StepPlugin,
    StepSpec,
    WorkflowDefinition,
    builtin_registry,
    default_workflow,
)


def make(execute, *, effect="read", budget=None, capture=None, **kwargs):
    registry = PluginRegistry().register(
        StepPlugin(
            id="step",
            revision="1",
            inputs={"source": "bytes"},
            outputs={"result": "text"},
            execute=execute,
            effect=effect,
        )
    )
    config = OrchestratorConfig(
        workflow=WorkflowDefinition(
            id="f",
            steps=(
                StepSpec(
                    id="s", plugin="step", inputs={"source": "$source"}, outputs={"result": "text"}
                ),
            ),
        ),
        product=ProductSpec(id="p", goals=("retrieval",)),
        budget=budget or RunBudget(),
        capture=capture or CapturePolicy(),
    )
    return Orchestrator(config, registry=registry, **kwargs)


def test_provider_attempt_limit_is_shared_and_missing_bodies_are_not_complete():
    from monitoring_audit.attempts import capture_payload, provider_attempt

    calls = []

    async def step(inputs, context, config):
        for _ in range(2):
            async with provider_attempt({"remote": False, "model": "offline"}):
                calls.append(1)
                await capture_payload("request.normalized", {"source": inputs["source"]})
                await capture_payload("response.normalized", {"output": "ok"})
        return {"result": "ok"}

    report = make(step, budget=RunBudget(max_provider_attempts=1)).run(b"source")
    assert calls == [1]
    assert report.provider_attempts == 1
    assert report.stopping_reason == "budget_exhausted"

    async def missing(inputs, context, config):
        async with provider_attempt({"remote": False}):
            pass
        return {"result": "ok"}

    report = make(missing).run(b"source")
    assert report.capture_status != "complete"
    assert any(c["kind"] == "response" and c["status"] == "unavailable" for c in report.captures)


def test_timed_out_external_thread_is_an_uncertain_effect():
    def external(inputs, context, config):
        time.sleep(0.1)
        return {"result": "late"}

    report = make(external, effect="external", budget=RunBudget(deadline_seconds=0.04)).run(
        b"source"
    )
    assert report.execution_status == "suspended"
    assert report.stopping_reason == "uncertain_external_effect"
    assert report.uncertain_effects


def test_runtime_port_types_are_checked_and_source_lineage_is_connected():
    async def wrong(inputs, context, config):
        return {"result": 123}

    assert make(wrong).run(b"source").execution_status == "failed"

    async def correct(inputs, context, config):
        return {"result": inputs["source"].decode()}

    orchestrator = make(correct)
    result = orchestrator.run(b"source")
    output = result.selected.outputs["s.result"]
    lineage = orchestrator.lineage(result.run_id, output.id)
    assert any(r.get("kind") == "source" for r in lineage["records"])
    assert any(
        r["record_type"] == "candidate"
        for r in orchestrator.lineage(result.run_id, "report:" + result.run_id)["records"]
    )


def test_resume_rejects_a_changed_sink_dependency():
    from knowledge_orchestrator.sinks import MemoryStagingSink

    async def step(inputs, context, config):
        return {"result": "ok"}

    first = make(step, sinks=(MemoryStagingSink(),))
    run = first.start(b"source")
    altered = MemoryStagingSink()
    altered.revision = "2"
    second = make(
        step, run_store=first.run_store, artifact_store=first.artifact_store, sinks=(altered,)
    )
    with pytest.raises(ValueError, match="captured"):
        second.resume(run)


def test_retention_purge_appends_tombstone_and_current_capture_projection():
    async def step(inputs, context, config):
        return {"result": inputs["source"].decode()}

    orchestrator = make(step, capture=CapturePolicy(retention_seconds=1))
    report = orchestrator.run(b"source")
    source_ref = next(c["artifact"] for c in report.captures if c["kind"] == "source")
    original_count = len(report.provenance["records"])
    deleted = orchestrator.purge_captures(report.run_id, expired_only=False, kinds=("source",))
    assert source_ref["id"] in deleted
    manifest = orchestrator.capture_manifest(report.run_id)
    assert any(
        c["status"] == "deleted" and c["artifact"]["id"] == source_ref["id"] for c in manifest
    )
    assert orchestrator.get_report(report.run_id).capture_status == "partial"
    assert len(orchestrator.get_report(report.run_id).provenance["records"]) > original_count
    assert any(c["kind"] == "source" and c["status"] == "retained" for c in report.captures)


def test_authorization_is_rechecked_before_stage_acceptance():
    allowed = [True]

    async def step(inputs, context, config):
        allowed[0] = False
        return {"result": "private result"}

    orchestrator = make(step, authorizer=lambda **kw: kw["action"] != "read_source" or allowed[0])
    run = orchestrator.start(b"source")
    with pytest.raises(PermissionError):
        orchestrator.resume(run)
    assert orchestrator.run_store.get(run, "local")["cursor"] == 0


def test_core_counts_actual_embedding_retries_and_full_http_capture():
    import httpx
    from chunk_embed.embeddings import EmbeddingClient, EmbeddingConfig
    from chunk_embed.governance import GovernancePolicy
    from chunk_embed.providers import HTTPProvider

    requests = []
    config = EmbeddingConfig(dimensions=2, api_key="execution-secret", max_attempts=2)

    def respond(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(503, content=b'{"error":"retry"}', headers={"Retry-After": "0"})
        import json

        body = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "model": config.model,
                "data": [
                    {"index": i, "embedding": [1.0, 2.0]} for i, _ in enumerate(body["input"])
                ],
                "usage": {"total_tokens": 5},
            },
        )

    client = EmbeddingClient(
        config,
        provider=HTTPProvider(config, transport=httpx.MockTransport(respond)),
        policy=GovernancePolicy(remote_processing_consent=True),
    )
    registry = builtin_registry(embeddings=client)
    orchestrator = Orchestrator(
        OrchestratorConfig(
            workflow=default_workflow(include_embeddings=True),
            product=ProductSpec(id="p", goals=("retrieval",)),
            budget=RunBudget(max_provider_attempts=2),
        ),
        registry=registry,
        policy=ExecutionPolicy(
            remote_processing_consent=True,
            allowed_models=(config.model,),
            allowed_providers=(config.provider,),
        ),
    )
    report = orchestrator.run(b"Hello world.")
    assert report.execution_status == "complete"
    assert report.provider_attempts == len(requests) == 2
    assert len([c for c in report.captures if c["kind"] == "request.http"]) == 2
    assert len([c for c in report.captures if c["kind"] == "response.http"]) == 2
    assert "execution-secret" not in str(
        orchestrator.export_run(report.run_id, include_payloads=True)
    )


def test_external_unknown_ack_suspends_without_trying_another_recipe():
    calls = []

    async def external(inputs, context, config):
        calls.append(context.idempotency_key)
        raise ConnectionError("write committed; acknowledgement lost")

    orchestrator = make(external, effect="external")
    configured = orchestrator.config.model_dump(mode="json")
    configured["product"]["recipes"] = [{"id": "one"}, {"id": "two"}]
    orchestrator = Orchestrator(configured, registry=orchestrator.registry)
    report = orchestrator.run(b"source")
    assert report.execution_status == "suspended"
    assert report.uncertain_effects and len(calls) == 1
    assert calls[0] is not None


@pytest.mark.asyncio
async def test_two_advances_reload_after_claim_instead_of_dispatching_stale_cursor():
    import asyncio
    import threading

    from knowledge_orchestrator import MemoryRunStore

    class Store(MemoryRunStore):
        def __init__(self):
            super().__init__()
            self.admissions = 0
            self.first_released = threading.Event()

        def claim(self, *args, **kwargs):
            self.admissions += 1
            if self.admissions == 2:
                assert self.first_released.wait(2)
            return super().claim(*args, **kwargs)

        def release(self, *args, **kwargs):
            result = super().release(*args, **kwargs)
            self.first_released.set()
            return result

    async def step(inputs, context, config):
        await asyncio.sleep(0.02)
        return {"result": "ok"}

    store = Store()
    orchestrator = make(step, run_store=store)
    run = orchestrator.start(b"source")
    await asyncio.gather(orchestrator.aadvance(run), orchestrator.aadvance(run))
    state = store.get(run, "local")
    assert all(c.get("error_code") is None for c in state["candidates"])
    assert not any(r.get("code") == "IndexError" for r in state["provenance"]["records"])


def test_context_records_actor_and_preserves_stage_producer_parentage():
    from knowledge_orchestrator import RunContext

    orchestrator = Orchestrator(
        OrchestratorConfig(workflow=default_workflow(), product=ProductSpec(id="p"))
    )
    report = orchestrator.run(
        b"Hello world.",
        context=RunContext(
            actor_id="curator", workspace_id="ws", corpus_id="corpus", ingestion_id="ingest"
        ),
    )
    assert report.execution_status == "complete"
    run_record = next(r for r in report.provenance["records"] if r["id"] == report.run_id)
    assert run_record["actor_id"] == "curator" and run_record["corpus_id"] == "corpus"
    upstream = [
        orchestrator.load_artifact(c["artifact"])
        for c in report.captures
        if c["kind"] == "upstream_provenance"
    ]
    assert upstream and all(b["context"]["actor_id"] == "curator" for b in upstream)
    assert all(
        b["context"]["run_id"] != report.run_id and b["context"]["parent_run_id"] == report.run_id
        for b in upstream
    )


def test_tool_exchange_capture_links_payloads_without_provider_charge():
    from monitoring_audit.attempts import capture_observation

    async def step(inputs, context, config):
        tool_id = await capture_observation(
            "tool.input", {"tool": "inspect_neighbor", "input": {"source": "source"}}
        )
        await capture_observation(
            "tool.output",
            {"tool": "inspect_neighbor", "output": {"quote": "original"}},
            observation_id=tool_id,
        )
        return {"result": "original"}

    orchestrator = make(step)
    report = orchestrator.run(b"source")
    assert report.provider_attempts == 0
    exchanges = [c for c in report.captures if c["kind"].startswith("tool.")]
    assert len(exchanges) == 2 and len({c["tool_call_id"] for c in exchanges}) == 1
    lineage = orchestrator.lineage(report.run_id, report.selected.outputs["s.result"].id)
    assert any(r["record_type"] == "tool_call" for r in lineage["records"])


def test_partial_extraction_requires_explicit_candidate_opt_in():
    async def partial(inputs, context, config):
        return {"result": {"state": "partial", "entities": [], "assertions": []}}

    registry = PluginRegistry().register(
        StepPlugin(
            id="partial",
            revision="1",
            execute=partial,
            inputs={"source": "bytes"},
            outputs={"result": "extraction"},
        )
    )
    config = OrchestratorConfig(
        workflow=WorkflowDefinition(
            id="f",
            steps=(
                StepSpec(
                    id="s",
                    plugin="partial",
                    inputs={"source": "$source"},
                    outputs={"result": "extraction"},
                ),
            ),
        ),
        product=ProductSpec(id="p"),
    )
    report = Orchestrator(config, registry=registry).run(b"source")
    assert report.selected is None and not report.ready_for_review
    permitted = config.model_copy(
        update={"product": ProductSpec(id="p", allow_partial_outputs=True)}
    )
    assert Orchestrator(permitted, registry=registry).run(b"source").selected is not None


def test_retention_cannot_be_bypassed_by_live_outputs_and_terminal_advance_is_idempotent():
    async def step(inputs, context, config):
        return {"result": "original"}

    orchestrator = make(step, capture=CapturePolicy(retention_seconds=1))
    report = orchestrator.run(b"source")
    orchestrator.artifact_store.clock = lambda: time.time() + 10
    with pytest.raises(FileNotFoundError, match="expired"):
        orchestrator.result_outputs(report)
    assert orchestrator.advance(report.run_id)["done"] is True
