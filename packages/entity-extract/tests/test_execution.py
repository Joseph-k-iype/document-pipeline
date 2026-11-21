import asyncio
import json
from types import SimpleNamespace

import pytest
from entity_extract import ExtractionClient


@pytest.mark.asyncio
async def test_independent_windows_overlap_with_bounded_deterministic_coverage():
    class BarrierProvider:
        capabilities = {"provider": "fixture", "model": "fixture", "remote": False}
        active = 0
        peak = 0
        entered = 0
        ready = asyncio.Event()

        async def complete_json(self, system, user, schema, **kwargs):
            self.active += 1
            self.peak = max(self.peak, self.active)
            self.entered += 1
            if self.entered >= 2:
                self.ready.set()
            try:
                await asyncio.wait_for(self.ready.wait(), timeout=0.5)
                return SimpleNamespace(
                    content={"entities": [], "assertions": []}, model="fixture", usage={}
                )
            finally:
                self.active -= 1

    provider = BarrierProvider()
    result = await ExtractionClient(
        {"strategy": "llm_joint", "window_chars": 128, "concurrency": 2}, provider=provider
    ).aextract("x" * 384)
    assert provider.peak == 2
    assert [c.index for c in result.coverage] == [0, 1, 2]
    assert all(c.state == "accepted" for c in result.coverage)


def test_completed_deep_window_restart_reuses_all_assessments_without_new_calls():
    from entity_extract.checkpoints import MemoryCheckpointStore
    from test_client import Provider

    store = MemoryCheckpointStore()
    first_provider = Provider()
    first = ExtractionClient(provider=first_provider, checkpoint_store=store).extract(
        "Alice works at Acme."
    )
    second_provider = Provider()
    second = ExtractionClient(provider=second_provider, checkpoint_store=store).extract(
        "Alice works at Acme."
    )
    assert second_provider.stages == []
    assert second.assessments == first.assessments
    assert second.id == first.id
    assert second.usage == {}
    assert {r.id for r in first.provenance.external_service_calls} <= {
        r.id for r in second.provenance.external_service_calls
    }


def test_batch_given_context_creates_independent_item_executions():
    from chunk_embed.provenance import ExecutionContext
    from test_client import Provider

    context = ExecutionContext(tenant_id="t", actor_id="actor")
    rows = list(
        ExtractionClient({"strategy": "llm_joint"}, provider=Provider()).iter_extract(
            ["Alice works at Acme."] * 2, context=context
        )
    )
    contexts = [row.result.provenance.context for row in rows]
    assert len({c.run_id for c in contexts}) == 2
    assert all(c.parent_run_id == context.run_id and c.actor_id == "actor" for c in contexts)


@pytest.mark.asyncio
async def test_audit_and_metadata_io_leave_event_loop_responsive_and_intent_precedes_provider():
    import time

    from chunk_embed.audit import MemoryAuditSink
    from entity_extract.storage import MemoryMetadataStore

    tick = asyncio.Event()
    observed = []

    class Sink(MemoryAuditSink):
        def append(self, bundle):
            if any(e.event_type == "extraction.call.intent" for e in bundle.events):
                time.sleep(0.04)
                observed.append(tick.is_set())
            super().append(bundle)

    sink = Sink()

    class Store(MemoryMetadataStore):
        def put_bundle(self, bundle, **kwargs):
            time.sleep(0.04)
            observed.append(tick.is_set())
            return super().put_bundle(bundle, **kwargs)

    class Provider:
        capabilities = {"provider": "fixture", "model": "fixture", "remote": False}

        async def complete_json(self, *args, **kwargs):
            assert any(b.external_service_calls for b in sink.bundles)
            return SimpleNamespace(
                content={"entities": [], "assertions": []}, model="fixture", usage={}
            )

    async def ticker():
        await asyncio.sleep(0.01)
        tick.set()

    task = asyncio.create_task(ticker())
    await ExtractionClient(
        {"strategy": "llm_joint"},
        provider=Provider(),
        sink=sink,
        metadata_store=Store(tenant_id="local"),
    ).aextract("source")
    await task
    assert observed and all(observed)


