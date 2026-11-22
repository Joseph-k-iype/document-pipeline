"""Batch recovery keeps admission, results and the shared deadline authoritative."""

import asyncio
import time

import knowledge_orchestrator as ko
import pytest


def host(
    *,
    run_store=None,
    artifact_store=None,
    batch_evaluator=None,
    deadline=5,
    concurrency=2,
    batch_bytes=100,
    process=None,
):
    calls = []

    async def execute(inputs, context, config):
        calls.append((inputs["source"], config.get("suffix", "")))
        if process:
            await process(inputs, context, config)
        return {"out": inputs["source"].decode() + config.get("suffix", "")}

    async def evaluate(outputs, context):
        return ko.Evaluation(
            gates=(ko.GateResult(id="retrieval", category="retrieval", passed=True),),
            diagnostics=() if outputs["p.out"].endswith("!") else ("baseline",),
        )

    registry = ko.PluginRegistry().register(
        ko.StepPlugin(
            id="process",
            revision="1",
            execute=execute,
            inputs={"source": "bytes"},
            outputs={"out": "text"},
        )
    )
    config = ko.OrchestratorConfig(
        workflow=ko.WorkflowDefinition(
            id="batch",
            steps=(
                ko.StepSpec(
                    id="p", plugin="process", inputs={"source": "$source"}, outputs={"out": "text"}
                ),
            ),
        ),
        product=ko.ProductSpec(
            id="p",
            goals=("retrieval",),
            recipes=(
                ko.Recipe(id="base"),
                ko.Recipe(id="alternate", parameters={"p": {"suffix": "!"}}),
            ),
        ),
        budget=ko.RunBudget(
            deadline_seconds=deadline, concurrency=concurrency, batch_max_bytes=batch_bytes
        ),
    )
    orchestrator = ko.Orchestrator(
        config,
        registry=registry,
        evaluator=evaluate,
        evaluator_revision="1",
        run_store=run_store,
        artifact_store=artifact_store,
        batch_evaluator=batch_evaluator,
    )
    return orchestrator, calls


@pytest.mark.asyncio
async def test_interrupted_admission_replays_prefix_and_never_processes_unsealed_manifest():
    first, calls = host()

    def interrupted():
        yield b"one"
        raise RuntimeError("input disconnected")

    with pytest.raises(RuntimeError, match="input disconnected"):
        _ = [r async for r in first.aiter_batch(interrupted(), batch_id="admission")]
    state = first.run_store.get("admission", "local")
    assert state["phase"] == "admission" and len(state["manifest"]) == 1
    assert calls == []
    child = state["manifest"][0]["run_id"]
    child_revision = first.run_store.get(child, "local")["_revision"]
    with pytest.raises(ValueError, match="replay"):
        _ = [r async for r in first.aiter_batch(None, batch_id="admission")]
    with pytest.raises(ValueError, match="prefix"):
        _ = [r async for r in first.aiter_batch([b"changed", b"two"], batch_id="admission")]
    second, resumed = host(run_store=first.run_store, artifact_store=first.artifact_store)
    reports = [r async for r in second.aiter_batch([b"one", b"two"], batch_id="admission")]
    assert len(reports) == 2 and sorted(resumed) == [(b"one", ""), (b"two", "")]
    assert first.run_store.get("admission", "local")["deadline_at"] == state["deadline_at"]
    assert first.run_store.get(child, "local")["_revision"] > child_revision
    assert len(first.run_store.get("admission", "local")["manifest"]) == 2


@pytest.mark.asyncio
async def test_sealed_fresh_host_resume_preserves_completed_results_without_starting_children_again():
    first, calls = host(concurrency=1)
    stream = first.aiter_batch([b"one", b"two"], batch_id="sealed")
    completed = await anext(stream)
    await stream.aclose()
    before = first.run_store.get("sealed", "local")
    second, resumed = host(
        run_store=first.run_store, artifact_store=first.artifact_store, concurrency=1
    )
    reports = [r async for r in second.aiter_batch(None, batch_id="sealed")]
    assert {r.run_id for r in reports} == {item["run_id"] for item in before["manifest"]}
    assert next(r for r in reports if r.run_id == completed.run_id) == completed
    assert resumed == [(b"two", "")]
    assert second.run_store.get("sealed", "local")["deadline_at"] == before["deadline_at"]
    assert second.run_store.get("sealed", "local")["phase"] == "complete"


