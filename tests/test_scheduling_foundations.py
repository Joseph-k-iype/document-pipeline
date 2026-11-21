"""Atomic capture and fleet admission through real operational transactions."""

import pytest
from postgres_test_support import install_outbox_failure, postgres_test_url
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from knowledge_docs.errors import ConflictError
from knowledge_docs.runtime.ledger import Ledger, acls, events, outbox, records


def capture(ledger, **options):
    return ledger.capture_operation(
        "j",
        {"state": "queued", "document_id": "d"},
        tenant="t",
        document_id="d",
        readers=["a"],
        queue_kind="documents",
        **options,
    )


def test_capture_commits_job_acl_dispatch_and_audit_together(tmp_path):
    ledger = Ledger(postgres_test_url(f"{tmp_path}/capture.db"))
    result = capture(ledger)
    assert result["revision"] == 1
    assert ledger.get("job", "j", tenant="t")["payload"]["state"] == "queued"
    with ledger.engine.connect() as conn:
        acl = conn.execute(select(acls)).mappings().one()
        dispatch = conn.execute(select(outbox)).mappings().one()
    assert acl["readers"] == ["a"] and acl["epoch"] == 1
    assert ledger.get("authorization", "epoch", tenant="t")["revision"] == 1
    assert dispatch["payload"] == {"job_id": "j"} and dispatch["state"] == "pending"
    # Replay does not replace ACLs, increment epochs, or create another job/dispatch.
    capture(ledger)
    assert ledger.get("job", "j", tenant="t")["revision"] == 1
    assert ledger.get("authorization", "epoch", tenant="t")["revision"] == 1


def test_capture_outbox_failure_rolls_back_job_acl_epoch_and_audit(tmp_path):
    ledger = Ledger(postgres_test_url(f"{tmp_path}/capture.db"))
    install_outbox_failure(ledger.engine)
    with pytest.raises(IntegrityError):
        capture(ledger)
    with ledger.engine.connect() as conn:
        for table in (records, acls, events, outbox):
            assert conn.execute(select(func.count()).select_from(table)).scalar_one() == 0


def test_capture_conflicting_dispatch_leaves_existing_acl_untouched(tmp_path):
    ledger = Ledger(postgres_test_url(f"{tmp_path}/capture.db"))
    ledger.enqueue("j", "other", "documents", {})
    with pytest.raises(ConflictError):
        capture(ledger)
    assert ledger.get("job", "j", tenant="t") is None
    with ledger.engine.connect() as conn:
        assert conn.execute(select(acls)).first() is None


def test_provider_permits_enforce_global_tenant_and_model_caps_across_ledgers(tmp_path):
    from knowledge_docs.runtime.scheduling import ProviderLimits

    url = postgres_test_url(f"{tmp_path}/admission.db")
    a, b = Ledger(url, clock=lambda: 100.0), Ledger(url, clock=lambda: 100.0)
    limits = ProviderLimits(global_limit=3, tenant_limit=1, model_limit=2)
    first = a.acquire_provider_permit("p", tenant="t", model="m", owner="a", limits=limits)
    assert first is not None
    assert b.acquire_provider_permit("p", tenant="t", model="x", owner="b", limits=limits) is None
    second = b.acquire_provider_permit("p", tenant="u", model="m", owner="b", limits=limits)
    assert second is not None
    assert a.acquire_provider_permit("p", tenant="v", model="m", owner="a", limits=limits) is None
    third = a.acquire_provider_permit("p", tenant="v", model="x", owner="a", limits=limits)
    assert third is not None
    assert b.acquire_provider_permit("p", tenant="w", model="y", owner="b", limits=limits) is None
    a.release_provider_permit(first)
    assert b.acquire_provider_permit("p", tenant="w", model="y", owner="b", limits=limits)


def test_expired_provider_permit_is_fenced_and_cannot_release_successor(tmp_path):
    from knowledge_docs.runtime.scheduling import ProviderLimits

    current = [100.0]
    ledger = Ledger(postgres_test_url(f"{tmp_path}/admission.db"), clock=lambda: current[0])
    limits = ProviderLimits(1, 1, 1)
    first = ledger.acquire_provider_permit(
        "p", tenant="t", model="m", owner="a", limits=limits, lease_seconds=5, max_duration=10
    )
    current[0] = 106
    second = ledger.acquire_provider_permit(
        "p", tenant="t", model="m", owner="b", limits=limits, lease_seconds=5, max_duration=10
    )
    assert second.fence > first.fence
    for operation in (ledger.assert_provider_permit, ledger.release_provider_permit):
        with pytest.raises(ConflictError):
            operation(first)
    ledger.assert_provider_permit(second)
    current[0] = 110
    renewed = ledger.renew_provider_permit(second, lease_seconds=20)
    assert renewed.lease_until == 116
    current[0] = 117
    with pytest.raises(ConflictError):
        ledger.renew_provider_permit(renewed, lease_seconds=5)
    assert ledger.cleanup_provider_permits(limit=1) == 1
    assert ledger.cleanup_provider_permits(limit=1) == 0


