"""Isolated reference PostgreSQL ownership/acceptance gates."""

import pytest

from knowledge_docs.errors import ConflictError
from knowledge_docs.runtime.ledger import Ledger


@pytest.mark.integration
def test_postgres_concurrent_claimers_and_stale_acceptance():
    import os
    import uuid
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from sqlalchemy import delete

    from knowledge_docs.runtime.ledger import (
        claim_attempts,
        claim_limits,
        events,
        outbox,
        queue_admissions,
        records,
    )

    if not os.getenv("KDOCS_INTEGRATION"):
        pytest.skip("Requires reference PostgreSQL")
    url = "postgresql+psycopg://kdocs:local-development-only@127.0.0.1:15432/knowledge_docs"
    current = [100.0]
    a, b = Ledger(url, clock=lambda: current[0]), Ledger(url, clock=lambda: current[0])
    tenant = uuid.uuid4().hex
    kind = f"claim-test:{tenant}"
    ids = [f"{tenant}:a", f"{tenant}:b"]
    barrier = Barrier(2)

    def take(ledger, owner):
        barrier.wait(timeout=5)
        return ledger.claim(owner, kind=kind, limit=1, lease_seconds=900)[0]

    try:
        for id in ids:
            a.enqueue(id, tenant, kind, {})
        with ThreadPoolExecutor(max_workers=2) as pool:
            x, y = pool.submit(take, a, "a"), pool.submit(take, b, "b")
            first, second = x.result(timeout=10), y.result(timeout=10)
        assert {first["id"], second["id"]} == set(ids)
        current[0] = 999
        renewed = a.renew_claim(first, lease_seconds=900)
        current[0] = 1001
        replacement = b.acquire_claim(
            second["id"], tenant=tenant, kind=kind, owner="new", lease_seconds=900
        )
        assert replacement is not None and replacement.fence > second["fence"]
        with pytest.raises(ConflictError):
            a.commit_claim(
                second,
                records=[{"kind": "document", "id": ids[1], "payload": {"stale": True}}],
                checkpoint={"stale": True},
            )
        current[0] = 1800
        a.commit_claim(renewed, records=[], checkpoint={"done": True}, terminal_state="complete")
        b.commit_claim(replacement, records=[], terminal_state="complete")
        assert a.get("work_checkpoint", first["id"], tenant=tenant)["payload"] == {"done": True}
        assert a.claim_history(second["id"], tenant=tenant)[0]["outcome"] == "expired"
    finally:
        with a.engine.begin() as conn:
            conn.execute(delete(queue_admissions).where(queue_admissions.c.tenant == tenant))
            conn.execute(delete(claim_attempts).where(claim_attempts.c.tenant == tenant))
            conn.execute(delete(claim_limits).where(claim_limits.c.id.in_(ids)))
            conn.execute(delete(outbox).where(outbox.c.tenant == tenant))
            conn.execute(delete(records).where(records.c.tenant == tenant))
            conn.execute(delete(events).where(events.c.tenant == tenant))
        a.engine.dispose()
        b.engine.dispose()


@pytest.mark.integration
def test_postgres_publish_cas_has_one_atomic_winner():
    import os
    import uuid
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from sqlalchemy import delete

    from knowledge_docs.runtime.ledger import events, links, records

    if not os.getenv("KDOCS_INTEGRATION"):
        pytest.skip("Requires reference PostgreSQL")
    url = "postgresql+psycopg://kdocs:local-development-only@127.0.0.1:15432/knowledge_docs"
    a, b = Ledger(url), Ledger(url)
    tenant = uuid.uuid4().hex
    barrier = Barrier(2)

    def publish(ledger, id):
        barrier.wait(timeout=5)
        try:
            ledger.publish_release(
                tenant=tenant,
                corpus_id="default",
                release_id=id,
                expected_pointer_revision=0,
                expected_release_revision=1,
                actor="operator",
            )
            return id
        except ConflictError:
            return None

    try:
        for id in ["a", "b"]:
            a.put(
                "release",
                id,
                {"corpus_id": "default", "state": "ready", "validation": {"conforms": True}},
                tenant=tenant,
            )
        with ThreadPoolExecutor(max_workers=2) as pool:
            x, y = pool.submit(publish, a, "a"), pool.submit(publish, b, "b")
            results = [x.result(timeout=10), y.result(timeout=10)]
        assert results.count(None) == 1
        winner = next(result for result in results if result)
        pointer = a.get("active_release", "default", tenant=tenant)
        assert pointer["revision"] == 1 and pointer["payload"]["release_id"] == winner
        assert a.get("publication", winner, tenant=tenant) is not None
        loser = "b" if winner == "a" else "a"
        assert a.get("publication", loser, tenant=tenant) is None
        assert a.get("release", loser, tenant=tenant)["payload"]["state"] == "ready"
    finally:
        with a.engine.begin() as conn:
            conn.execute(delete(links).where(links.c.tenant == tenant))
            conn.execute(delete(events).where(events.c.tenant == tenant))
            conn.execute(delete(records).where(records.c.tenant == tenant))
        a.engine.dispose()
        b.engine.dispose()


