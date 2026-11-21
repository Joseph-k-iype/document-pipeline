import pytest
from postgres_test_support import postgres_test_url


def test_artifact_store_immutable_verified_and_path_safe(tmp_path):
    from knowledge_docs.errors import SecurityPolicyError
    from knowledge_docs.runtime.artifacts import LocalArtifactStore

    store = LocalArtifactStore(tmp_path)
    ref = store.put(b"immutable evidence", tenant_id="tenant-a", kind="source")
    assert store.get(ref) == b"immutable evidence"
    assert store.put(b"immutable evidence", tenant_id="tenant-a", kind="source") == ref
    with pytest.raises(SecurityPolicyError):
        store.put(b"payload", tenant_id="../escape", kind="source")


def test_ledger_lineage_is_tenant_scoped_and_dependency_traceable(tmp_path):
    from knowledge_docs.errors import ConflictError
    from knowledge_docs.runtime.ledger import Ledger

    ledger = Ledger(postgres_test_url(f"{tmp_path}/ops.db"))
    ledger.put("document", "doc-a", {"name": "a"}, tenant="a")
    ledger.put("artifact", "parse-a", {"sha256": "abc"}, tenant="a", parents=["doc-a"])
    assert ledger.get("document", "doc-a", tenant="b") is None
    assert {x["id"] for x in ledger.trace("doc-a", tenant="a")["nodes"]} == {"doc-a", "parse-a"}
    with pytest.raises(ConflictError):
        ledger.put("document", "doc-a", {"name": "bad"}, tenant="a", expected_revision=99)


def test_acl_grants_revocations_and_tombstones_are_live(tmp_path):
    from knowledge_docs.errors import SecurityPolicyError
    from knowledge_docs.runtime.ledger import Ledger
    from knowledge_docs.runtime.security import Authorization, Principal

    ledger = Ledger(postgres_test_url(f"{tmp_path}/ops.db"))
    auth = Authorization(ledger)
    principal = Principal(tenant_id="t", actor_id="reader", roles=["viewer"], groups=[])
    auth.set_acl("doc", tenant="t", readers=["reader"])
    epoch = auth.epoch("t")
    auth.require_document(principal, "doc")
    auth.set_acl("doc", tenant="t", readers=[])
    assert auth.epoch("t") > epoch
    with pytest.raises(SecurityPolicyError):
        auth.require_document(principal, "doc")
    auth.set_acl("doc", tenant="t", readers=["reader"], deleted=True)
    with pytest.raises(SecurityPolicyError):
        auth.require_document(principal, "doc")


def test_outbox_lease_receipt_and_retry_do_not_duplicate_operations(tmp_path):
    from knowledge_docs.runtime.ledger import Ledger

    ledger = Ledger(postgres_test_url(f"{tmp_path}/ops.db"))
    ledger.enqueue("op", "t", "graph.apply", {"graph": "g"})
    ledger.enqueue("op", "t", "graph.apply", {"graph": "g"})
    claimed = ledger.claim("worker", limit=4)
    assert len(claimed) == 1
    assert ledger.claim("other", limit=4) == []
    ledger.ack("op", "worker", claimed[0]["fence"])
    assert ledger.claim("other", limit=4) == []


def test_workers_claim_only_their_operation_queue(tmp_path):
    from knowledge_docs.runtime.ledger import Ledger

    ledger = Ledger(postgres_test_url(f"{tmp_path}/queues.db"))
    ledger.enqueue("a", "tenant", "documents:deployment-a", {})
    ledger.enqueue("b", "tenant", "documents:deployment-b", {})
    ledger.enqueue("c", "tenant", "graph.apply", {})
    claimed = ledger.claim("worker", kind="documents:deployment-a")
    assert [row["id"] for row in claimed] == ["a"]
    assert [row["id"] for row in ledger.claim("other", kind="documents:deployment-b")] == ["b"]