def test_scheduler_selection_builds_reference_only_dispatch_with_stable_identity():
    from knowledge_docs.runtime.scheduling import LocalScheduler, TemporalScheduler

    local = LocalScheduler(queue_kind="documents.native")
    temporal = TemporalScheduler(queue_prefix="q")
    assert local.dispatch_payload("j", "t", "a") == {"job_id": "j"}
    first = temporal.dispatch_payload("j", "t", "a")
    assert first == temporal.dispatch_payload("j", "t", "a")
    assert first["workflow_id"] != temporal.dispatch_payload("j", "other", "a")["workflow_id"]
    assert (
        first["workflow_id"]
        != temporal.dispatch_payload("j", "t", "a", workflow_kind="release")["workflow_id"]
    )
    assert set(first) == {"workflow_id", "workflow_kind", "queue_prefix", "operation"}
    assert first["operation"] == {"tenant_id": "t", "operation_id": "j", "actor_id": "a"}
    assert temporal.queue_kind == "workflow.dispatch"


class WorkflowService:
    """Remote boundary double: a timed-out start may have been accepted."""

    def __init__(self, *, timeout_start=False, unavailable=False):
        self.executions = {}
        self.timeout_start = timeout_start
        self.unavailable = unavailable
        self.starts = []

    def get_workflow_handle(self, workflow_id):
        from types import SimpleNamespace

        from temporalio.service import RPCError, RPCStatusCode

        service = self

        class Handle:
            async def describe(self, **options):
                if service.unavailable:
                    raise RPCError("unavailable", RPCStatusCode.UNAVAILABLE, b"")
                if workflow_id not in service.executions:
                    raise RPCError("not found", RPCStatusCode.NOT_FOUND, b"")
                return SimpleNamespace(
                    id=workflow_id, run_id="run-1", workflow_type="DocumentWorkflow"
                )

        return Handle()

    async def start_workflow(self, workflow, request, **options):
        from temporalio.common import WorkflowIDReusePolicy

        assert options["id_reuse_policy"] == WorkflowIDReusePolicy.REJECT_DUPLICATE
        assert options["id"] not in self.executions
        self.starts.append(options)
        self.executions[options["id"]] = request
        if self.timeout_start:
            raise TimeoutError("response lost after server acceptance")


@pytest.mark.asyncio
async def test_temporal_relay_reconciles_lost_start_response_without_second_execution(tmp_path):
    from knowledge_docs.runtime.scheduling import TemporalDispatchRelay, TemporalScheduler

    scheduler = TemporalScheduler(queue_prefix="q")
    ledger = Ledger(postgres_test_url(f"{tmp_path}/relay.db"))
    payload = scheduler.dispatch_payload("j", "t", "a")
    ledger.capture_operation(
        "j",
        {"state": "queued", "document_id": "d"},
        tenant="t",
        document_id="d",
        readers=["a"],
        queue_kind=scheduler.queue_kind,
        dispatch_payload=payload,
    )
    service = WorkflowService(timeout_start=True)
    relay = TemporalDispatchRelay(ledger, service)
    assert await relay.run_once("relay-a") == 1
    assert await relay.run_once("relay-b") == 0
    assert len(service.executions) == len(service.starts) == 1
    with ledger.engine.connect() as conn:
        assert conn.execute(select(outbox.c.state)).scalar_one() == "complete"
    assert ledger.get("workflow_dispatch", "j", tenant="t")["payload"]["run_id"] == "run-1"


