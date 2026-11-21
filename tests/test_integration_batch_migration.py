"""Integration retries retain effects and receipts when adapter bounds change."""

from contextlib import contextmanager

import pytest
from postgres_test_support import postgres_test_url

from knowledge_docs.errors import ConflictError, ResourceLimitError, SecurityPolicyError
from knowledge_docs.identity import digest, identifier
from knowledge_docs.intelligence.extraction import CandidateAssertionSet
from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
from knowledge_docs.runtime.security import Principal
from knowledge_docs.semantic import AssertionRecord, EntityRecord, GraphMutation


class BoundedGraph:
    name = "draft"
    maximum_assertions_per_operation = 32

    def __init__(self):
        self.revision = 0
        self.entities = {}
        self.assertions = {}
        self.markers = {}
        self.writes = []

    def head(self):
        return {"revision": self.revision, "state": "draft"}

    def marker(self, operation_id):
        return self.markers.get(operation_id)

    def entities_by_ids(self, ids):
        return [self.entities[id] for id in ids if id in self.entities]

    def apply(self, operation):
        if marker := self.marker(operation.operation_id):
            if marker["checksum"] != digest(operation):
                raise ConflictError("Changed operation")
            return marker
        if len(operation.assertions) > self.maximum_assertions_per_operation:
            raise ResourceLimitError("Unsafe legacy operation")
        if operation.expected_revision != self.revision:
            raise ConflictError("Stale revision")
        if any(a.id in self.assertions for a in operation.assertions):
            raise ConflictError("Duplicate assertion")
        self.entities.update({e.id: e.model_dump() for e in operation.entities})
        self.assertions.update({a.id: a.model_dump() for a in operation.assertions})
        self.revision += 1
        self.writes.append(operation)
        marker = {"checksum": digest(operation), "revision": self.revision}
        self.markers[operation.operation_id] = marker
        return marker


@pytest.fixture
def work(tmp_path):
    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime"))
    )
    actor = Principal(tenant_id="t", actor_id="operator", roles=["operator"])
    runtime.authorization.set_acl("doc", tenant="t", readers=[actor.actor_id])

    def document(id, principal):
        runtime.authorization.require_document(principal, id)
        return {"document": {"evidence": [{"evidence_id": "ev"}]}}

    runtime.document = document
    return runtime, actor, BoundedGraph()


def candidate(count=230, entity_count=1):
    return CandidateAssertionSet(
        id="candidate",
        document_generation_id="parse",
        model="fixture",
        usage={},
        mentions=[],
        entities=[
            EntityRecord(
                id=f"e{i}", label=f"Entity {i}", kind="urn:knowledge-docs:open:class:thing"
            )
            for i in range(entity_count)
        ],
        assertions=[
            AssertionRecord(
                id=f"a{i}",
                subject_id="e0",
                literal=str(i),
                predicate_uri="urn:knowledge-docs:open:property:value",
                document_ids=["doc"],
                evidence_refs=["ev"],
            )
            for i in range(count)
        ],
    )


def seed_legacy(runtime, actor, graph, value, *, committed, unbatched=False):
    batch_id = value.id if unbatched else identifier("candidate-batch", value.id, "assertions", 0)
    operation = GraphMutation(
        operation_id="legacy-operation",
        expected_revision=0,
        entities=value.entities if unbatched else [],
        assertions=value.assertions[:200],
    )
    ref = runtime.artifacts.put(operation.model_dump_json().encode(), tenant_id="t", kind="plans")
    runtime._save(
        "integration_plan",
        identifier("integration-plan", batch_id, graph.name),
        {
            "state": "requested",
            "candidate": batch_id,
            "graph": graph.name,
            "operation": ref.model_dump(),
        },
        actor,
        expected_revision=0,
    )
    runtime._save(
        "graph_intent",
        operation.operation_id,
        {
            "checksum": digest(operation),
            "graph": graph.name,
            "operation": ref.model_dump(),
            "expected_revision": 0,
            "approval_refs": [],
        },
        actor,
        expected_revision=0,
    )
    if committed:
        # Seed an old authoritative effect directly; never issue a 200-assertion query.
        graph.entities.update({e.id: e.model_dump() for e in value.entities})
        graph.assertions.update({a.id: a.model_dump() for a in operation.assertions})
        graph.revision = 1
        graph.markers[operation.operation_id] = {"checksum": digest(operation), "revision": 1}
    return operation


