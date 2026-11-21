"""Explicit dispatch selection and fleet-wide provider capacity leases."""

from dataclasses import dataclass

from monitoring_audit import inject_carrier


@dataclass(frozen=True)
class ProviderLimits:
    global_limit: int
    tenant_limit: int
    model_limit: int

    def __post_init__(self):
        if any(
            isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 10000
            for value in (self.global_limit, self.tenant_limit, self.model_limit)
        ):
            raise ValueError("Provider concurrency limits must be finite positive integers")


@dataclass(frozen=True)
class ProviderPermit:
    pool: str
    slot: int
    tenant_id: str
    model: str
    owner: str
    fence: int
    lease_until: float
    max_until: float


@dataclass(frozen=True)
class LocalScheduler:
    queue_kind: str = "document.process"

    def dispatch_payload(self, operation_id, tenant_id, actor_id, *, workflow_kind="document"):
        return {"job_id": operation_id}


@dataclass(frozen=True)
class TemporalScheduler:
    queue_prefix: str = "kdocs"
    queue_kind: str = "workflow.dispatch"

    def dispatch_payload(self, operation_id, tenant_id, actor_id, *, workflow_kind="document"):
        from ..identity import digest

        if workflow_kind not in ("document", "release"):
            raise ValueError("Unsupported workflow kind")
        workflow_id = "kdocs-" + workflow_kind + "-" + digest([tenant_id, operation_id])
        return {
            "workflow_id": workflow_id,
            "workflow_kind": workflow_kind,
            "queue_prefix": self.queue_prefix,
            "operation": {
                "tenant_id": tenant_id,
                "operation_id": operation_id,
                "actor_id": actor_id,
            },
        }


class TemporalDispatchRelay:
    """Relay committed dispatch intents; uncertainty is resolved by stable ID.

    Describe must positively report absence before a start is attempted. A lost
    start response is reconciled immediately and on every later delivery. Closed
    executions count as delivered; REJECT_DUPLICATE forbids creating a new run.
    """

    def __init__(self, ledger, client, *, queue_prefix="kdocs", retry_delay=1):
        self.ledger, self.client = ledger, client
        self.queue_prefix, self.retry_delay = queue_prefix, retry_delay

    async def _describe(self, workflow_id):
        from datetime import timedelta

        from temporalio.service import RPCError, RPCStatusCode

        try:
            return await self.client.get_workflow_handle(workflow_id).describe(
                rpc_timeout=timedelta(seconds=10)
            )
        except RPCError as exc:
            if exc.status == RPCStatusCode.NOT_FOUND:
                return None
            raise

    async def run_once(self, owner, *, limit=10):
        import asyncio
        from datetime import timedelta

        from temporalio.common import WorkflowIDReusePolicy

        from .temporal import DocumentWorkflow, ReleaseWorkflow

        claims = await asyncio.to_thread(
            self.ledger.claim,
            owner,
            kind="workflow.dispatch",
            limit=limit,
            lease_seconds=60,
            max_attempts=100,
        )
        delivered = 0
        for claim in claims:
            try:
                payload = claim["payload"]
                operation = payload["operation"]
                kind = payload["workflow_kind"]
                prefix = payload["queue_prefix"]
                expected = TemporalScheduler(prefix).dispatch_payload(
                    claim["id"],
                    claim["tenant"],
                    operation["actor_id"],
                    workflow_kind=kind,
                )
                if payload != expected:
                    raise ValueError("Workflow dispatch envelope does not match its capture")
                description = await self._describe(payload["workflow_id"])
                if description is None:
                    try:
                        dispatched_operation = dict(operation)
                        carrier = inject_carrier()
                        if carrier:
                            dispatched_operation["_telemetry_trace"] = carrier
                        await self.client.start_workflow(
                            DocumentWorkflow.run if kind == "document" else ReleaseWorkflow.run,
                            {"queue_prefix": prefix, "operation": dispatched_operation},
                            id=payload["workflow_id"],
                            task_queue=prefix,
                            id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                            rpc_timeout=timedelta(seconds=10),
                        )
                    except Exception:
                        # Start can succeed remotely before a timeout/disconnect.
                        # Never generate a replacement ID, even after failure.
                        description = await self._describe(payload["workflow_id"])
                        if description is None:
                            raise
                    else:
                        description = await self._describe(payload["workflow_id"])
                if description is None:
                    raise RuntimeError("Workflow start is not yet observable")
                expected_type = "DocumentWorkflow" if kind == "document" else "ReleaseWorkflow"
                if description.workflow_type != expected_type:
                    raise ValueError("Workflow ID belongs to an unexpected workflow type")
                await asyncio.to_thread(
                    self.ledger.commit_claim,
                    claim,
                    records=[
                        {
                            "kind": "workflow_dispatch",
                            "id": claim["id"],
                            "payload": {
                                "workflow_id": payload["workflow_id"],
                                "workflow_kind": kind,
                                "run_id": description.run_id,
                            },
                        }
                    ],
                    terminal_state="complete",
                )
                delivered += 1
            except Exception:
                from ..errors import ConflictError

                try:
                    await asyncio.to_thread(
                        self.ledger.retry,
                        claim["id"],
                        claim["owner"],
                        claim["fence"],
                        delay=self.retry_delay,
                    )
                except ConflictError:
                    # Another relay owns reconciliation after our lease expires.
                    pass
        return delivered


