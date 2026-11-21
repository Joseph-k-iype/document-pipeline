import os
import uuid

import pytest
from postgres_test_support import postgres_test_url

pytestmark = pytest.mark.integration


@pytest.fixture
def graph():
    if not os.environ.get("KDOCS_INTEGRATION"):
        pytest.skip("Set KDOCS_INTEGRATION=1 after docker compose up -d")
    from knowledge_docs.adapters.falkor import FalkorGraph

    name = "test_" + uuid.uuid4().hex
    backend = FalkorGraph("redis://127.0.0.1:16379", name)
    backend.initialize()
    yield backend
    backend.delete()


def test_graph_authority_is_idempotent_fenced_and_preserves_empty_rows(graph):
    from knowledge_docs.adapters.falkor import EntityRecord, GraphMutation
    from knowledge_docs.errors import ConflictError, ValidationFailure

    mutation = GraphMutation(
        operation_id="op1",
        expected_revision=0,
        entities=[
            EntityRecord(id="supplier", label="Supplier", kind="https://example.org/Supplier")
        ],
    )
    first = graph.apply(mutation)
    assert first["revision"] == 1
    assert graph.apply(mutation) == first
    with pytest.raises(ConflictError):
        graph.apply(
            mutation.model_copy(
                update={"entities": [EntityRecord(id="different", label="Different")]}
            )
        )
    with pytest.raises(ConflictError):
        graph.apply(
            GraphMutation(
                operation_id="op-stale",
                expected_revision=0,
                entities=[EntityRecord(id="other", label="Other")],
            )
        )
    with pytest.raises(ValidationFailure):
        graph.apply(GraphMutation(operation_id="op-empty", expected_revision=1))
    assert graph.head()["revision"] == 1


def test_missing_endpoints_do_not_partially_mutate_graph(graph):
    from knowledge_docs.adapters.falkor import AssertionRecord, EntityRecord, GraphMutation
    from knowledge_docs.errors import ConflictError

    with pytest.raises(ConflictError):
        graph.apply(
            GraphMutation(
                operation_id="bad",
                expected_revision=0,
                entities=[EntityRecord(id="created", label="Should not exist")],
                assertions=[
                    AssertionRecord(
                        id="fact",
                        subject_id="missing",
                        predicate_uri="https://example.org/rel",
                        object_id="created",
                        document_ids=["doc"],
                        evidence_refs=["ev"],
                    )
                ],
            )
        )
    assert graph.head()["revision"] == 0
    assert graph.raw_entities() == []


def test_empty_endpoint_cannot_bypass_preconditions(graph):
    from pydantic import ValidationError

    from knowledge_docs.adapters.falkor import AssertionRecord, EntityRecord, GraphMutation

    for kwargs in [{"subject_id": "", "literal": "x"}, {"subject_id": "created", "object_id": ""}]:
        with pytest.raises(ValidationError):
            graph.apply(
                GraphMutation(
                    operation_id="empty-endpoint",
                    expected_revision=0,
                    entities=[EntityRecord(id="created", label="A")],
                    assertions=[
                        AssertionRecord(
                            id="a",
                            predicate_uri="urn:p",
                            document_ids=["d"],
                            evidence_refs=["e"],
                            **kwargs,
                        )
                    ],
                )
            )
    assert graph.raw_entities() == []
    assert graph.head()["revision"] == 0


def test_sealed_snapshot_is_immutable_and_clone_can_continue(graph):
    from knowledge_docs.adapters.falkor import EntityRecord, GraphMutation
    from knowledge_docs.errors import ConflictError

    graph.apply(
        GraphMutation(
            operation_id="first", expected_revision=0, entities=[EntityRecord(id="a", label="A")]
        )
    )
    graph.seal(expected_revision=1)
    with pytest.raises(ConflictError):
        graph.open_draft()
    with pytest.raises(ConflictError):
        graph.apply(
            GraphMutation(
                operation_id="late", expected_revision=1, entities=[EntityRecord(id="b", label="B")]
            )
        )
    clone = graph.clone(graph.name + "_draft")
    try:
        clone.open_draft()
        clone.apply(
            GraphMutation(
                operation_id="next", expected_revision=1, entities=[EntityRecord(id="b", label="B")]
            )
        )
        assert graph.head()["revision"] == 1
        assert clone.head()["revision"] == 2
    finally:
        clone.delete()


