import pytest
from postgres_test_support import postgres_test_url

from knowledge_docs.errors import ConflictError, SecurityPolicyError
from knowledge_docs.identity import digest
from knowledge_docs.runtime.artifacts import LocalArtifactStore
from knowledge_docs.runtime.graph_writer import GraphWriter
from knowledge_docs.runtime.ledger import Ledger
from knowledge_docs.semantic import EntityRecord, GraphMutation


class GuardedGraph:
    name = "draft"
    supports_execution_guards = True

    def __init__(self):
        self.applied = []
        self.guards = []
        self.after_apply = lambda: None

    def register_execution_guard(self, guard):
        self.guards.append(guard)

    def apply(self, operation, *, execution_guard=None):
        self.applied.append(operation.operation_id)
        self.after_apply()
        return {
            "operation_id": operation.operation_id,
            "checksum": digest(operation),
            "revision": 1,
        }


@pytest.fixture
def graph_work(tmp_path):
    ledger = Ledger(postgres_test_url(f"{tmp_path}/db"), clock=lambda: 100)
    ledger.enqueue("j", "t", "documents", {})
    claim = ledger.claim("old", lease_seconds=60)[0]
    return ledger, LocalArtifactStore(tmp_path / "objects"), GuardedGraph(), claim


def mutation():
    return GraphMutation(
        operation_id="op", expected_revision=0, entities=[EntityRecord(id="e", label="Entity")]
    )


def test_worker_losing_claim_after_artifact_ack_cannot_accept_intent_or_effect(
    graph_work, monkeypatch
):
    ledger, artifacts, graph, claim = graph_work
    original = artifacts.put

    def put(*args, **kwargs):
        result = original(*args, **kwargs)
        ledger.clock = lambda: 161
        new = ledger.claim("new", lease_seconds=60)[0]
        ledger.commit_claim(new, records=[], terminal_state="complete")
        return result

    monkeypatch.setattr(artifacts, "put", put)
    with pytest.raises(ConflictError):
        GraphWriter(ledger, artifacts, graph, "t", claim=claim).apply(mutation(), actor="op")
    assert graph.applied == []
    assert ledger.get("graph_intent", "op", tenant="t") is None
    assert ledger.get("graph_receipt", "op", tenant="t") is None


def test_policy_revoked_after_artifact_ack_blocks_unclaimed_direct_write(graph_work, monkeypatch):
    ledger, artifacts, graph, _ = graph_work
    allowed = [True]
    original = artifacts.put

    def put(*args, **kwargs):
        result = original(*args, **kwargs)
        allowed[0] = False
        return result

    def admission():
        if not allowed[0]:
            raise SecurityPolicyError("Current source policy denied")

    monkeypatch.setattr(artifacts, "put", put)
    with pytest.raises(SecurityPolicyError):
        GraphWriter(ledger, artifacts, graph, "t", admission=admission).apply(
            mutation(), actor="op"
        )
    assert graph.applied == []
    assert ledger.get("graph_intent", "op", tenant="t") is None


def test_effect_ack_after_claim_loss_remains_unaccepted_for_reconciliation(graph_work):
    ledger, artifacts, graph, claim = graph_work

    def takeover():
        ledger.clock = lambda: 161
        new = ledger.claim("new", lease_seconds=60)[0]
        ledger.commit_claim(new, records=[], terminal_state="complete")

    graph.after_apply = takeover
    with pytest.raises(ConflictError):
        GraphWriter(ledger, artifacts, graph, "t", claim=claim).apply(mutation(), actor="op")
    assert graph.applied == ["op"]
    assert ledger.get("graph_intent", "op", tenant="t") is not None
    assert ledger.get("graph_receipt", "op", tenant="t") is None


def test_claimed_custom_graph_without_sink_guard_fails_closed(graph_work):
    ledger, artifacts, graph, claim = graph_work
    graph.supports_execution_guards = False
    with pytest.raises(ConflictError, match="execution guard"):
        GraphWriter(ledger, artifacts, graph, "t", claim=claim).apply(mutation(), actor="op")
    assert graph.applied == []


def test_guard_uses_renewed_sql_lease_without_mutating_operation_checksum(graph_work):
    ledger, artifacts, graph, claim = graph_work
    renewed = ledger.renew_claim(claim, lease_seconds=120)
    operation = mutation()
    before = digest(operation)
    GraphWriter(ledger, artifacts, graph, "t", claim=claim).apply(operation, actor="op")
    assert graph.guards[-1]["lease_until"] == renewed.lease_until
    assert graph.guards[-1]["fence"] == claim["fence"]
    assert digest(operation) == before


def test_policy_revoked_after_graph_ack_leaves_uncertain_effect_unaccepted(graph_work):
    ledger, artifacts, graph, _ = graph_work
    allowed = [True]

    def admission():
        if not allowed[0]:
            raise SecurityPolicyError("Current source policy denied")

    def revoke():
        allowed[0] = False

    graph.after_apply = revoke
    with pytest.raises(SecurityPolicyError):
        GraphWriter(ledger, artifacts, graph, "t", admission=admission).apply(
            mutation(), actor="op"
        )
    assert graph.applied == ["op"]
    assert ledger.get("graph_intent", "op", tenant="t") is not None
    assert ledger.get("graph_receipt", "op", tenant="t") is None
