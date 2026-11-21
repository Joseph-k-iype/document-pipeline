"""Protected immutable write plans and host-injected namespace coordination.

Graph markers remain the materialization authority. Reservations merely prevent
cooperating writers from interleaving a pinned multi-batch plan, including after a
process fails. No graph/metadata distributed transaction is claimed.
"""

import asyncio
import hashlib
import json
from datetime import UTC, datetime
from threading import Lock, RLock
from typing import Any, Literal
from weakref import WeakKeyDictionary

from chunk_embed.contracts import Contract
from pydantic import Field

from .errors import ConflictError, SecurityPolicyError, ValidationFailure
from .identity import digest, identifier
from .models import ExtractionResult
from .semantic import GraphMutation


class BatchManifest(Contract):
    id: str
    graph_id: str
    result_id: str
    result_digest: str
    baseline_revision: int = Field(ge=0)
    operation_ids: tuple[str, ...]
    atomic_batch_limit: int = Field(ge=1)
    mutations: tuple[GraphMutation, ...] = ()
    mutation_digests: tuple[str, ...] = ()


class WritePlan(Contract):
    schema_version: Literal["1.0"] = "1.0"
    id: str
    tenant_id: str
    namespace: str
    graph_id: str
    result: ExtractionResult
    manifest: BatchManifest
    manifest_digest: str
    approval_refs: tuple[str, ...] = ()
    allow_partial: bool = False


class PlanAbandonment(Contract):
    schema_version: Literal["1.0"] = "1.0"
    plan_id: str
    tenant_id: str
    manifest_digest: str
    actor_ref: str
    policy_revision: str
    run_id: str
    reason_code: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z][A-Za-z0-9_.-]*$")
    observed_receipts: tuple[dict, ...]
    unobserved_operation_ids: tuple[str, ...]
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class PlanReconciliation(Contract):
    plan_id: str
    manifest_digest: str
    receipts: tuple[dict, ...]
    unobserved_operation_ids: tuple[str, ...]
    abandonment: PlanAbandonment | None = None


def plan_identity(tenant_id, namespace, result):
    return identifier("materialization-plan-v1", tenant_id, namespace, digest(result))


def validate_plan(plan):
    from .writing import validate_grounding

    plan = WritePlan.model_validate(plan.model_dump(mode="json"))
    manifest, result = plan.manifest, plan.result
    validate_grounding(result)
    if (
        plan.id != plan_identity(plan.tenant_id, plan.namespace, result)
        or plan.tenant_id != result.provenance.context.tenant_id
        or manifest.graph_id != plan.graph_id
        or manifest.result_id != result.id
        or manifest.result_digest != digest(result)
        or plan.manifest_digest != digest(manifest)
        or manifest.operation_ids != tuple(m.operation_id for m in manifest.mutations)
        or manifest.mutation_digests != tuple(digest(m) for m in manifest.mutations)
        or manifest.id
        != identifier(
            "batch-manifest-v2",
            plan.graph_id,
            result.id,
            digest(result),
            manifest.baseline_revision,
            list(manifest.mutation_digests),
        )
        or result.state != "complete"
        and not (plan.allow_partial and result.state == "partial")
    ):
        raise ValidationFailure("Write plan identity or checksums differ")
    entities = {r.id: r for r in result.entities}
    assertions = {r.id: r for r in result.assertions}
    seen_entities: set[str] = set()
    seen_assertions: set[str] = set()
    for index, mutation in enumerate(manifest.mutations):
        if (
            mutation.operation_id != identifier("materialize", plan.graph_id, result.id, index)
            or mutation.expected_revision != manifest.baseline_revision + index
            or tuple(mutation.approval_refs) != plan.approval_refs
            or mutation.decisions
            or mutation.records
            or mutation.purge_record_ids
            or len(mutation.assertions) > manifest.atomic_batch_limit
            or any(r.state != "candidate" or assertions.get(r.id) != r for r in mutation.assertions)
            or any(entities.get(r.id) != r for r in mutation.entities)
        ):
            raise ValidationFailure("Write plan mutates outside its exact candidate result")
        seen_entities.update(r.id for r in mutation.entities)
        seen_assertions.update(r.id for r in mutation.assertions)
    if seen_entities != set(entities) or seen_assertions != set(assertions):
        raise ValidationFailure("Write plan omits canonical candidate records")
    return plan


