"""Fleet capacity and capture rollback on the isolated reference PostgreSQL."""

import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from postgres_test_support import postgres_test_url
from sqlalchemy import delete, select

from knowledge_docs.errors import ConflictError
from knowledge_docs.runtime.ledger import Ledger, acls, events, outbox, provider_permits, records
from knowledge_docs.runtime.scheduling import ProviderLimits


@pytest.mark.integration
def test_postgres_provider_capacity_has_one_winner_and_capture_conflict_rolls_back():
    if not os.getenv("KDOCS_INTEGRATION"):
        pytest.skip("Requires isolated reference PostgreSQL")
    url = "postgresql+psycopg://kdocs:local-development-only@127.0.0.1:15432/knowledge_docs"
    current = [100.0]
    a = Ledger(url, clock=lambda: current[0])
    b = Ledger(url, clock=lambda: current[0])
    tenant = "permit-test-" + uuid.uuid4().hex
    pool = tenant
    limits = ProviderLimits(1, 1, 1)
    barrier = Barrier(2)

    def acquire(ledger, owner):
        barrier.wait(timeout=5)
        return ledger.acquire_provider_permit(
            pool, tenant=tenant, model="m", owner=owner, limits=limits, lease_seconds=5
        )

    try:
        with ThreadPoolExecutor(max_workers=2) as workers:
            futures = [workers.submit(acquire, a, "a"), workers.submit(acquire, b, "b")]
            values = [future.result(timeout=10) for future in futures]
        assert sum(value is not None for value in values) == 1
        first = next(value for value in values if value is not None)
        current[0] = 106.0
        second = b.acquire_provider_permit(
            pool, tenant=tenant, model="m", owner="new", limits=limits
        )
        assert second.fence > first.fence
        with pytest.raises(ConflictError):
            a.release_provider_permit(first)
        b.assert_provider_permit(second)

        a.enqueue(tenant, tenant, "other", {})
        with pytest.raises(ConflictError):
            b.capture_operation(
                tenant,
                {"state": "queued"},
                tenant=tenant,
                document_id=tenant,
                readers=["operator"],
                queue_kind="documents",
            )
        assert b.get("job", tenant, tenant=tenant) is None
        assert b.get("authorization", "epoch", tenant=tenant) is None
        with a.engine.connect() as conn:
            assert conn.execute(select(acls).where(acls.c.tenant == tenant)).first() is None
            assert conn.execute(select(events).where(events.c.tenant == tenant)).first() is None
    finally:
        with a.engine.begin() as conn:
            conn.execute(delete(provider_permits).where(provider_permits.c.pool == pool))
            conn.execute(delete(acls).where(acls.c.tenant == tenant))
            conn.execute(delete(outbox).where(outbox.c.tenant == tenant))
            conn.execute(delete(records).where(records.c.tenant == tenant))
            conn.execute(delete(events).where(events.c.tenant == tenant))
        a.engine.dispose()
        b.engine.dispose()


@pytest.mark.integration
def test_postgres_default_provider_leases_use_database_clock_despite_worker_clock_skew():
    if not os.getenv("KDOCS_INTEGRATION"):
        pytest.skip("Requires isolated reference PostgreSQL")
    url = "postgresql+psycopg://kdocs:local-development-only@127.0.0.1:15432/knowledge_docs"
    a, b = Ledger(url), Ledger(url)
    pool = "clock-test-" + uuid.uuid4().hex
    try:
        first = a.acquire_provider_permit(
            pool, tenant=pool, model="m", owner="a", limits=ProviderLimits(1, 1, 1)
        )
        # A worker's wall clock must not expire another worker's live request.
        b.clock = lambda: 99999999999.0
        assert (
            b.acquire_provider_permit(
                pool, tenant=pool, model="m", owner="b", limits=ProviderLimits(1, 1, 1)
            )
            is None
        )
        b.assert_provider_permit(first)
        a.release_provider_permit(first)
    finally:
        with a.engine.begin() as conn:
            conn.execute(delete(provider_permits).where(provider_permits.c.pool == pool))
        a.engine.dispose()
        b.engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_real_temporal_relay_reconciles_accepted_start_after_lost_response(tmp_path):
    if not os.getenv("KDOCS_TEMPORAL_INTEGRATION"):
        pytest.skip("Requires the official Temporal test server")
    from temporalio.testing import WorkflowEnvironment

    from knowledge_docs.runtime.scheduling import TemporalDispatchRelay, TemporalScheduler

    ledger = Ledger(postgres_test_url(f"{tmp_path}/dispatch.db"))
    scheduler = TemporalScheduler(queue_prefix="relay-" + uuid.uuid4().hex)
    payload = scheduler.dispatch_payload("j", "t", "a")
    ledger.enqueue("j", "t", scheduler.queue_kind, payload)
    async with await WorkflowEnvironment.start_local() as env:

        class LostStartResponse:
            def get_workflow_handle(self, workflow_id):
                return env.client.get_workflow_handle(workflow_id)

            async def start_workflow(self, *args, **kwargs):
                await env.client.start_workflow(*args, **kwargs)
                raise TimeoutError("Accepted start response lost")

        try:
            relay = TemporalDispatchRelay(ledger, LostStartResponse())
            assert await relay.run_once("relay-a") == 1
            assert await relay.run_once("relay-b") == 0
            receipt = ledger.get("workflow_dispatch", "j", tenant="t")["payload"]
            actual = await env.client.get_workflow_handle(payload["workflow_id"]).describe()
            assert receipt["run_id"] == actual.run_id
        finally:
            await env.client.get_workflow_handle(payload["workflow_id"]).terminate()
    ledger.engine.dispose()