@pytest.mark.asyncio
async def test_optional_repairs_preserve_other_windows_worst_case_retry_capacity():
    class Retry(Exception):
        retryable = True

    class Provider:
        capabilities = {"provider": "fixture", "model": "fixture", "remote": False}
        counts = {}
        critique = asyncio.Event()

        async def complete_json(self, system, user, schema, **kwargs):
            payload = json.loads(user)
            index = payload["blocks"][0]["start"] // 128
            stage = payload["stage"]
            key = (index, stage)
            self.counts[key] = self.counts.get(key, 0) + 1
            if index == 1:
                await self.critique.wait()
                if self.counts[key] == 1:
                    raise Retry()
            if stage == "critique":
                self.critique.set()
                content = {
                    "actions": [{"action": "repair", "window_index": 0}] if index == 0 else []
                }
            elif stage == "verify":
                content = {"assessments": []}
            else:
                content = {"entities": [], "assertions": []}
            return SimpleNamespace(content=content, model="fixture", usage={})

    provider = Provider()
    result = await ExtractionClient(
        {"window_chars": 128, "max_calls": 16, "concurrency": 2}, provider=provider
    ).aextract("x" * 256)
    assert result.state == "complete"
    assert sum(provider.counts.values()) == 14
    assert all(
        provider.counts[(1, stage)] == 2
        for stage in ("entities", "relations", "verify", "critique")
    )


@pytest.mark.asyncio
async def test_cancelled_extraction_retains_completed_and_unknown_sibling_attempts():
    import threading

    from entity_extract.checkpoints import MemoryCheckpointStore

    completed = threading.Event()

    class Store(MemoryCheckpointStore):
        def accept(self, key, value):
            accepted = super().accept(key, value)
            completed.set()
            return accepted

    class Provider:
        capabilities = {"provider": "fixture", "model": "fixture", "remote": False}

        async def complete_json(self, system, user, schema, **kwargs):
            if json.loads(user)["blocks"][0]["start"]:
                await asyncio.Event().wait()
            return SimpleNamespace(
                content={"entities": [], "assertions": []}, model="fixture", usage={}
            )

    task = asyncio.create_task(
        ExtractionClient(
            {"strategy": "llm_joint", "window_chars": 128},
            provider=Provider(),
            checkpoint_store=Store(),
        ).aextract("x" * 256)
    )
    assert await asyncio.to_thread(completed.wait, 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError) as error:
        await task
    receipts = [r for r in error.value.provenance.external_service_calls if r.receipt_id]
    assert {r.status for r in receipts} == {"complete", "unknown"}
    assert error.value.provenance.status == "cancelled"
    assert (
        next(r for r in error.value.metadata.records if r.record_type == "kg_run").state
        == "cancelled"
    )


def test_unversioned_extension_disables_checkpoint_reuse_and_rdf_content_change_invalidates_it():
    from entity_extract.checkpoints import MemoryCheckpointStore
    from entity_extract.ontology import OntologyManager
    from test_client import Provider

    class Planner:
        async def plan(self, *args, **kwargs):
            return {"actions": []}

    provider = Provider()
    client = ExtractionClient(
        {"strategy": "llm_joint"},
        provider=provider,
        planner=Planner(),
        checkpoint_store=MemoryCheckpointStore(),
    )
    for _ in range(2):
        client.extract("Alice works at Acme.")
    assert provider.stages == ["extract", "extract"]
    ontology = OntologyManager().import_bundle(
        "@prefix owl: <http://www.w3.org/2002/07/owl#> . <urn:test:Person> a owl:Class .",
        syntax="turtle",
    )
    provider = Provider()
    client = ExtractionClient(
        {"strategy": "llm_joint"}, provider=provider, checkpoint_store=MemoryCheckpointStore()
    )
    client.extract("Alice works at Acme.", ontology=ontology)
    client.extract(
        "Alice works at Acme.",
        ontology=ontology.model_copy(update={"nquads": ontology.nquads + "\n"}),
    )
    assert provider.stages == ["extract", "extract"]


def test_sync_deadline_does_not_wait_for_uncertain_background_audit_acknowledgement():
    import time

    from entity_extract.errors import ResourceLimitError
    from test_client import Provider

    class SlowSink:
        durable = True

        def append(self, bundle):
            time.sleep(0.15)

    started = time.monotonic()
    with pytest.raises(ResourceLimitError):
        ExtractionClient(
            {"strategy": "llm_joint", "deadline_seconds": 0.03},
            provider=Provider(),
            sink=SlowSink(),
        ).extract("Alice works at Acme.")
    assert time.monotonic() - started < 0.12