class MemoryWritePlanStore:
    durable = False

    def __init__(self, *, tenant_id, authorize=None):
        self.tenant_id, self.authorize = tenant_id, authorize
        self._plans: dict[str, WritePlan] = {}
        self._abandonments: dict[str, PlanAbandonment] = {}
        self._lock = RLock()

    def _check(self, action, plan=None):
        if plan is not None and plan.tenant_id != self.tenant_id:
            raise SecurityPolicyError("Write plan belongs to another tenant")
        if self.authorize and self.authorize(action, plan) is not True:
            raise SecurityPolicyError("Current write-plan access denied")

    def get(self, plan_id):
        self._check("read")
        with self._lock:
            plan = self._plans.get(plan_id)
            if plan is not None:
                self._check("read", plan)
                return validate_plan(plan)
            return None

    def accept(self, plan):
        plan = validate_plan(plan)
        self._check("write", plan)
        with self._lock:
            previous = self._plans.get(plan.id)
            if previous is not None and previous != plan:
                raise ConflictError("Immutable write plan conflicts")
            self._plans.setdefault(plan.id, plan)
            return validate_plan(self._plans[plan.id])

    def get_abandonment(self, plan_id):
        self._check("read")
        with self._lock:
            decision = self._abandonments.get(plan_id)
            if decision is not None:
                self._check("read", decision)
                return PlanAbandonment.model_validate(decision.model_dump(mode="json"))
            return None

    def record_abandonment(self, decision):
        decision = PlanAbandonment.model_validate(decision.model_dump(mode="json"))
        self._check("abandon", decision)
        plan = self.get(decision.plan_id)
        if plan is None or plan.manifest_digest != decision.manifest_digest:
            raise ConflictError("Abandonment differs from the accepted write plan")
        with self._lock:
            prior = self._abandonments.get(decision.plan_id)
            if prior is not None and prior != decision:
                raise ConflictError("Immutable plan abandonment conflicts")
            self._abandonments.setdefault(decision.plan_id, decision)
        return PlanAbandonment.model_validate(decision.model_dump(mode="json"))


