import pytest
from postgres_test_support import postgres_test_url

from knowledge_docs.errors import ConflictError
from knowledge_docs.runtime.ledger import Ledger


@pytest.fixture
def ledger(tmp_path):
    instance = Ledger(postgres_test_url(f"{tmp_path}/claims.db"))
    instance.clock = lambda: 100.0
    return instance


def test_expired_retry_cannot_mutate_even_before_takeover(ledger):
    ledger.enqueue("j", "t", "documents", {})
    a = ledger.claim("a", lease_seconds=5)[0]
    ledger.clock = lambda: 106.0
    with pytest.raises(ConflictError):
        ledger.retry("j", "a", a["fence"])


def test_stale_owner_cannot_commit_records_or_checkpoint(ledger):
    ledger.enqueue("j", "t", "documents", {})
    a = ledger.claim("a", lease_seconds=5)[0]
    ledger.clock = lambda: 106.0
    b = ledger.claim("b", lease_seconds=5)[0]
    with pytest.raises(ConflictError):
        ledger.commit_claim(
            a, records=[{"kind": "document", "id": "d", "payload": {}}], checkpoint={"stage": "old"}
        )
    assert ledger.get("document", "d", tenant="t") is None
    ledger.commit_claim(
        b,
        records=[{"kind": "document", "id": "d", "payload": {"ok": True}}],
        checkpoint={"stage": "done"},
        terminal_state="complete",
    )
    assert ledger.get("document", "d", tenant="t")["payload"] == {"ok": True}
    assert ledger.get("work_checkpoint", "j", tenant="t")["payload"] == {"stage": "done"}


def test_renewal_longer_than_original_lease_and_attempt_history(ledger):
    ledger.enqueue("j", "t", "documents", {})
    a = ledger.claim("a", lease_seconds=900)[0]
    for current in [999.0, 1800.0, 2600.0]:
        ledger.clock = lambda current=current: current
        a = ledger.renew_claim(a, lease_seconds=900)
    ledger.commit_claim(a, records=[], checkpoint=None, terminal_state="complete")
    attempts = ledger.claim_history("j", tenant="t")
    assert len(attempts) == 1
    assert attempts[0]["outcome"] == "complete"


def test_final_attempt_crash_is_visible_and_immutable(ledger):
    ledger.put("job", "j", {"state": "queued"}, tenant="t")
    ledger.enqueue("j", "t", "documents", {})
    a = ledger.claim("a", lease_seconds=5, max_attempts=1)[0]
    ledger.clock = lambda: 106.0
    receipt = ledger.expire_claims(queue_kind="documents")
    assert receipt.exhausted == ["j"]
    assert ledger.get("job", "j", tenant="t")["payload"]["state"] == "failed"
    assert ledger.claim("b") == []
    with pytest.raises(ConflictError):
        ledger.renew_claim(a, lease_seconds=5)


def test_reusable_release_claim_rejects_second_owner_and_reclaims_after_expiry(ledger):
    a = ledger.acquire_claim("r", tenant="t", kind="release.build", owner="a", lease_seconds=5)
    assert a is not None
    assert ledger.acquire_claim("r", tenant="t", kind="release.build", owner="b") is None
    ledger.clock = lambda: 106.0
    b = ledger.acquire_claim("r", tenant="t", kind="release.build", owner="b")
    assert b.fence > a.fence
    with pytest.raises(ConflictError):
        ledger.assert_claim(a)


def test_claim_commit_rolls_back_all_records_on_revision_conflict(ledger):
    ledger.enqueue("j", "t", "documents", {})
    a = ledger.claim("a")[0]
    ledger.put("document", "second", {}, tenant="t")
    with pytest.raises(ConflictError):
        ledger.commit_claim(
            a,
            records=[
                {"kind": "document", "id": "first", "payload": {}},
                {"kind": "document", "id": "second", "payload": {}, "expected_revision": 0},
            ],
            checkpoint=None,
        )
    assert ledger.get("document", "first", tenant="t") is None


