import pytest
from test_client import Provider


def result():
    from entity_extract import ExtractionClient

    return ExtractionClient({"strategy": "llm_joint"}, provider=Provider()).extract(
        "Alice works at Acme."
    )


def test_candidate_graph_write_is_idempotent_and_separate_execution():
    from entity_extract import ExtractionClient
    from entity_extract.graphs.memory import MemoryGraph

    graph = MemoryGraph("test")
    client = ExtractionClient(provider=Provider(), graph=graph)
    extracted = result()
    written = client.write(extracted)
    assert written.receipts[0]["revision"] == 1
    assert client.write(extracted).receipts == written.receipts
    assert len(graph.assertions_by_ids([extracted.assertions[0].id])) == 1
    assert written.provenance.context.run_id != extracted.provenance.context.run_id
    assert "_kg_delta" in {r.record_type for r in written.metadata.records}
    assert all(a.state == "candidate" for a in extracted.assertions)


def test_lifecycle_approval_is_bound_to_target_and_requires_authority():
    from entity_extract.errors import SecurityPolicyError
    from entity_extract.lifecycle import LifecycleClient
    from entity_extract.metadata import Approval
    from entity_extract.storage import MemoryMetadataStore

    extracted = result()
    c = LifecycleClient(MemoryMetadataStore(tenant_id="local"))
    approval = Approval(
        target_ref=extracted.id,
        target_digest=extracted.fingerprint,
        decision="approved",
        authority_ref="host",
        policy_revision="p1",
        approving_actor_ref="reviewer",
        method="human",
        tenant_id="local",
    )
    with pytest.raises(SecurityPolicyError):
        c.record(approval)
    c = LifecycleClient(
        MemoryMetadataStore(tenant_id="local"), authorize=lambda action, record: True
    )
    lifecycle = c.record(approval)
    assert lifecycle.records[0].target_digest == approval.target_digest
    assert lifecycle.records[0].run_id == lifecycle.provenance.context.run_id
    assert approval.id not in {r.id for r in extracted.metadata.records}


def test_partial_graph_write_denied():
    from entity_extract import ExtractionClient
    from entity_extract.errors import ValidationFailure
    from entity_extract.graphs.memory import MemoryGraph

    with pytest.raises(ValidationFailure):
        ExtractionClient(provider=Provider(), graph=MemoryGraph("test")).write(
            result().model_copy(update={"state": "partial"})
        )


def test_approval_gate_rechecks_revocation_and_preserves_history():
    from entity_extract import ExtractionClient, ExtractionPolicy
    from entity_extract.errors import SecurityPolicyError, ValidationFailure
    from entity_extract.graphs.memory import MemoryGraph
    from entity_extract.identity import digest
    from entity_extract.lifecycle import LifecycleClient
    from entity_extract.metadata import Approval
    from entity_extract.storage import MemoryMetadataStore

    r = result()
    store = MemoryMetadataStore(tenant_id="local")
    lifecycle = LifecycleClient(store, authorize=lambda *args: True)
    approved = lifecycle.record(
        Approval(
            target_ref=r.id,
            target_digest=digest(r),
            decision="approved",
            authority_ref="host",
            policy_revision="p",
            approving_actor_ref="reviewer",
            method="human",
            tenant_id="local",
        )
    ).records[0]

    def current(**kwargs):
        a = store.get(approved.logical_id)
        return (
            a.decision == "approved"
            and a.target_ref == kwargs["result"].id
            and a.target_digest == digest(kwargs["result"])
            and approved.id in kwargs["approval_refs"]
        )

    c = ExtractionClient(
        provider=Provider(),
        graph=MemoryGraph("approval"),
        policy=ExtractionPolicy(requires_graph_approval=True, approval_authorizer=current),
    )
    with pytest.raises(SecurityPolicyError):
        c.write(r)
    assert c.write(r, approval_refs=(approved.id,)).receipts
    revoked = approved.model_copy(
        update={
            "id": "revoked",
            "previous_id": approved.id,
            "revision": 2,
            "decision": "revoked",
            "run_id": None,
            "operation_id": None,
        }
    )
    lifecycle.record(revoked)
    with pytest.raises(SecurityPolicyError):
        c.write(r, approval_refs=(approved.id,))
    with pytest.raises(ValidationFailure):
        lifecycle.record(
            revoked.model_copy(
                update={
                    "id": "rebind",
                    "revision": 3,
                    "previous_id": "revoked",
                    "target_digest": "different",
                }
            )
        )
    assert len(store.history(approved.logical_id)) == 2