@pytest.fixture
def postgres_phase_handoff():
    import os
    import uuid

    from sqlalchemy import delete

    from knowledge_docs.runtime.ledger import (
        claim_attempts,
        claim_limits,
        events,
        outbox,
        queue_admissions,
        records,
    )

    if not os.getenv("KDOCS_INTEGRATION"):
        pytest.skip("Requires reference PostgreSQL")
    url = "postgresql+psycopg://kdocs:local-development-only@127.0.0.1:15432/knowledge_docs"
    current = [100.0]
    writer, observer = Ledger(url, clock=lambda: current[0]), Ledger(url, clock=lambda: current[0])
    tenant = uuid.uuid4().hex
    claim_id = f"release-build:{tenant}"
    kind = f"release.build:{tenant}"
    try:
        yield writer, observer, tenant, claim_id, kind
    finally:
        with writer.engine.begin() as conn:
            conn.execute(delete(queue_admissions).where(queue_admissions.c.tenant == tenant))
            conn.execute(delete(claim_attempts).where(claim_attempts.c.tenant == tenant))
            conn.execute(delete(claim_limits).where(claim_limits.c.id == claim_id))
            conn.execute(delete(outbox).where(outbox.c.tenant == tenant))
            conn.execute(delete(records).where(records.c.tenant == tenant))
            conn.execute(delete(events).where(events.c.tenant == tenant))
        writer.engine.dispose()
        observer.engine.dispose()


