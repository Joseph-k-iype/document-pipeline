from test_client import Provider


def test_checkpoint_reuses_validated_extraction_without_fake_calls():
    from entity_extract import ExtractionClient
    from entity_extract.checkpoints import MemoryCheckpointStore

    p = Provider()
    c = ExtractionClient(
        {"strategy": "llm_joint"}, provider=p, checkpoint_store=MemoryCheckpointStore()
    )
    first = c.extract("Alice works at Acme.")
    second = c.extract("Alice works at Acme.")
    assert p.stages == ["extract"]
    assert first.id == second.id
    assert second.provenance.context.run_id != first.provenance.context.run_id
    assert any(a["stage"] == "cache_reuse" for a in second.actions)


def test_gold_evaluation_retains_metric_versions_and_failures():
    from entity_extract.evaluation import evaluate_sets

    result = evaluate_sets(
        {"a", "b"},
        {"a", "c"},
        target_ref="candidate:1",
        target_digest="a" * 64,
        dataset_ref="gold:1",
        dataset_revision="1",
        label_revision="curator:1",
        tenant_id="t",
    )
    assert {r.record_type for r in result.records} == {"metric_definition", "eval_run"}
    run = next(r for r in result.records if r.record_type == "eval_run")
    assert len(run.results) == 3
    assert all(r.value == 0.5 for r in run.results)


def test_checkpoint_scopes_tenant():
    from chunk_embed.provenance import ExecutionContext
    from entity_extract import ExtractionClient
    from entity_extract.checkpoints import MemoryCheckpointStore

    p = Provider()
    c = ExtractionClient(
        {"strategy": "llm_joint"}, provider=p, checkpoint_store=MemoryCheckpointStore()
    )
    for tenant in ("a", "b"):
        c.extract("Alice works at Acme.", context=ExecutionContext(tenant_id=tenant))
    assert p.stages == ["extract", "extract"]


def test_resolver_obeys_execution_deadline():
    import asyncio

    import pytest
    from entity_extract import ExtractionClient
    from entity_extract.errors import ResourceLimitError

    class SlowResolver:
        async def propose(self, *args, **kwargs):
            await asyncio.sleep(0.12)
            return []

    with pytest.raises(ResourceLimitError):
        ExtractionClient(
            {"strategy": "llm_joint", "deadline_seconds": 0.1},
            provider=Provider(),
            resolver=SlowResolver(),
        ).extract("Alice works at Acme.")


def test_write_rejects_changed_evidence_and_identity():
    import pytest
    from entity_extract import ExtractionClient
    from entity_extract.errors import ValidationFailure
    from entity_extract.graphs.memory import MemoryGraph

    c = ExtractionClient(
        {"strategy": "llm_joint"}, provider=Provider(), graph=MemoryGraph("tamper")
    )
    r = c.extract("Alice works at Acme.")
    with pytest.raises(ValidationFailure):
        c.write(r.model_copy(update={"evidence": ()}))
    changed = r.assertions[0].model_copy(update={"predicate_uri": "urn:invented"})
    with pytest.raises(ValidationFailure):
        c.write(r.model_copy(update={"assertions": (changed,)}))


def test_partial_write_retry_uses_original_receipt_baseline():
    import pytest
    from entity_extract import ExtractionClient
    from entity_extract.graphs.memory import MemoryGraph

    class InterruptedGraph(MemoryGraph):
        maximum_assertions_per_operation = 1
        failed = False

        def apply(self, mutation):
            if self.head()["revision"] == 1 and not self.failed:
                self.failed = True
                raise OSError("lost connection")
            return super().apply(mutation)

    class TwoClaims(Provider):
        async def complete_json(self, *args, **kwargs):
            v = await super().complete_json(*args, **kwargs)
            from copy import deepcopy

            second = deepcopy(v.content["assertions"][0])
            second["predicate_uri"] = "urn:knowledge-docs:open:property:member-of"
            v.content["assertions"].append(second)
            return v

    g = InterruptedGraph("retry")
    c = ExtractionClient({"strategy": "llm_joint"}, provider=TwoClaims(), graph=g)
    r = c.extract("Alice works at Acme.")
    with pytest.raises(OSError):
        c.write(r)
    assert g.head()["revision"] == 1
    written = c.write(r)
    assert [v["revision"] for v in written.receipts] == [1, 2]


def test_corrupted_checkpoint_cannot_replace_source_grounding():
    import pytest
    from entity_extract import ExtractionClient
    from entity_extract.checkpoints import MemoryCheckpointStore
    from entity_extract.errors import ValidationFailure

    class Corrupt(MemoryCheckpointStore):
        def load(self, key):
            v = super().load(key)
            if v:
                v["accepted"][0][0]["label"] = "MALLORY"
                v["accepted"][2][0]["predicate_uri"] = "urn:invented"
            return v

    c = ExtractionClient({"strategy": "llm_joint"}, provider=Provider(), checkpoint_store=Corrupt())
    c.extract("Alice works at Acme.")
    with pytest.raises(ValidationFailure):
        c.extract("Alice works at Acme.")


def test_deep_repair_is_verified_and_retained_on_checkpoint_resume():
    import json

    from entity_extract import ExtractionClient
    from entity_extract.checkpoints import MemoryCheckpointStore

    class RepairProvider(Provider):
        critiques = 0

        async def complete_json(self, system, user, schema, **kwargs):
            value = await super().complete_json(system, user, schema, **kwargs)
            stage = json.loads(user)["stage"]
            if stage == "relations":
                value.content["assertions"] = []
            if stage == "critique":
                value.content["actions"] = (
                    [{"action": "repair", "window_index": 0}] if self.critiques == 0 else []
                )
                self.critiques += 1
            return value

    p = RepairProvider()
    c = ExtractionClient(provider=p, checkpoint_store=MemoryCheckpointStore())
    first = c.extract("Alice works at Acme.")
    second = c.extract("Alice works at Acme.")
    assert len(first.assertions) == 1 and first.id == second.id
    assert first.assessments[0].verdict == "supported"
    assert p.stages.count("repair") == 1
    assert p.stages.count("verify") == 3