class PostgresWritePlanStore(MemoryWritePlanStore):
    durable = True

    def __init__(self, *, engine, tenant_id, authorize=None):
        super().__init__(tenant_id=tenant_id, authorize=authorize)
        import sqlalchemy as sa

        if engine.dialect.name != "postgresql":
            raise ValueError("Write-plan persistence requires PostgreSQL")
        self.engine, self.sa = engine, sa
        self.schema = sa.MetaData()
        self.table = sa.Table(
            "entity_extract_write_plans",
            self.schema,
            sa.Column("tenant", sa.String(256), primary_key=True),
            sa.Column("id", sa.String(256), primary_key=True),
            sa.Column("payload", sa.Text, nullable=False),
        )

        self.abandonments = sa.Table(
            "entity_extract_write_plan_abandonments",
            self.schema,
            sa.Column("tenant", sa.String(256), primary_key=True),
            sa.Column("plan_id", sa.String(256), primary_key=True),
            sa.Column("payload", sa.Text, nullable=False),
        )

    def initialize(self):
        with self.engine.begin() as conn:
            self.schema.create_all(conn)
        self.coordinator().initialize()

    def coordinator(self):
        return PostgresNamespaceCoordinator(engine=self.engine, tenant_id=self.tenant_id)

    def get(self, plan_id):
        self._check("read")
        t, sa = self.table, self.sa
        with self.engine.connect() as conn:
            value = conn.execute(
                sa.select(t.c.payload).where(t.c.tenant == self.tenant_id, t.c.id == plan_id)
            ).scalar_one_or_none()
        if value is None:
            return None
        plan = validate_plan(WritePlan.model_validate_json(value))
        self._check("read", plan)
        return plan

    def accept(self, plan):
        from monitoring_audit.persistence import accept_immutable

        plan = validate_plan(plan)
        self._check("write", plan)
        row = dict(
            tenant=self.tenant_id,
            id=plan.id,
            payload=json.dumps(plan.model_dump(mode="json"), sort_keys=True, separators=(",", ":")),
        )
        with self.engine.begin() as conn:
            accept_immutable(
                conn,
                self.table,
                [row],
                keys=("tenant", "id"),
                compare=("payload",),
                conflict=lambda: ConflictError("Immutable write plan conflicts"),
            )
        return plan

    def get_abandonment(self, plan_id):
        self._check("read")
        t, sa = self.abandonments, self.sa
        with self.engine.connect() as conn:
            raw = conn.execute(
                sa.select(t.c.payload).where(t.c.tenant == self.tenant_id, t.c.plan_id == plan_id)
            ).scalar_one_or_none()
        if raw is None:
            return None
        decision = PlanAbandonment.model_validate_json(raw)
        self._check("read", decision)
        return decision

    def record_abandonment(self, decision):
        from monitoring_audit.persistence import accept_immutable

        decision = PlanAbandonment.model_validate(decision.model_dump(mode="json"))
        self._check("abandon", decision)
        plan = self.get(decision.plan_id)
        if plan is None or plan.manifest_digest != decision.manifest_digest:
            raise ConflictError("Abandonment differs from the accepted write plan")
        row = dict(
            tenant=self.tenant_id,
            plan_id=decision.plan_id,
            payload=json.dumps(
                decision.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
            ),
        )
        with self.engine.begin() as conn:
            accept_immutable(
                conn,
                self.abandonments,
                [row],
                keys=("tenant", "plan_id"),
                compare=("payload",),
                conflict=lambda: ConflictError("Immutable plan abandonment conflicts"),
            )
        return decision


class LedgerWritePlanStore(MemoryWritePlanStore):
    durable = True

    def __init__(self, ledger, *, tenant_id, actor, authorize, claim=None):
        super().__init__(tenant_id=tenant_id, authorize=authorize)
        self.ledger, self.actor, self.claim = ledger, actor, claim
        self.durable = ledger.engine.dialect.name == "postgresql"

    def initialize(self):
        self.coordinator().initialize()

    def coordinator(self):
        return PostgresNamespaceCoordinator(engine=self.ledger.engine, tenant_id=self.tenant_id)

    def get(self, plan_id):
        self._check("read")
        row = self.ledger.get("extraction_write_plan", plan_id, tenant=self.tenant_id)
        if row is None:
            return None
        plan = validate_plan(WritePlan.model_validate(row["payload"]["plan"]))
        self._check("read", plan)
        return plan

    def accept(self, plan):
        plan = validate_plan(plan)
        self._check("write", plan)
        previous = self.get(plan.id)
        if previous is not None:
            if previous != plan:
                raise ConflictError("Immutable write plan conflicts")
            return previous
        row = dict(
            kind="extraction_write_plan",
            id=plan.id,
            payload={"plan": plan.model_dump(mode="json")},
            expected_revision=0,
            parents=[plan.result.id],
        )
        if self.claim:
            claim = self.claim() if callable(self.claim) else self.claim
            self.ledger.commit_claim(
                claim, records=[{**row, "tenant": self.tenant_id}], actor=self.actor
            )
        else:
            self.ledger.put_records([row], tenant=self.tenant_id, actor=self.actor)
        return plan

    def get_abandonment(self, plan_id):
        self._check("read")
        row = self.ledger.get("extraction_write_plan_abandoned", plan_id, tenant=self.tenant_id)
        if row is None:
            return None
        decision = PlanAbandonment.model_validate(row["payload"]["decision"])
        self._check("read", decision)
        return decision

    def record_abandonment(self, decision):
        decision = PlanAbandonment.model_validate(decision.model_dump(mode="json"))
        self._check("abandon", decision)
        plan = self.get(decision.plan_id)
        if plan is None or plan.manifest_digest != decision.manifest_digest:
            raise ConflictError("Abandonment differs from the accepted write plan")
        previous = self.get_abandonment(decision.plan_id)
        if previous is not None:
            if previous != decision:
                raise ConflictError("Immutable plan abandonment conflicts")
            return previous
        row = dict(
            kind="extraction_write_plan_abandoned",
            id=decision.plan_id,
            payload={"decision": decision.model_dump(mode="json")},
            expected_revision=0,
            parents=[decision.plan_id],
        )
        if self.claim:
            claim = self.claim() if callable(self.claim) else self.claim
            self.ledger.commit_claim(
                claim, records=[{**row, "tenant": self.tenant_id}], actor=self.actor
            )
        else:
            self.ledger.put_records([row], tenant=self.tenant_id, actor=self.actor)
        return decision