def test_legacy_ledger_schema_upgrade_preserves_pending_and_active_claims(tmp_path):
    from sqlalchemy import create_engine, inspect, text

    url = postgres_test_url(f"{tmp_path}/legacy.db")
    with create_engine(url).begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE outbox (id VARCHAR(256) PRIMARY KEY, tenant VARCHAR(128) NOT NULL, kind VARCHAR(128) NOT NULL, payload JSON NOT NULL, checksum VARCHAR(64) NOT NULL, state VARCHAR(32) NOT NULL, owner VARCHAR(128), fence INTEGER NOT NULL, attempts INTEGER NOT NULL, lease_until FLOAT NOT NULL, available_at FLOAT NOT NULL)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO outbox VALUES ('legacy','t','documents','{}','legacy-checksum','leased','old',4,5,99,0)"
            )
        )
    ledger = Ledger(url, clock=lambda: 100)
    assert {"claim_attempts", "read_snapshots", "snapshot_entries"} <= set(
        inspect(ledger.engine).get_table_names()
    )
    assert ledger.expire_claims(queue_kind="documents").exhausted == ["legacy"]
    assert ledger.get("work_failure", "legacy", tenant="t")["payload"]["fence"] == 4


def test_publication_pointer_eligibility_and_audit_rollback_together(ledger, monkeypatch):
    release = ledger.put(
        "release",
        "r",
        {
            "corpus_id": "default",
            "state": "ready",
            "validation": {"conforms": True},
            "manifest": {"digest": "x"},
            "graph": "g",
            "index": "i",
        },
        tenant="t",
    )
    original = ledger._put_record

    def fail_release(conn, kind, *args, **kwargs):
        if kind == "release":
            raise RuntimeError("publication interrupted")
        return original(conn, kind, *args, **kwargs)

    monkeypatch.setattr(ledger, "_put_record", fail_release)
    with pytest.raises(RuntimeError):
        ledger.publish_release(
            tenant="t",
            corpus_id="default",
            release_id="r",
            expected_pointer_revision=0,
            expected_release_revision=release["revision"],
            actor="op",
        )
    assert ledger.get("active_release", "default", tenant="t") is None
    assert ledger.get("publication", "r", tenant="t") is None
    monkeypatch.setattr(ledger, "_put_record", original)
    published = ledger.publish_release(
        tenant="t",
        corpus_id="default",
        release_id="r",
        expected_pointer_revision=0,
        expected_release_revision=release["revision"],
        actor="op",
    )
    assert published["payload"]["state"] == "published"
    assert ledger.get("publication", "r", tenant="t")["payload"]["pointer_revision"] == 1
    assert any(
        event["event_type"] == "release.published" for event in ledger.history("r", tenant="t")
    )
    with pytest.raises(ConflictError):
        ledger.publish_release(
            tenant="t",
            corpus_id="default",
            release_id="r",
            expected_pointer_revision=0,
            expected_release_revision=published["revision"],
            actor="op",
        )
    assert ledger.get("active_release", "default", tenant="t")["revision"] == 1


def test_retry_last_attempt_terminates_and_keeps_attempt_history(ledger):
    ledger.enqueue("j", "t", "documents", {})
    row = ledger.claim("a", max_attempts=1)[0]
    ledger.retry("j", "a", row["fence"], delay=0)
    assert ledger.claim("b") == []
    assert ledger.claim_history("j", tenant="t")[0]["outcome"] == "exhausted"


def test_upgrade_reconciles_legacy_pending_exhausted_work(ledger):
    from sqlalchemy import update

    from knowledge_docs.runtime.ledger import outbox

    ledger.enqueue("legacy-pending", "t", "documents", {})
    with ledger.engine.begin() as conn:
        conn.execute(update(outbox).where(outbox.c.id == "legacy-pending").values(attempts=5))
    receipt = ledger.expire_claims(queue_kind="documents")
    assert receipt.exhausted == ["legacy-pending"]
    assert ledger.get("work_failure", "legacy-pending", tenant="t") is not None