@pytest.mark.asyncio
async def test_temporal_relay_does_not_start_when_describe_is_unavailable(tmp_path):
    from knowledge_docs.runtime.scheduling import TemporalDispatchRelay, TemporalScheduler

    ledger = Ledger(postgres_test_url(f"{tmp_path}/relay.db"))
    scheduler = TemporalScheduler()
    ledger.enqueue("j", "t", scheduler.queue_kind, scheduler.dispatch_payload("j", "t", "a"))
    service = WorkflowService(unavailable=True)
    assert await TemporalDispatchRelay(ledger, service).run_once("relay-a") == 0
    assert service.executions == {}
    with ledger.engine.connect() as conn:
        assert conn.execute(select(outbox.c.state)).scalar_one() == "pending"


@pytest.mark.asyncio
async def test_provider_admission_releases_on_cancellation_and_fails_closed_on_storage_loss(
    tmp_path,
):
    import asyncio

    from knowledge_docs.runtime.scheduling import DistributedProviderAdmission

    ledger = Ledger(postgres_test_url(f"{tmp_path}/permits.db"))
    admission = DistributedProviderAdmission(
        ledger, global_limit=1, tenant_limit=1, model_limit=1, lease_seconds=1, wait_seconds=0.05
    )
    started = asyncio.Event()

    async def occupy():
        async with admission.permit(tenant_id="t", model="m") as permit:
            permit.check()
            started.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(occupy())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    async with admission.permit(tenant_id="t", model="m") as permit:
        permit.check()
    ledger.engine.dispose()
    with ledger.engine.begin() as conn:
        conn.execute(text("DROP TABLE provider_permits"))
    with pytest.raises(Exception, match="provider_permits"):
        async with admission.permit(tenant_id="t", model="m"):
            pytest.fail("Unavailable fleet admission reached provider")


@pytest.mark.asyncio
async def test_temporal_relay_recovers_unknown_start_on_later_delivery(tmp_path):
    from knowledge_docs.runtime.scheduling import TemporalDispatchRelay, TemporalScheduler

    ledger = Ledger(postgres_test_url(f"{tmp_path}/relay.db"))
    scheduler = TemporalScheduler()
    ledger.enqueue("j", "t", scheduler.queue_kind, scheduler.dispatch_payload("j", "t", "a"))

    class LostResponse(WorkflowService):
        async def start_workflow(self, workflow, request, **options):
            self.unavailable = True
            await super().start_workflow(workflow, request, **options)

    service = LostResponse(timeout_start=True)
    relay = TemporalDispatchRelay(ledger, service, retry_delay=0)
    assert await relay.run_once("first-relay") == 0
    assert len(service.executions) == 1
    service.unavailable = False
    assert await relay.run_once("replacement-relay") == 1
    assert len(service.starts) == 1
    assert ledger.get("workflow_dispatch", "j", tenant="t")["payload"]["run_id"] == "run-1"


def test_claim_acceptance_and_followup_dispatch_roll_back_together(tmp_path):
    ledger = Ledger(postgres_test_url(f"{tmp_path}/handoff.db"))
    claim = ledger.acquire_claim("submit", tenant="t", kind="submission", owner="worker")
    install_outbox_failure(ledger.engine)
    with pytest.raises(IntegrityError):
        ledger.commit_claim(
            claim,
            records=[dict(kind="job", id="new", payload={})],
            terminal_state="complete",
            dispatches=[dict(id="new", kind="documents", payload={"job_id": "new"})],
        )
    assert ledger.get("job", "new", tenant="t") is None
    ledger.assert_claim(claim)


def test_exhausted_release_workflow_dispatch_marks_only_its_operation_failed(tmp_path):
    from knowledge_docs.runtime.scheduling import TemporalScheduler

    current = [100.0]
    ledger = Ledger(postgres_test_url(f"{tmp_path}/dispatch.db"), clock=lambda: current[0])
    ledger.put("release_operation", "op", {"state": "queued", "release_id": "manifest"}, tenant="t")
    ledger.put("release", "manifest", {"state": "building"}, tenant="t")
    scheduler = TemporalScheduler()
    ledger.enqueue(
        "op",
        "t",
        scheduler.queue_kind,
        scheduler.dispatch_payload("op", "t", "a", workflow_kind="release"),
    )
    ledger.claim("lost-relay", kind=scheduler.queue_kind, lease_seconds=1, max_attempts=1)
    current[0] = 102
    ledger.expire_claims(queue_kind=scheduler.queue_kind)
    operation = ledger.get("release_operation", "op", tenant="t")["payload"]
    assert operation["state"] == "failed" and operation["error"]["code"] == "attempts_exhausted"
    assert ledger.get("release", "manifest", tenant="t")["payload"]["state"] == "building"