def test_backup_restore_retains_curated_graph(graph, tmp_path):
    from knowledge_docs.adapters.falkor import EntityRecord, GraphMutation

    graph.apply(
        GraphMutation(
            operation_id="curation",
            expected_revision=0,
            entities=[EntityRecord(id="curated", label="Curated fact")],
        )
    )
    backup = graph.backup()
    restored = graph.restore(graph.name + "_restored", backup)
    try:
        assert restored.head()["revision"] == 1
        assert restored.raw_entities()[0]["label"] == "Curated fact"
    finally:
        restored.delete()


def test_commit_without_operational_receipt_reconciles_once(graph, tmp_path, monkeypatch):
    from knowledge_docs.adapters.falkor import EntityRecord, GraphMutation
    from knowledge_docs.runtime.artifacts import LocalArtifactStore
    from knowledge_docs.runtime.graph_writer import GraphWriter
    from knowledge_docs.runtime.ledger import Ledger

    ledger = Ledger(postgres_test_url(f"{tmp_path}/ledger.db"))
    writer = GraphWriter(ledger, LocalArtifactStore(tmp_path / "objects"), graph, "t")
    original = ledger.put

    def fail_receipt(kind, *args, **kwargs):
        if kind == "graph_receipt":
            raise ConnectionError("Simulated outage after graph commit")
        return original(kind, *args, **kwargs)

    monkeypatch.setattr(ledger, "put", fail_receipt)
    operation = GraphMutation(
        operation_id="uncertain", expected_revision=0, entities=[EntityRecord(id="a", label="A")]
    )
    with pytest.raises(ConnectionError):
        writer.apply(operation, actor="operator")
    assert graph.head()["revision"] == 1
    monkeypatch.setattr(ledger, "put", original)
    writer.apply(operation, actor="operator")
    assert graph.head()["revision"] == 1
    assert ledger.get("graph_receipt", "uncertain", tenant="t")["payload"]["revision"] == 1


def test_runtime_candidate_integration_reuses_operation_after_missing_receipt(
    tmp_path, monkeypatch
):
    import os

    if not os.getenv("KDOCS_INTEGRATION"):
        pytest.skip("Requires reference FalkorDB")
    from knowledge_docs.intelligence.extraction import CandidateAssertionSet
    from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
    from knowledge_docs.runtime.security import Principal
    from knowledge_docs.semantic import AssertionRecord, EntityRecord

    runtime = DocumentRuntime(
        RuntimeSettings(
            data_dir=tmp_path,
            falkordb_url="redis://127.0.0.1:16379",
            database_url=postgres_test_url("runtime"),
        )
    )
    actor = Principal(
        tenant_id="recovery-" + uuid.uuid4().hex, actor_id="operator", roles=["operator"]
    )
    ontology = runtime.import_ontology(
        {
            "name": "Recovery",
            "content": "<urn:Company> a <http://www.w3.org/2002/07/owl#Class> . <urn:supplies> a <http://www.w3.org/1999/02/22-rdf-syntax-ns#Property> .",
        },
        actor,
    )
    runtime.submit_files([("source.txt", "text/plain", b"Acme supplies components.")], actor)
    runtime.run_pending()
    doc = runtime.document(runtime.documents(actor)[0]["id"], actor)["document"]
    candidate = CandidateAssertionSet(
        id="candidate",
        document_generation_id=doc["generation_id"],
        ontology_version_id=ontology["version_id"],
        entities=[EntityRecord(id="company", label="Acme", kind="urn:Company")],
        mentions=[],
        assertions=[
            AssertionRecord(
                id="fact",
                subject_id="company",
                predicate_uri="urn:supplies",
                literal="components",
                document_ids=[doc["document_id"]],
                evidence_refs=[doc["evidence"][0]["evidence_id"]],
                ontology_version=ontology["version_id"],
            )
        ],
        model="fixture",
        usage={},
    )
    original = runtime.ledger.put
    failed = False

    def interrupted(kind, *args, **kwargs):
        nonlocal failed
        if kind == "graph_receipt" and not failed:
            failed = True
            raise RuntimeError("simulated receipt interruption")
        return original(kind, *args, **kwargs)

    monkeypatch.setattr(runtime.ledger, "put", interrupted)
    with pytest.raises(RuntimeError):
        runtime.integrate_candidates(candidate, actor)
    graph = runtime.graph_for(actor)
    assert graph.head()["revision"] == 1
    receipt = runtime.integrate_candidates(candidate, actor)
    assert receipt["revision"] == 1
    assert graph.head()["revision"] == 1
    graph.delete()