@pytest.mark.integration
def test_postgres_phase_handoff_is_visible_and_has_one_immediate_successor(postgres_phase_handoff):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    writer, observer, tenant, claim_id, kind = postgres_phase_handoff
    first = writer.acquire_claim(
        claim_id,
        tenant=tenant,
        kind=kind,
        owner="graph",
        lease_seconds=60,
        max_attempts=3,
    )
    writer.commit_claim(
        first,
        records=[
            {
                "kind": "release_phase",
                "id": "graph",
                "payload": {"accepted": True},
                "expected_revision": 0,
            }
        ],
        checkpoint={"phase": "graph", "next_phase": "index"},
        release_pending=True,
    )
    # A separate connection observes accepted progress before trying to resume.
    assert observer.get("release_phase", "graph", tenant=tenant)["payload"] == {"accepted": True}
    assert (
        observer.get("work_checkpoint", claim_id, tenant=tenant)["payload"]["next_phase"] == "index"
    )
    barrier = Barrier(2)

    def take(ledger, owner):
        barrier.wait(timeout=5)
        return ledger.acquire_claim(
            claim_id,
            tenant=tenant,
            kind=kind,
            owner=owner,
            max_attempts=3,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.submit(take, writer, "index-a"), pool.submit(take, observer, "index-b")
        successors = [a.result(timeout=10), b.result(timeout=10)]
    assert successors.count(None) == 1
    successor = next(claim for claim in successors if claim is not None)
    assert successor.id == first.id and successor.fence == first.fence + 1
    assert writer.clock() < first.lease_until
    with pytest.raises(ConflictError):
        writer.commit_claim(
            first,
            records=[{"kind": "release_phase", "id": "late", "payload": {}}],
            checkpoint={"phase": "late"},
            release_pending=True,
        )
    assert observer.get("release_phase", "late", tenant=tenant) is None
    assert observer.get("work_checkpoint", claim_id, tenant=tenant)["payload"]["phase"] == "graph"
    observer.commit_claim(successor, records=[], terminal_state="complete")
    assert [a["outcome"] for a in observer.claim_history(claim_id, tenant=tenant)] == [
        "checkpointed",
        "complete",
    ]


@pytest.mark.integration
def test_postgres_failed_phase_cas_preserves_receipt_absence_and_original_lease(
    postgres_phase_handoff,
):
    writer, observer, tenant, claim_id, kind = postgres_phase_handoff
    claim = writer.acquire_claim(
        claim_id,
        tenant=tenant,
        kind=kind,
        owner="graph",
        lease_seconds=60,
        max_attempts=2,
    )
    writer.put("release", "r", {"state": "building"}, tenant=tenant)
    with pytest.raises(ConflictError):
        writer.commit_claim(
            claim,
            records=[
                {"kind": "release_phase", "id": "graph", "payload": {"accepted": True}},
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
    assert observer.get("release_phase", "graph", tenant=tenant) is None
    assert observer.history("graph", tenant=tenant) == []
    assert observer.get("work_checkpoint", claim_id, tenant=tenant) is None
    assert observer.get("release", "r", tenant=tenant)["payload"] == {"state": "building"}
    assert observer.renew_claim(claim, lease_seconds=1).lease_until == claim.lease_until
    assert (
        observer.acquire_claim(
            claim_id,
            tenant=tenant,
            kind=kind,
            owner="successor",
            max_attempts=2,
        )
        is None
    )
    attempts = observer.claim_history(claim_id, tenant=tenant)
    assert len(attempts) == 1 and attempts[0]["outcome"] is None


@pytest.mark.integration
def test_postgres_phase_handoff_keeps_the_configured_attempt_budget(postgres_phase_handoff):
    writer, observer, tenant, claim_id, kind = postgres_phase_handoff
    for owner in ("graph", "index"):
        claim = writer.acquire_claim(
            claim_id,
            tenant=tenant,
            kind=kind,
            owner=owner,
            max_attempts=2,
        )
        assert claim is not None
        writer.commit_claim(
            claim,
            records=[{"kind": "release_phase", "id": owner, "payload": {}}],
            release_pending=True,
        )
    assert observer.expire_claims(queue_kind=kind, max_attempts=99).exhausted == [claim_id]
    assert (
        observer.acquire_claim(
            claim_id,
            tenant=tenant,
            kind=kind,
            owner="validation",
            max_attempts=99,
        )
        is None
    )
    assert [a["outcome"] for a in observer.claim_history(claim_id, tenant=tenant)] == [
        "checkpointed",
        "checkpointed",
    ]
    failure = observer.get("work_failure", claim_id, tenant=tenant)["payload"]
    assert failure["attempts"] == 2 and failure["fence"] == claim.fence


@pytest.mark.integration
def test_postgres_parallel_single_claims_rotate_tenants_across_replenished_batches():
    import os
    import uuid
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from sqlalchemy import delete

    from knowledge_docs.runtime.ledger import (
        claim_attempts,
        claim_limits,
        outbox,
        queue_admissions,
    )

    if not os.getenv("KDOCS_INTEGRATION"):
        pytest.skip("Requires reference PostgreSQL")
    url = "postgresql+psycopg://kdocs:local-development-only@127.0.0.1:15432/knowledge_docs"
    a, b = Ledger(url, clock=lambda: 100.0), Ledger(url, clock=lambda: 100.0)
    run = uuid.uuid4().hex
    kind = f"fair:{run}"
    tenants = [f"{run}:{suffix}" for suffix in ("a", "b", "c", "d", "e")]
    ids = []

    def enqueue(id, tenant):
        ids.append(id)
        a.enqueue(id, tenant, kind, {})

    try:
        for tenant in tenants:
            for number in range(3):
                enqueue(f"{tenant}:{number}", tenant)
        batches = []
        for turn in range(3):
            barrier = Barrier(2)

            def take(ledger, owner, barrier=barrier):
                barrier.wait(timeout=5)
                return ledger.claim(owner, kind=kind, limit=1)[0]

            with ThreadPoolExecutor(max_workers=2) as pool:
                x, y = pool.submit(take, a, f"a:{turn}"), pool.submit(take, b, f"b:{turn}")
                batch = [x.result(timeout=15), y.result(timeout=15)]
            batches.append(batch)
            for row in batch:
                a.ack(row["id"], row["owner"], row["fence"])
            enqueue(f"{run}:replenished:{turn}", tenants[0])
        assert {r["tenant"] for r in batches[0]} == set(tenants[:2])
        assert {r["tenant"] for r in batches[1]} == set(tenants[2:4])
        assert tenants[4] in {r["tenant"] for r in batches[2]}
        assert len({r["id"] for batch in batches for r in batch}) == 6
    finally:
        with a.engine.begin() as conn:
            conn.execute(delete(queue_admissions).where(queue_admissions.c.queue == kind))
            conn.execute(delete(claim_attempts).where(claim_attempts.c.id.in_(ids)))
            conn.execute(delete(claim_limits).where(claim_limits.c.id.in_(ids)))
            conn.execute(delete(outbox).where(outbox.c.kind == kind))
        a.engine.dispose()
        b.engine.dispose()


@pytest.mark.integration
def test_postgres_exhausted_stage_marks_parent_job_with_original_stage_failure(
    postgres_phase_handoff,
):
    writer, observer, tenant, claim_id, _ = postgres_phase_handoff
    kind = f"document.stage.prepare:{tenant}"
    writer.put("job", "parent-job", {"state": "running", "document_id": "d"}, tenant=tenant)
    claim = writer.acquire_claim(
        claim_id,
        tenant=tenant,
        kind=kind,
        owner="worker",
        payload={"operation_id": "parent-job", "stage": "prepare"},
        lease_seconds=5,
        max_attempts=1,
    )
    # Both facades share the fixture clock closure; force exact lease expiry on
    # the observer without asking for any takeover or artifact/model operation.
    observer.clock = lambda: 105.0
    assert observer.expire_claims(queue_kind=kind).exhausted == [claim_id]
    assert writer.get("job", "parent-job", tenant=tenant)["payload"]["state"] == "failed"
    assert writer.get("work_failure", claim_id, tenant=tenant)["payload"]["fence"] == claim.fence
    assert writer.get("work_failure", "parent-job", tenant=tenant) is None
    assert writer.claim_history(claim_id, tenant=tenant)[0]["outcome"] == "exhausted"