def test_phase_receipt_and_checkpoint_handoff_are_immediate_and_fenced(ledger):
    first = ledger.acquire_claim(
        "release-build:r",
        tenant="t",
        kind="release.build",
        owner="phase-1",
        lease_seconds=60,
        max_attempts=3,
    )
    accepted = ledger.commit_claim(
        first,
        records=[
            {
                "kind": "release_phase",
                "id": "r:graph",
                "payload": {"state": "accepted"},
                "expected_revision": 0,
            }
        ],
        checkpoint={"phase": "graph", "next_phase": "index"},
        release_pending=True,
    )
    assert accepted[0]["revision"] == 1
    assert ledger.get("release_phase", "r:graph", tenant="t")["payload"] == {"state": "accepted"}
    assert ledger.get("work_checkpoint", first.id, tenant="t")["payload"] == {
        "phase": "graph",
        "next_phase": "index",
    }
    assert ledger.claim_history(first.id, tenant="t")[0]["outcome"] == "checkpointed"
    # The clock stays at 100: the successor must not wait for the old lease at 160.
    second = ledger.acquire_claim(
        first.id,
        tenant="t",
        kind="release.build",
        owner="phase-2",
        max_attempts=3,
    )
    assert second is not None and second.id == first.id and second.fence > first.fence
    with pytest.raises(ConflictError):
        ledger.commit_claim(
            first,
            records=[{"kind": "release_phase", "id": "r:late", "payload": {}}],
            checkpoint={"phase": "late"},
            release_pending=True,
        )
    assert ledger.get("release_phase", "r:late", tenant="t") is None
    assert ledger.get("work_checkpoint", first.id, tenant="t")["payload"]["phase"] == "graph"
    ledger.commit_claim(second, records=[], terminal_state="complete")
    assert [a["outcome"] for a in ledger.claim_history(first.id, tenant="t")] == [
        "checkpointed",
        "complete",
    ]


def test_failed_phase_receipt_cas_rolls_back_handoff_and_keeps_live_lease(ledger):
    claim = ledger.acquire_claim(
        "release-build:r",
        tenant="t",
        kind="release.build",
        owner="phase-1",
        lease_seconds=60,
        max_attempts=2,
    )
    ledger.put("release", "r", {"state": "building"}, tenant="t")
    with pytest.raises(ConflictError):
        ledger.commit_claim(
            claim,
            records=[
                {"kind": "release_phase", "id": "r:graph", "payload": {"accepted": True}},
                {
                    "kind": "release",
                    "id": "r",
                    "payload": {"state": "ready"},
                    "expected_revision": 0,
                },
            ],
            checkpoint={"phase": "graph"},
            release_pending=True,
        )
    assert ledger.get("release_phase", "r:graph", tenant="t") is None
    assert ledger.history("r:graph", tenant="t") == []
    assert ledger.get("work_checkpoint", claim.id, tenant="t") is None
    assert ledger.get("release", "r", tenant="t")["payload"] == {"state": "building"}
    assert ledger.renew_claim(claim, lease_seconds=1).lease_until == claim.lease_until
    assert (
        ledger.acquire_claim(
            claim.id,
            tenant="t",
            kind="release.build",
            owner="successor",
            max_attempts=2,
        )
        is None
    )
    assert ledger.claim_history(claim.id, tenant="t")[0]["outcome"] is None