def test_large_candidate_batches_recover_and_block_premature_release(tmp_path, monkeypatch):
    if not os.getenv("KDOCS_INTEGRATION"):
        pytest.skip("Requires reference FalkorDB")
    from knowledge_docs.errors import ConflictError
    from knowledge_docs.intelligence.extraction import CandidateAssertionSet
    from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
    from knowledge_docs.runtime.extensions import RuntimeAdapters
    from knowledge_docs.runtime.security import Principal
    from knowledge_docs.semantic import EntityRecord

    runtime = DocumentRuntime(
        RuntimeSettings(
            data_dir=tmp_path,
            falkordb_url="redis://127.0.0.1:16379",
            database_url=postgres_test_url("runtime"),
        ),
        adapters=RuntimeAdapters(search_factory=lambda *args: None),
    )
    actor = Principal(tenant_id=uuid.uuid4().hex, actor_id="operator", roles=["operator"])
    candidate = CandidateAssertionSet(
        id="large",
        document_generation_id="fixture",
        ontology_version_id="fixture",
        entities=[EntityRecord(id=f"entity-{n}", label=f"Entity {n}") for n in range(401)],
        assertions=[],
        mentions=[],
        model="fixture",
        usage={},
    )
    graph = runtime.graph_for(actor)
    original = runtime._write_graph
    calls = 0

    def interrupted(operation, principal, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise ConnectionError("Interruption between bounded batches")
        return original(operation, principal, **kwargs)

    try:
        monkeypatch.setattr(runtime, "_write_graph", interrupted)
        with pytest.raises(ConnectionError):
            runtime.integrate_candidates(candidate, actor)
        assert len(graph.raw_entities()) == 200
        with pytest.raises(ConflictError, match="integration"):
            runtime.create_release({"document_ids": ["fixture"]}, actor)
        monkeypatch.setattr(runtime, "_write_graph", original)
        marker = runtime.integrate_candidates(candidate, actor)
        assert marker["revision"] == 3
        assert len(graph.raw_entities()) == 401
        assert runtime.integrate_candidates(candidate, actor)["revision"] == 3
        assert graph.head()["revision"] == 3
        group = runtime.ledger.list("integration_group", tenant=actor.tenant_id)[0]["payload"]
        assert group["state"] == "complete" and group["batches"] == 3
        with pytest.raises(ConflictError, match="different integration payload"):
            runtime.integrate_candidates(candidate.model_copy(update={"entities": []}), actor)
    finally:
        graph.delete()


def test_execution_guard_fences_takeover_and_expiry_inside_fact_query(graph, monkeypatch):
    import time

    from knowledge_docs.errors import ConflictError
    from knowledge_docs.semantic import EntityRecord, GraphMutation

    now = time.time()
    old = {
        "id": "job",
        "tenant_id": "t",
        "owner": "old",
        "fence": 1,
        "issued_at": now,
        "lease_until": now + 90,
    }
    new = {**old, "owner": "new", "fence": 2}
    operation = GraphMutation(
        operation_id="late-effect",
        expected_revision=0,
        entities=[EntityRecord(id="late", label="Late")],
    )
    original = graph._rows
    injected = []

    def take_over_before_send(query, params=None):
        if "CREATE (op:AppliedOperation" in query and not injected:
            injected.append(True)
            graph.register_execution_guard(new)
        return original(query, params)

    monkeypatch.setattr(graph, "_rows", take_over_before_send)
    with pytest.raises(ConflictError):
        graph.apply(operation, execution_guard=old)
    assert injected and graph.head()["revision"] == 0
    assert graph.raw_entities() == []
    monkeypatch.setattr(graph, "_rows", original)
    assert graph.apply(operation, execution_guard=new)["revision"] == 1
    assert graph.head()["revision"] == 1


def test_execution_guard_expiry_is_checked_by_same_effect_query(graph, monkeypatch):
    import time

    from knowledge_docs.errors import ConflictError
    from knowledge_docs.semantic import EntityRecord, GraphMutation

    guard = {
        "id": "job",
        "tenant_id": "t",
        "owner": "worker",
        "fence": 1,
        "issued_at": time.time(),
        "lease_until": time.time() + 90,
    }
    operation = GraphMutation(
        operation_id="expired-effect",
        expected_revision=0,
        entities=[EntityRecord(id="expired", label="Expired")],
    )
    original = graph._rows
    injected = []

    def expire_before_send(query, params=None):
        if "CREATE (op:AppliedOperation" in query:
            injected.append(True)
            # Simulate request transport crossing expiry without sleeping: the
            # generated query must reject this expired finite lease itself.
            params = {**params, "execution_guard_lease_until": int(time.time() * 1000) - 1}
        return original(query, params)

    monkeypatch.setattr(graph, "_rows", expire_before_send)
    with pytest.raises(ConflictError):
        graph.apply(operation, execution_guard=guard)
    assert injected and graph.head()["revision"] == 0 and graph.raw_entities() == []


def test_claimed_graph_ack_without_sql_receipt_reconciles_under_new_fence(
    graph, tmp_path, monkeypatch
):
    import time

    from sqlalchemy import update

    from knowledge_docs.runtime.artifacts import LocalArtifactStore
    from knowledge_docs.runtime.graph_writer import GraphWriter
    from knowledge_docs.runtime.ledger import Ledger, outbox
    from knowledge_docs.semantic import EntityRecord, GraphMutation

    ledger = Ledger(postgres_test_url(f"{tmp_path}/claimed-graph.db"))
    artifacts = LocalArtifactStore(tmp_path / "objects")
    ledger.enqueue("job", "t", "documents", {})
    a = ledger.claim("a", lease_seconds=90)[0]
    operation = GraphMutation(
        operation_id="uncertain-claimed",
        expected_revision=0,
        entities=[EntityRecord(id="accepted-once", label="Accepted once")],
    )
    commit = ledger.commit_claim

    def interrupt_receipt(claim, *, records, **kwargs):
        if any(record["kind"] == "graph_receipt" for record in records):
            raise ConnectionError("SQL receipt interrupted after graph acknowledgement")
        return commit(claim, records=records, **kwargs)

    monkeypatch.setattr(ledger, "commit_claim", interrupt_receipt)
    with pytest.raises(ConnectionError):
        GraphWriter(ledger, artifacts, graph, "t", claim=a).apply(operation, actor="op")
    assert graph.head()["revision"] == 1
    with ledger.engine.begin() as conn:
        conn.execute(update(outbox).where(outbox.c.id == "job").values(lease_until=time.time() - 1))
    b = ledger.claim("b", lease_seconds=90)[0]
    monkeypatch.setattr(ledger, "commit_claim", commit)
    GraphWriter(ledger, artifacts, graph, "t", claim=b).apply(operation, actor="op")
    assert graph.head()["revision"] == 1
    assert len(graph.raw_entities()) == 1
    assert (
        ledger.get("graph_receipt", operation.operation_id, tenant="t")["payload"]["checksum"]
        == graph.marker(operation.operation_id)["checksum"]
    )


def test_execution_guards_fail_closed_outside_clock_and_lease_bounds(graph):
    import time

    from knowledge_docs.errors import ConflictError, ValidationFailure

    now = time.time()
    guard = {
        "id": "job",
        "tenant_id": "t",
        "owner": "worker",
        "fence": 1,
        "issued_at": now,
        "lease_until": now + 90,
    }
    with pytest.raises(ConflictError, match="clock-skew"):
        graph.register_execution_guard({**guard, "issued_at": now - 5})
    with pytest.raises(ValidationFailure, match="lease horizon"):
        graph.register_execution_guard({**guard, "lease_until": now + 4000})
    with pytest.raises(ConflictError):
        graph.register_execution_guard({**guard, "lease_until": now + 1})
    graph.register_execution_guard(guard)
    with pytest.raises(ConflictError):
        graph.register_execution_guard({**guard, "owner": "another-owner"})
    assert graph.head()["revision"] == 0