class ProviderLease:
    """Live handle checked at each external attempt and before accepting output."""

    def __init__(self, ledger, permit):
        self.ledger, self.permit = ledger, permit
        self.error = None

    def check(self):
        from ..errors import ConflictError

        if self.error is not None:
            raise ConflictError("Provider admission renewal failed") from self.error
        self.ledger.assert_provider_permit(self.permit)


class DistributedProviderAdmission:
    def __init__(
        self,
        ledger,
        *,
        global_limit,
        tenant_limit,
        model_limit,
        pool="openrouter",
        lease_seconds=120,
        wait_seconds=30,
        max_duration=3600,
    ):
        if (
            not 0 < lease_seconds <= 3600
            or not 0 <= wait_seconds <= 300
            or not 0 < max_duration <= 86400
        ):
            raise ValueError("Provider admission requires finite lease and wait bounds")
        self.ledger, self.pool = ledger, pool
        self.limits = ProviderLimits(global_limit, tenant_limit, model_limit)
        self.lease_seconds, self.wait_seconds = lease_seconds, wait_seconds
        self.max_duration = max_duration

    def permit(self, *, tenant_id, model):
        from contextlib import asynccontextmanager

        return asynccontextmanager(self._permit)(tenant_id=tenant_id, model=model)

    async def _permit(self, *, tenant_id, model):
        import asyncio
        import time
        import uuid

        from ..errors import ConflictError, ProviderCapacityUnavailableError

        deadline = time.monotonic() + self.wait_seconds
        owner = uuid.uuid4().hex
        while True:
            # Storage errors propagate. Local capacity must never bypass this gate.
            permit = await asyncio.to_thread(
                self.ledger.acquire_provider_permit,
                self.pool,
                tenant=tenant_id,
                model=model,
                owner=owner,
                limits=self.limits,
                lease_seconds=self.lease_seconds,
                max_duration=self.max_duration,
            )
            if permit is not None:
                break
            if time.monotonic() >= deadline:
                raise ProviderCapacityUnavailableError(
                    "Fleet provider capacity wait budget exceeded"
                )
            await asyncio.sleep(min(0.05, max(0, deadline - time.monotonic())))
        lease = ProviderLease(self.ledger, permit)

        async def renew():
            while True:
                await asyncio.sleep(self.lease_seconds / 3)
                try:
                    lease.permit = await asyncio.to_thread(
                        self.ledger.renew_provider_permit,
                        lease.permit,
                        lease_seconds=self.lease_seconds,
                    )
                except Exception as exc:
                    lease.error = exc
                    return

        heartbeat = asyncio.create_task(renew())
        try:
            yield lease
            lease.check()
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)
            try:
                await asyncio.wait_for(
                    asyncio.to_thread(
                        self.ledger.release_provider_permit,
                        lease.permit,
                    ),
                    timeout=5,
                )
            except ConflictError:
                # Expiry/reassignment already fences us; never release a successor.
                pass