@pytest.mark.asyncio
async def test_byte_bound_preserves_parent_manifest_and_source_unavailability_is_explicit():
    orchestrator, calls = host(batch_bytes=4)
    with pytest.raises(ValueError, match="byte bound"):
        _ = [r async for r in orchestrator.aiter_batch([b"one", b"two"], batch_id="bounded")]
    state = orchestrator.run_store.get("bounded", "local")
    assert len(state["manifest"]) == 1 and state["manifest_bytes"] == 3 and calls == []
    reports = [r async for r in orchestrator.aiter_batch([object(), b"one"], batch_id="errors")]
    failed = next(r for r in reports if r.execution_status == "failed")
    assert failed.capture_status == "partial"
    assert any(
        c["kind"] == "source" and c["status"] == "unavailable" and c["artifact"] is None
        for c in failed.captures
    )
    assert not any(c.get("artifact") for c in failed.captures)


@pytest.mark.asyncio
async def test_corpus_remediation_yields_only_final_updated_results_and_is_not_repeated_on_resume():
    evaluated = []

    async def corpus(reports, metadata):
        evaluated.append(len(reports))
        return {"document_ids": [reports[0].run_id]}

    first, calls = host(batch_evaluator=corpus)
    reports = [r async for r in first.aiter_batch([b"one", b"two"], batch_id="corpus")]
    assert len(reports) == 2
    updated = next(
        r
        for r in reports
        if r.run_id == first.run_store.get("corpus", "local")["manifest"][0]["run_id"]
    )
    assert len(updated.candidates) == 2
    assert updated.selected.recipe_id == "alternate"
    assert first.load_artifact(updated.selected.outputs["p.out"]) == "one!"
    assert (b"one", "!") in calls and (b"two", "!") not in calls
    repeated = [r async for r in first.aiter_batch(None, batch_id="corpus")]
    assert repeated == reports and evaluated == [2]


@pytest.mark.asyncio
async def test_shared_deadline_bounds_provider_free_documents_and_batch_evaluator():
    async def slow(inputs, context, config):
        await asyncio.sleep(0.1)

    first, calls = host(deadline=0.04, concurrency=1, process=slow)
    started = time.monotonic()
    reports = [r async for r in first.aiter_batch([b"one", b"two"], batch_id="deadline")]
    assert time.monotonic() - started < 0.13
    assert all(r.stopping_reason == "budget_exhausted" for r in reports)
    assert len(calls) == 1

    async def slow_corpus(reports, metadata):
        await asyncio.sleep(0.2)
        return {}

    second, _ = host(deadline=0.05, batch_evaluator=slow_corpus)
    started = time.monotonic()
    reports = [r async for r in second.aiter_batch([b"one"], batch_id="corpus-deadline")]
    assert time.monotonic() - started < 0.15
    assert len(reports) == 1
    assert (
        second.run_store.get("corpus-deadline", "local")["evaluation"]["status"]
        == "budget_exhausted"
    )


@pytest.mark.asyncio
async def test_second_coordinator_cannot_mutate_admission_owned_by_first():
    orchestrator, _ = host()
    admitted = asyncio.Event()
    release = asyncio.Event()

    async def sources():
        yield b"one"
        admitted.set()
        await release.wait()
        yield b"two"

    async def collect():
        return [r async for r in orchestrator.aiter_batch(sources(), batch_id="lease")]

    task = asyncio.create_task(collect())
    await admitted.wait()
    from knowledge_orchestrator.stores import LeaseBusy

    try:
        with pytest.raises(LeaseBusy):
            _ = [r async for r in orchestrator.aiter_batch([b"one"], batch_id="lease")]
    finally:
        release.set()
        await task


@pytest.mark.asyncio
async def test_interrupted_source_admission_consumes_shared_deadline_before_processing():
    orchestrator, calls = host(deadline=0.03)

    async def sources():
        yield b"one"
        await asyncio.sleep(0.2)
        yield b"two"

    started = time.monotonic()
    with pytest.raises(TimeoutError):
        _ = [r async for r in orchestrator.aiter_batch(sources(), batch_id="slow-input")]
    assert time.monotonic() - started < 0.12
    state = orchestrator.run_store.get("slow-input", "local")
    assert state["phase"] == "admission" and len(state["manifest"]) == 1
    assert calls == []