@pytest.mark.parametrize("measurement", [-1, float("nan"), float("inf"), True])
def test_invalid_numeric_provider_usage_is_rejected(measurement):
    from entity_extract.errors import ValidationFailure
    from test_client import Provider

    class Invalid(Provider):
        async def complete_json(self, *args, **kwargs):
            result = await super().complete_json(*args, **kwargs)
            result.usage = {"input_tokens": measurement}
            return result

    with pytest.raises(ValidationFailure):
        ExtractionClient({"strategy": "llm_joint"}, provider=Invalid()).extract(
            "Alice works at Acme."
        )


@pytest.mark.asyncio
async def test_competing_clients_return_the_accepted_window_winner_with_actual_attempt_evidence():
    from entity_extract.checkpoints import MemoryCheckpointStore
    from test_client import Provider

    entered = 0
    ready = asyncio.Event()

    class Competing(Provider):
        def __init__(self, predicate):
            super().__init__()
            self.predicate = predicate

        async def complete_json(self, *args, **kwargs):
            nonlocal entered
            entered += 1
            if entered == 2:
                ready.set()
            await ready.wait()
            response = await super().complete_json(*args, **kwargs)
            response.content["assertions"][0]["predicate_uri"] = self.predicate
            return response

    store = MemoryCheckpointStore()
    providers = [
        Competing("urn:knowledge-docs:open:property:works-at"),
        Competing("urn:knowledge-docs:open:property:member-of"),
    ]
    results = await asyncio.gather(
        *(
            ExtractionClient(
                {"strategy": "llm_joint"}, provider=provider, checkpoint_store=store
            ).aextract("Alice works at Acme.")
            for provider in providers
        )
    )
    assert results[0].id == results[1].id
    assert results[0].assertions == results[1].assertions
    assert [len(provider.stages) for provider in providers] == [1, 1]
    assert all(
        any(r.status == "complete" for r in result.provenance.external_service_calls)
        for result in results
    )


def test_builtin_versioned_ontology_retriever_can_resume_completed_windows():
    from entity_extract.checkpoints import MemoryCheckpointStore
    from entity_extract.ontology import OntologyManager
    from entity_extract.ontology.retrieval import OntologyContextRetriever
    from test_client import Provider

    ontology = OntologyManager().import_bundle(
        "@prefix owl: <http://www.w3.org/2002/07/owl#> . <urn:test:Person> a owl:Class .",
        syntax="turtle",
    )
    provider = Provider()
    client = ExtractionClient(
        {"strategy": "llm_joint"},
        provider=provider,
        checkpoint_store=MemoryCheckpointStore(),
        ontology_retriever=OntologyContextRetriever(ontology),
    )
    for _ in range(2):
        client.extract("Alice works at Acme.", ontology=ontology)
    assert provider.stages == ["extract"]


@pytest.mark.asyncio
async def test_custom_strategy_fanout_retains_every_actual_call_receipt():
    import time

    from chunk_embed.audit import MemoryAuditSink
    from entity_extract.models import ModelOutput
    from test_client import Provider

    class Sink(MemoryAuditSink):
        def append(self, bundle):
            time.sleep(0.01)
            super().append(bundle)

    class Strategy:
        async def extract(self, payload, *, call, context):
            outputs = await asyncio.gather(
                call("extract", payload, ModelOutput), call("extract", payload, ModelOutput)
            )
            return outputs[0]

    provider = Provider()
    result = await ExtractionClient(
        {"strategy": "custom"}, provider=provider, strategies={"custom": Strategy()}, sink=Sink()
    ).aextract("Alice works at Acme.")
    assert len([r for r in result.provenance.external_service_calls if r.status == "complete"]) == 3
    assert provider.stages == ["extract", "extract", "verify"]


@pytest.mark.asyncio
async def test_deep_critique_receives_only_its_own_window_assessments():
    from test_client import Provider

    class PerWindow(Provider):
        async def complete_json(self, system, user, schema, **kwargs):
            payload = json.loads(user)
            if payload["stage"] == "critique":
                assert {a["assertion_id"] for a in payload["assessments"]} == {
                    a["id"] for a in payload["assertions"]
                }
            await asyncio.sleep(0)
            return await super().complete_json(system, user, schema, **kwargs)

    result = await ExtractionClient({"window_chars": 128}, provider=PerWindow()).aextract(
        ("Alice works at Acme." + " " * 108) * 2
    )
    assert len(result.assertions) == len(result.assessments) == 2
    assert [c.index for c in result.coverage] == [0, 1]