def test_evaluation_layers_are_separate_executions():
    from chunk_embed.provenance import ExecutionContext
    from entity_extract.evaluation import EvaluationClient
    from entity_extract.metadata import MetricDefinition

    definition = MetricDefinition(
        name="coverage",
        meaning="Required evidence returned",
        scorer_revision="exact-v1",
        tenant_id="t",
    )
    evaluator = EvaluationClient(
        [(definition, lambda p, g: (len(set(p) & set(g)) / len(g), len(g), 0))],
        authorize=lambda *args: True,
    )
    results = [
        evaluator.evaluate(
            ["e1"],
            ["e1", "e2"],
            target_ref="r",
            target_digest="a" * 64,
            dataset_ref="fixtures",
            dataset_revision="1",
            label_revision="1",
            context=ExecutionContext(tenant_id="t"),
            category=category,
        )
        for category in ("retrieval_evidence", "answer_quality")
    ]
    assert results[0].provenance.context.run_id != results[1].provenance.context.run_id
    assert results[0].records[-1].results[0].value == 0.5


def test_empty_extraction_has_no_fabricated_graph_mutation():
    from types import SimpleNamespace

    from entity_extract import ExtractionClient
    from entity_extract.graphs.memory import MemoryGraph

    class Empty(Provider):
        async def complete_json(self, *args, **kwargs):
            return SimpleNamespace(
                content={"entities": [], "assertions": []}, model="test-model", usage={}
            )

    g = MemoryGraph("empty")
    c = ExtractionClient({"strategy": "llm_joint"}, provider=Empty(), graph=g)
    written = c.write(c.extract("Nothing asserted."))
    assert written.receipts == () and written.manifest.operation_ids == ()
    assert g.head()["revision"] == 0
    assert not any(r.record_type == "_kg_delta" for r in written.metadata.records)


def test_large_entity_only_write_has_no_empty_trailing_batch():
    import json
    import re
    from types import SimpleNamespace

    from entity_extract import ExtractionClient
    from entity_extract.errors import ValidationFailure
    from entity_extract.graphs.memory import MemoryGraph

    class EntitiesOnly(Provider):
        async def complete_json(self, system, user, schema, **kwargs):
            entities = []
            for b in json.loads(user)["blocks"]:
                for m in re.finditer(r"\bE\d+\b", b["text"]):
                    entities.append(
                        {
                            "local_id": str(m.start()),
                            "label": m.group(),
                            "class_uri": "urn:knowledge-docs:open:class:entity",
                            "evidence": [
                                {
                                    "block_id": b["block_id"],
                                    "start": b["start"] + m.start(),
                                    "end": b["start"] + m.end(),
                                    "quote": m.group(),
                                }
                            ],
                        }
                    )
            return SimpleNamespace(
                model="test-model", usage={}, content={"entities": entities, "assertions": []}
            )

    class StrictGraph(MemoryGraph):
        def apply(self, mutation):
            if not mutation.entities and not mutation.assertions:
                raise ValidationFailure("Empty mutation forbidden")
            return super().apply(mutation)

    c = ExtractionClient(
        {"strategy": "llm_joint", "window_chars": 128},
        provider=EntitiesOnly(),
        graph=StrictGraph("entity-only"),
    )
    r = c.extract(" ".join("E" + str(i) for i in range(240)))
    assert len(r.entities) > 200 and not r.assertions
    w = c.write(r)
    assert len(w.receipts) == 2
    assert all(m.entities for m in w.manifest.mutations)


def test_partial_write_requires_separate_explicit_opt_in():
    from entity_extract import ExtractionClient
    from entity_extract.graphs.memory import MemoryGraph

    c = ExtractionClient(
        {"strategy": "llm_joint", "window_chars": 128, "allow_partial": True},
        provider=Provider(),
        graph=MemoryGraph("partial-opt-in"),
    )
    r = c.extract("Alice works at Acme. " + "x" * 200)
    assert r.state == "partial"
    written = c.write(r, allow_partial=True)
    assert written.receipts and r.state == "partial"