class _MemoryLease:
    def __init__(self, coordinator, key, lock):
        self.coordinator, self.key, self.lock = coordinator, key, lock
        self.active_plan_id = coordinator._active.get(key)

    def reserve(self, plan_id):
        if self.active_plan_id not in (None, plan_id):
            raise ConflictError("Namespace has an unfinished materialization plan")
        self.coordinator._active[self.key] = self.active_plan_id = plan_id

    def complete(self):
        self.coordinator._active.pop(self.key, None)
        self.active_plan_id = None

    def release(self):
        self.lock.release()


class MemoryNamespaceCoordinator:
    """Process-local cooperation only; durable adapters need shared coordination."""

    durable = False
    _guard = RLock()
    _locks: dict[tuple[str, str], Any] = {}
    _active: dict[tuple[str, str], str] = {}

    def __init__(self, *, tenant_id, timeout_seconds=30):
        self.tenant_id, self.timeout_seconds = tenant_id, timeout_seconds

    def acquire(self, namespace):
        key = self.tenant_id, namespace
        with self._guard:
            lock = self._locks.setdefault(key, Lock())
        if not lock.acquire(timeout=self.timeout_seconds):
            raise ConflictError("Materialization namespace is busy")
        return _MemoryLease(self, key, lock)


class _PostgresLease:
    def __init__(self, coordinator, conn, key, namespace, active_plan_id):
        self.coordinator, self.conn, self.key, self.namespace = coordinator, conn, key, namespace
        self.active_plan_id = active_plan_id

    def reserve(self, plan_id):
        from sqlalchemy.dialects.postgresql import insert

        if self.active_plan_id not in (None, plan_id):
            raise ConflictError("Namespace has an unfinished materialization plan")
        t = self.coordinator.table
        self.conn.execute(
            insert(t)
            .values(tenant=self.coordinator.tenant_id, namespace=self.namespace, plan_id=plan_id)
            .on_conflict_do_update(
                index_elements=["tenant", "namespace"], set_={"plan_id": plan_id}
            )
        )
        self.conn.commit()  # Session advisory lock remains held across commits.
        self.active_plan_id = plan_id

    def complete(self):
        t = self.coordinator.table
        self.conn.execute(
            t.delete().where(
                t.c.tenant == self.coordinator.tenant_id,
                t.c.namespace == self.namespace,
                t.c.plan_id == self.active_plan_id,
            )
        )
        self.conn.commit()
        self.active_plan_id = None

    def release(self):
        try:
            self.conn.rollback()
            self.conn.execute(
                self.coordinator.sa.text("SELECT pg_advisory_unlock(:key)"), {"key": self.key}
            )
            self.conn.commit()
        except BaseException:
            self.conn.invalidate()
            raise
        finally:
            self.conn.close()


