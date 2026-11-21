import pytest
from postgres_test_support import postgres_test_url

from knowledge_docs import errors
from knowledge_docs.runtime.ledger import Ledger
from knowledge_docs.runtime.scheduling import DistributedProviderAdmission


@pytest.mark.asyncio
async def test_fleet_capacity_timeout_is_retryable_and_later_admission_succeeds(tmp_path):
    ledger = Ledger(postgres_test_url(f"{tmp_path}/capacity.db"))
    admission = DistributedProviderAdmission(
        ledger, global_limit=1, tenant_limit=1, model_limit=1, wait_seconds=0
    )
    async with admission.permit(tenant_id="first", model="fixture"):
        with pytest.raises(errors.ResourceLimitError) as raised:
            async with admission.permit(tenant_id="second", model="fixture"):
                pytest.fail("Capacity cannot be bypassed")
        assert raised.value.retryable is True
        assert raised.value.code == "provider_capacity_unavailable"
    async with admission.permit(tenant_id="second", model="fixture") as lease:
        lease.check()


@pytest.mark.asyncio
async def test_local_capacity_timeout_is_retryable_and_never_calls_provider(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from test_disclosure import runtime_fixture

    from knowledge_docs.runtime import disclosure

    runtime, model, actor, job = runtime_fixture(tmp_path)
    runtime.provider_admission = None
    gate = runtime._model_slots
    assert gate.acquire(blocking=False)
    # This fixture's local capacity can exceed one slot.
    held = 1
    while gate.acquire(blocking=False):
        held += 1
    ticks = iter([0, 31])
    monkeypatch.setattr(disclosure, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    guarded = runtime._provider_for(actor, document_ids=[job["document_id"]], allow_external=True)
    context = runtime.context(actor, allow_external=True)
    try:
        with pytest.raises(errors.ProviderCapacityUnavailableError):
            await guarded.complete_json("system", "source", {}, context=context)
        assert model.calls == 0
    finally:
        for _ in range(held):
            gate.release()
    monkeypatch.undo()
    await guarded.complete_json("system", "source", {}, context=context)
    assert model.calls == 1


@pytest.mark.asyncio
async def test_capacity_failure_prevents_partial_candidate_and_reuses_accepted_windows(tmp_path):
    import json
    from collections import Counter

    from knowledge_docs import DocumentClient
    from knowledge_docs.contracts import ProcessingContext
    from knowledge_docs.intelligence.extraction import Extractor
    from knowledge_docs.intelligence.openrouter import Completion
    from knowledge_docs.runtime.artifacts import LocalArtifactStore
    from knowledge_docs.runtime.extraction_cache import AcceptedExtractionOutputs
    from knowledge_docs.runtime.security import Principal

    class Provider:
        capabilities = {"model": "fixture"}
        blocked = True

        def __init__(self):
            self.calls = Counter()

        async def complete_json(self, system, user, schema, *, context):
            text = json.loads(user)["blocks"][0]["text"]
            self.calls[text[0]] += 1
            if text.startswith("B") and self.blocked:
                raise errors.ProviderCapacityUnavailableError("Fixture capacity exhausted")
            return Completion(content={"entities": [], "assertions": []}, model="fixture")

    ledger = Ledger(postgres_test_url(f"{tmp_path}/windows.db"))
    artifacts = LocalArtifactStore(tmp_path / "artifacts")
    actor = Principal(tenant_id="t", actor_id="a")
    provider = Provider()
    extractor = Extractor(
        provider,
        window_chars=128,
        allow_partial_results=True,
        accepted_outputs=AcceptedExtractionOutputs(ledger, artifacts, actor),
    )
    document = DocumentClient().parse(("A" * 128 + "B" * 128).encode(), media_type="text/plain")
    context = ProcessingContext(tenant_id="t", workspace_id="w", source_policy_ref="fixture")
    with pytest.raises(errors.ProviderCapacityUnavailableError):
        await extractor.extract(document, context=context)
    assert len(ledger.list("extraction_window", tenant="t")) == 1
    provider.blocked = False
    extractor.accepted_outputs = AcceptedExtractionOutputs(ledger, artifacts, actor)
    result = await extractor.extract(document, context=context)
    assert result.complete is True
    assert result.state == "complete"
    assert provider.calls == {"A": 1, "B": 2}
    assert len(ledger.list("extraction_window", tenant="t")) == 2


def test_document_capacity_retry_completes_after_capacity_returns(tmp_path):
    from test_disclosure import runtime_fixture

    runtime, model, actor, job = runtime_fixture(tmp_path)
    current = [runtime.ledger.clock()]
    runtime.ledger.clock = lambda: current[0]
    runtime.provider_admission = DistributedProviderAdmission(
        runtime.ledger, global_limit=1, tenant_limit=1, model_limit=1, wait_seconds=0
    )
    permit = runtime.ledger.acquire_provider_permit(
        "openrouter",
        tenant="other",
        model="fake",
        owner="holder",
        limits=runtime.provider_admission.limits,
        lease_seconds=120,
        max_duration=120,
    )
    assert permit is not None
    runtime.run_pending()
    queued = runtime._get("job", job["id"], actor)["payload"]
    assert queued["state"] == "queued", queued.get("error")
    assert queued["error"]["code"] == "provider_capacity_unavailable"
    assert queued["error"]["retryable"] is True
    assert runtime.ledger.list("candidates", tenant="t") == []
    assert runtime.ledger.list("extraction", tenant="t") == []
    assert model.calls == 0
    assert runtime.ledger.claim_history(job["id"], tenant="t")[-1]["outcome"] == "retry"
    runtime.ledger.release_provider_permit(permit)
    current[0] += 2
    runtime.run_pending()
    finished = runtime._get("job", job["id"], actor)["payload"]
    assert finished["state"] == "complete", finished.get("error")
    assert model.calls == 1
    assert len(runtime.ledger.list("candidates", tenant="t")) == 1


def test_document_capacity_retries_exhaust_existing_finite_budget(tmp_path):
    from test_disclosure import runtime_fixture

    runtime, model, actor, job = runtime_fixture(tmp_path)
    current = [runtime.ledger.clock()]
    runtime.ledger.clock = lambda: current[0]
    runtime.provider_admission = DistributedProviderAdmission(
        runtime.ledger, global_limit=1, tenant_limit=1, model_limit=1, wait_seconds=0
    )
    permit = runtime.ledger.acquire_provider_permit(
        "openrouter",
        tenant="other",
        model="fake",
        owner="holder",
        limits=runtime.provider_admission.limits,
        lease_seconds=120,
        max_duration=120,
    )
    assert permit is not None
    try:
        for attempt in range(5):
            runtime.run_pending()
            state = runtime._get("job", job["id"], actor)["payload"]["state"]
            assert state == ("failed" if attempt == 4 else "queued")
            current[0] += 2
        runtime.run_pending()
        history = runtime.ledger.claim_history(job["id"], tenant="t")
        assert len(history) == 5
        assert history[-1]["outcome"] == "exhausted"
        assert model.calls == 0
        assert runtime.ledger.list("candidates", tenant="t") == []
    finally:
        runtime.ledger.release_provider_permit(permit)