@pytest.mark.parametrize("committed", [False, True])
@pytest.mark.parametrize("unbatched", [False, True])
def test_retry_reconciles_legacy_effect_before_rebatching(work, committed, unbatched):
    runtime, actor, graph = work
    value = candidate(100 if unbatched else 230)
    old = seed_legacy(runtime, actor, graph, value, committed=committed, unbatched=unbatched)
    runtime.integrate_candidates(value, actor, graph=graph)
    assert set(graph.assertions) == {f"a{i}" for i in range(len(value.assertions))}
    assert all(len(op.assertions) <= 32 for op in graph.writes)
    assert sum(len(op.assertions) for op in graph.writes) == (
        len(value.assertions) - len(old.assertions) if committed else len(value.assertions)
    )
    if committed:
        receipt = runtime.ledger.get("graph_receipt", old.operation_id, tenant="t")
        assert receipt["payload"]["checksum"] == digest(old)
        assert runtime.ledger.get("graph_outcome", old.operation_id, tenant="t") is None
    else:
        assert (
            runtime.ledger.get("graph_outcome", old.operation_id, tenant="t")["payload"]["state"]
            == "cancelled_stale"
        )
    revision = graph.revision
    assert runtime.integrate_candidates(value, actor, graph=graph)["revision"] == revision
    assert graph.revision == revision


def test_legacy_migration_checks_current_access_before_cancelling(work):
    runtime, actor, graph = work
    value = candidate()
    old = seed_legacy(runtime, actor, graph, value, committed=False)
    runtime.authorization.set_acl("doc", tenant="t", readers=[])
    with pytest.raises(SecurityPolicyError):
        runtime.integrate_candidates(value, actor, graph=graph)
    assert graph.writes == []
    assert runtime.ledger.get("graph_outcome", old.operation_id, tenant="t") is None


def test_integration_drains_shared_writers_before_reconciling_legacy_plan(work, monkeypatch):
    runtime, actor, graph = work
    seed_legacy(runtime, actor, graph, candidate(), committed=False)
    original = runtime.ledger.corpus_guard

    @contextmanager
    def guard(tenant, corpus, *, exclusive=False):
        assert exclusive, "Migration must drain writers holding the old shared guard"
        with original(tenant, corpus, exclusive=exclusive):
            yield

    monkeypatch.setattr(runtime.ledger, "corpus_guard", guard)
    runtime.integrate_candidates(candidate(), actor, graph=graph)


def test_401_entity_retry_keeps_completed_batch_receipts(work, monkeypatch):
    runtime, actor, graph = work
    value = candidate(0, 401)
    original = runtime._write_graph
    calls = 0

    def interrupt(operation, principal, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise ConnectionError("Between batches")
        return original(operation, principal, **kwargs)

    monkeypatch.setattr(runtime, "_write_graph", interrupt)
    with pytest.raises(ConnectionError):
        runtime.integrate_candidates(value, actor, graph=graph)
    monkeypatch.setattr(runtime, "_write_graph", original)
    assert runtime.integrate_candidates(value, actor, graph=graph)["revision"] == 3
    assert len(graph.entities) == 401
    assert runtime.integrate_candidates(value, actor, graph=graph)["revision"] == 3
    group = runtime.ledger.list("integration_group", tenant="t")[0]["payload"]
    assert group["batches"] == 3
    with pytest.raises(ConflictError, match="different integration payload"):
        runtime.integrate_candidates(value.model_copy(update={"entities": []}), actor, graph=graph)


def test_small_candidate_preserves_single_atomic_operation(work):
    runtime, actor, graph = work
    assert runtime.integrate_candidates(candidate(1), actor, graph=graph)["revision"] == 1
    assert len(graph.writes[0].entities) == len(graph.writes[0].assertions) == 1


def test_interrupted_migration_keeps_group_pending_before_cancellation(work, monkeypatch):
    runtime, actor, graph = work
    value = candidate()
    seed_legacy(runtime, actor, graph, value, committed=False)
    original = runtime._save

    def interrupt(kind, *args, **kwargs):
        result = original(kind, *args, **kwargs)
        if kind == "graph_outcome":
            raise ConnectionError("After cancelling old intent")
        return result

    monkeypatch.setattr(runtime, "_save", interrupt)
    with pytest.raises(ConnectionError):
        runtime.integrate_candidates(value, actor, graph=graph)
    group = runtime.ledger.get(
        "integration_group", identifier("integration-group", value.id, graph.name), tenant="t"
    )
    assert group is not None and group["payload"]["state"] == "requested"
    monkeypatch.setattr(runtime, "_save", original)
    runtime.integrate_candidates(value, actor, graph=graph)
    assert len(graph.assertions) == 230