def test_phase_handoffs_preserve_attempt_budget_and_exhaustion(ledger):
    for owner in ("phase-1", "phase-2"):
        claim = ledger.acquire_claim(
            "release-build:r",
            tenant="t",
            kind="release.build",
            owner=owner,
            max_attempts=2,
        )
        assert claim is not None
        ledger.commit_claim(
            claim,
            records=[{"kind": "release_phase", "id": owner, "payload": {}}],
            release_pending=True,
        )
    # The durable limit must win over a later worker's more permissive default.
    assert ledger.expire_claims(queue_kind="release.build", max_attempts=99).exhausted == [claim.id]
    assert (
        ledger.acquire_claim(
            claim.id,
            tenant="t",
            kind="release.build",
            owner="phase-3",
            max_attempts=99,
        )
        is None
    )
    attempts = ledger.claim_history(claim.id, tenant="t")
    assert len(attempts) == 2 and all(a["outcome"] == "checkpointed" for a in attempts)
    failure = ledger.get("work_failure", claim.id, tenant="t")["payload"]
    assert failure["attempts"] == 2 and failure["fence"] == claim.fence


def test_phase_handoff_rejects_expired_claim_without_new_receipt(ledger):
    claim = ledger.acquire_claim(
        "release-build:r",
        tenant="t",
        kind="release.build",
        owner="phase-1",
        lease_seconds=5,
    )
    ledger.clock = lambda: 105.0
    with pytest.raises(ConflictError):
        ledger.commit_claim(
            claim,
            records=[{"kind": "release_phase", "id": "r:graph", "payload": {}}],
            release_pending=True,
        )
    assert ledger.get("release_phase", "r:graph", tenant="t") is None


def test_phase_handoff_and_terminal_acceptance_are_mutually_exclusive(ledger):
    claim = ledger.acquire_claim("r", tenant="t", kind="release.build", owner="owner")
    with pytest.raises(ValueError, match="terminal and handed off"):
        ledger.commit_claim(
            claim,
            records=[{"kind": "release_phase", "id": "r:graph", "payload": {}}],
            release_pending=True,
            terminal_state="complete",
        )
    ledger.assert_claim(claim)
    assert ledger.get("release_phase", "r:graph", tenant="t") is None


@pytest.mark.parametrize("newcomers", [False, True])
def test_consecutive_single_claims_rotate_waiting_tenants_despite_replenishment(ledger, newcomers):
    for tenant in ("a", "b", "c"):
        ledger.enqueue(f"{tenant}:initial", tenant, "fair", {})
    granted = []
    for turn in range(3):
        # Reconstruct the facade: admission history must survive worker restarts.
        worker = Ledger(
            ledger.engine.url.render_as_string(hide_password=False), clock=lambda: 100.0
        )
        try:
            row = worker.claim(f"worker-{turn}", kind="fair", limit=1)[0]
            granted.append(row["tenant"])
            worker.ack(row["id"], row["owner"], row["fence"])
        finally:
            worker.engine.dispose()
        ledger.enqueue(f"a:replenished:{turn}", "a", "fair", {})
        if newcomers:
            # Fresh IDs sort ahead of old tenants, but may not jump the queue.
            ledger.enqueue(f"new:{turn}", f"!new-{turn}", "fair", {})
    assert granted == ["a", "b", "c"]


def test_rotation_covers_more_waiting_tenants_than_batch_limit(ledger):
    for tenant in ("a", "b", "c", "d", "e"):
        for number in range(3):
            ledger.enqueue(f"{tenant}:{number}", tenant, "fair", {})
    first = ledger.claim("worker-1", kind="fair", limit=2)
    for row in first:
        ledger.ack(row["id"], row["owner"], row["fence"])
    second = ledger.claim("worker-2", kind="fair", limit=2)
    assert [r["tenant"] for r in first + second] == ["a", "b", "c", "d"]
    third = ledger.claim("worker-3", kind="fair", limit=1)
    assert third[0]["tenant"] == "e"