class PostgresNamespaceCoordinator:
    durable = True

    def __init__(self, *, engine, tenant_id, timeout_seconds=30, connector=None):
        import sqlalchemy as sa
        from sqlalchemy.pool import NullPool

        if engine.dialect.name != "postgresql":
            raise ValueError("Namespace coordination requires PostgreSQL")
        if not 0 < timeout_seconds <= 60:
            raise ValueError("Namespace lock timeout must be bounded")
        self.engine, self.tenant_id, self.timeout_seconds, self.sa = (
            engine,
            tenant_id,
            timeout_seconds,
            sa,
        )
        self._lock_engine: Any = None
        if connector is None:
            self._lock_engine = sa.create_engine(engine.url, poolclass=NullPool)
            self._connect = self._lock_engine.connect
        else:
            self._lock_engine = None
            self._connect = connector
        self.schema = sa.MetaData()
        self.table = sa.Table(
            "entity_extract_write_namespaces",
            self.schema,
            sa.Column("tenant", sa.String(256), primary_key=True),
            sa.Column("namespace", sa.String(1024), primary_key=True),
            sa.Column("plan_id", sa.String(256), nullable=False),
        )

    def initialize(self):
        with self.engine.begin() as conn:
            self.schema.create_all(conn)

    def acquire(self, namespace):
        key = int.from_bytes(
            hashlib.sha256(
                json.dumps(["entity-extract-write", self.tenant_id, namespace]).encode()
            ).digest()[:8],
            "big",
            signed=True,
        )
        conn = self._connect()
        try:
            conn.execute(
                self.sa.text("SELECT set_config('lock_timeout', :timeout, false)"),
                {"timeout": f"{int(self.timeout_seconds * 1000)}ms"},
            )
            conn.execute(self.sa.text("SELECT pg_advisory_lock(:key)"), {"key": key})
            conn.commit()
            t = self.table
            active = conn.execute(
                self.sa.select(t.c.plan_id).where(
                    t.c.tenant == self.tenant_id, t.c.namespace == namespace
                )
            ).scalar_one_or_none()
            conn.commit()
            return _PostgresLease(self, conn, key, namespace, active)
        except BaseException:
            conn.invalidate()  # Discard a possibly acquired session-level lock.
            conn.close()
            raise


async def _finish_cleanup(cleanup):
    """Own one cleanup task until it finishes, retaining caller cancellation."""
    cancelled = False
    while not cleanup.done():
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            cancelled = True
        except Exception:
            break
    try:
        result = cleanup.result()
    except Exception:
        if cancelled:
            raise asyncio.CancelledError from None
        raise
    if cancelled:
        raise asyncio.CancelledError
    return result


async def release_namespace(lease):
    """Release exactly once even if caller cancellation occurs while queued."""
    await _finish_cleanup(asyncio.create_task(asyncio.to_thread(lease.release)))


async def acquire_namespace(coordinator, namespace):
    """Cancellation cannot orphan a lock acquired by an off-thread waiter."""
    future = asyncio.create_task(asyncio.to_thread(coordinator.acquire, namespace))
    try:
        return await asyncio.shield(future)
    except asyncio.CancelledError:

        async def release_when_acquired():
            lease = await future
            await asyncio.to_thread(lease.release)

        # A second cancellation must not cancel the acquisition or its release.
        # Keep ownership until the bounded acquisition and single release finish.
        try:
            await _finish_cleanup(asyncio.create_task(release_when_acquired()))
        except (Exception, asyncio.CancelledError):
            pass  # Preserve the original cancellation, including acquisition timeout.
        raise


_default_guard = RLock()
_default_stores: WeakKeyDictionary = WeakKeyDictionary()


def default_store(client, tenant_id):
    with _default_guard:
        stores = _default_stores.setdefault(client, {})
        return stores.setdefault(tenant_id, MemoryWritePlanStore(tenant_id=tenant_id))