@pytest.mark.asyncio
async def test_unavailable_captured_child_is_an_independent_failure_on_fresh_host():
    orchestrator, _ = host(concurrency=1)
    stream = orchestrator.aiter_batch([b"one", b"two"], batch_id="missing-source")
    first = await anext(stream)
    await stream.aclose()
    state = orchestrator.run_store.get("missing-source", "local")
    missing = state["manifest"][1]
    orchestrator.artifact_store.delete(
        ko.ArtifactRef.model_validate(missing["source_ref"]), tenant_id="local"
    )
    replacement, calls = host(
        run_store=orchestrator.run_store, artifact_store=orchestrator.artifact_store, concurrency=1
    )
    reports = [r async for r in replacement.aiter_batch(None, batch_id="missing-source")]
    assert next(r for r in reports if r.run_id == first.run_id) == first
    failed = next(r for r in reports if r.run_id == missing["run_id"])
    assert (
        failed.execution_status == "failed" and failed.stopping_reason == "resume_failed:KeyError"
    )
    assert calls == []


@pytest.mark.asyncio
async def test_admission_policy_denial_does_not_turn_protected_source_into_a_report():
    orchestrator, calls = host()
    orchestrator.authorizer = lambda **kw: (
        not (kw["action"] == "read_source" and kw["target"] == "source")
    )
    with pytest.raises(PermissionError):
        _ = [r async for r in orchestrator.aiter_batch([b"protected"], batch_id="denied")]
    assert calls == []


@pytest.mark.asyncio
async def test_active_document_processing_stays_within_configured_concurrency():
    active = peak = 0

    async def measured(inputs, context, config):
        nonlocal active, peak
        active += 1
        peak = max(active, peak)
        try:
            await asyncio.sleep(0.02)
        finally:
            active -= 1

    orchestrator, _ = host(process=measured, concurrency=2)
    reports = [
        r async for r in orchestrator.aiter_batch([b"a", b"b", b"c", b"d"], batch_id="parallel")
    ]
    assert len(reports) == 4 and peak == 2


@pytest.mark.asyncio
async def test_restart_after_accepted_corpus_decision_does_not_repeat_evaluation():
    class HostLost(BaseException):
        pass

    class InterruptedStore(ko.MemoryRunStore):
        interrupt = True

        def update(self, run_id, tenant_id, mutate, **kwargs):
            result = super().update(run_id, tenant_id, mutate, **kwargs)
            if (
                run_id == "accepted"
                and self.interrupt
                and result.get("evaluation", {}).get("status") == "complete"
            ):
                self.interrupt = False
                raise HostLost()
            return result

    evaluated = []

    async def corpus(reports, metadata):
        evaluated.append(len(reports))
        return {"document_ids": [reports[0].run_id]}

    corpus.revision = "1"
    store = InterruptedStore()
    first, _ = host(run_store=store, batch_evaluator=corpus)
    with pytest.raises(HostLost):
        _ = [r async for r in first.aiter_batch([b"one"], batch_id="accepted")]
    second, calls = host(
        run_store=store, artifact_store=first.artifact_store, batch_evaluator=corpus
    )
    reports = [r async for r in second.aiter_batch(None, batch_id="accepted")]
    assert len(reports) == 1 and len(reports[0].candidates) == 2
    assert calls == [(b"one", "!")] and evaluated == [1]


@pytest.mark.asyncio
async def test_late_admitted_document_uses_parent_remaining_time():
    observed = []

    async def measured(inputs, context, config):
        parent = context.orchestrator.run_store.get("shared-time", "local")
        observed.append(context.remaining_seconds() <= parent["deadline_at"] - time.time() + 0.005)

    orchestrator, _ = host(deadline=2, concurrency=1, process=measured)

    async def sources():
        yield b"one"
        await asyncio.sleep(0.05)
        yield b"two"

    reports = [r async for r in orchestrator.aiter_batch(sources(), batch_id="shared-time")]
    assert len(reports) == 2 and observed == [True, True]


@pytest.mark.asyncio
async def test_corpus_provider_calls_share_parent_budget_and_protected_capture():
    from monitoring_audit.attempts import capture_payload, provider_attempt

    async def corpus(reports, metadata):
        async with provider_attempt({"remote": False, "provider": "local", "model": "corpus"}):
            await capture_payload("request", {"reports": len(reports)})
            await capture_payload("response", {"document_ids": []})
        return {"document_ids": []}

    orchestrator, _ = host(batch_evaluator=corpus)
    reports = [r async for r in orchestrator.aiter_batch([b"one"], batch_id="provider-corpus")]
    state = orchestrator.run_store.get("provider-corpus", "local")
    assert len(reports) == 1 and state["provider_attempts"] == 1
    assert {item["kind"] for item in state["captures"]} >= {"request", "response"}