def test_version_two_upgrade_adds_admissions_without_changing_claim_or_records(tmp_path):
    from sqlalchemy import delete, insert, inspect, select

    from knowledge_docs.runtime.ledger import queue_admissions
    from knowledge_docs.runtime.migrations import CURRENT_SCHEMA_VERSION, schema_versions

    url = postgres_test_url(f"{tmp_path}/v2.db")
    old = Ledger(url, clock=lambda: 100.0)
    old.enqueue("active", "t", "documents", {})
    claim = old.claim("owner", lease_seconds=60)[0]
    old.enqueue("pending", "t", "documents", {})
    accepted = old.put("document", "d", {"accepted": True}, tenant="t")
    history = old.claim_history("active", tenant="t")
    # Recreate the v2 schema boundary, including its existing version marker.
    queue_admissions.drop(old.engine)
    with old.engine.begin() as conn:
        conn.execute(delete(schema_versions))
        conn.execute(insert(schema_versions).values(version=2, applied_at="v2-original-marker"))
    old.engine.dispose()
    upgraded = Ledger(url, clock=lambda: 100.0)
    try:
        assert "queue_admissions" in inspect(upgraded.engine).get_table_names()
        upgraded.assert_claim(claim)
        assert upgraded.get("document", "d", tenant="t") == accepted
        assert upgraded.claim_history("active", tenant="t") == history
        assert upgraded.claim("successor", kind="documents", limit=1)[0]["id"] == "pending"
        with upgraded.engine.connect() as conn:
            versions = conn.execute(
                select(schema_versions).order_by(schema_versions.c.version)
            ).all()
        assert [row.version for row in versions] == [2, CURRENT_SCHEMA_VERSION]
        assert versions[0].applied_at == "v2-original-marker"
    finally:
        upgraded.engine.dispose()


@pytest.mark.parametrize("kind", ["document.stage.prepare", "document.stage.integrate"])
def test_document_stage_exhaustion_fails_parent_job_and_preserves_stage_identity(ledger, kind):
    ledger.put("job", "job", {"state": "running", "document_id": "d"}, tenant="t")
    ledger.put("job", "job", {"state": "queued"}, tenant="other-tenant")
    ledger.put("job", "hashed-stage-id", {"state": "queued"}, tenant="t")
    claim = ledger.acquire_claim(
        "hashed-stage-id",
        tenant="t",
        kind=kind,
        owner="worker",
        payload={"operation_id": "job", "stage": kind.rsplit(".", 1)[1]},
        lease_seconds=5,
        max_attempts=1,
    )
    ledger.clock = lambda: 106.0
    assert ledger.expire_claims(queue_kind=kind).exhausted == [claim.id]
    parent = ledger.get("job", "job", tenant="t")["payload"]
    assert parent["state"] == "failed" and parent["document_id"] == "d"
    assert "exhausted" in parent["error"].lower()
    assert ledger.get("job", "job", tenant="other-tenant")["payload"]["state"] == "queued"
    assert ledger.get("job", claim.id, tenant="t")["payload"]["state"] == "queued"
    failure = ledger.get("work_failure", claim.id, tenant="t")["payload"]
    assert failure["kind"] == kind and failure["attempts"] == 1 and failure["fence"] == claim.fence
    assert ledger.get("work_failure", "job", tenant="t") is None
    assert ledger.claim_history(claim.id, tenant="t")[0]["outcome"] == "exhausted"


def test_non_document_claim_cannot_redirect_exhaustion_with_operation_id(ledger):
    ledger.put("job", "job", {"state": "running"}, tenant="t")
    claim = ledger.acquire_claim(
        "release-build:r",
        tenant="t",
        kind="release.build",
        owner="worker",
        payload={"operation_id": "job", "release_id": "r"},
        lease_seconds=5,
        max_attempts=1,
    )
    ledger.clock = lambda: 106.0
    assert ledger.expire_claims(queue_kind="release.build").exhausted == [claim.id]
    assert ledger.get("job", "job", tenant="t")["payload"]["state"] == "running"
    assert ledger.get("work_failure", claim.id, tenant="t")["payload"]["kind"] == "release.build"
