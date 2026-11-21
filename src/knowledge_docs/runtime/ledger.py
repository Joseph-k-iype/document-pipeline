"""Operational ledger for PostgreSQL.

Graph facts remain authoritative in FalkorDB. This database stores workflow and
artifact metadata, dependency edges, mutation intents, receipts and ACL state.
"""

from __future__ import annotations

import base64
import builtins
import hashlib
import hmac
import json
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Generic, TypeVar

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Column,
    Float,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
    delete,
    func,
    insert,
    literal,
    or_,
    select,
    text,
    true,
    update,
)
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.pool import NullPool

from ..errors import ConflictError
from ..identity import digest
from .claims import ExpiryReceipt, WorkClaim
from .migrations import upgrade

metadata = MetaData()
records = Table(
    "operational_records",
    metadata,
    Column("tenant", String(128), primary_key=True),
    Column("kind", String(64), primary_key=True),
    Column("id", String(256), primary_key=True),
    Column("revision", Integer, nullable=False),
    Column("payload", JSON, nullable=False),
    Column("updated_at", String(64), nullable=False),
)
links = Table(
    "lineage_edges",
    metadata,
    Column("tenant", String(128), primary_key=True),
    Column("parent", String(256), primary_key=True),
    Column("child", String(256), primary_key=True),
    Column("relation", String(64), primary_key=True),
)
events = Table(
    "audit_events",
    metadata,
    Column("event_id", String(64), primary_key=True),
    Column("tenant", String(128), nullable=False),
    Column("aggregate_id", String(256), nullable=False),
    Column("event_type", String(128), nullable=False),
    Column("actor", String(128), nullable=False),
    Column("created_at", String(64), nullable=False),
    Column("payload", JSON, nullable=False),
)
outbox = Table(
    "outbox",
    metadata,
    Column("id", String(256), primary_key=True),
    Column("tenant", String(128), nullable=False),
    Column("kind", String(128), nullable=False),
    Column("payload", JSON, nullable=False),
    Column("checksum", String(64), nullable=False),
    Column("state", String(32), nullable=False),
    Column("owner", String(128)),
    Column("fence", Integer, nullable=False, default=0),
    Column("attempts", Integer, nullable=False, default=0),
    Column("lease_until", Float, nullable=False, default=0),
    Column("available_at", Float, nullable=False, default=0),
)
acls = Table(
    "document_acls",
    metadata,
    Column("tenant", String(128), primary_key=True),
    Column("document_id", String(256), primary_key=True),
    Column("readers", JSON, nullable=False),
    Column("deleted", Boolean, nullable=False),
    Column("epoch", Integer, nullable=False),
)
Index("ix_acl_epoch", acls.c.tenant, acls.c.epoch)
Index("ix_outbox_available", outbox.c.state, outbox.c.available_at, outbox.c.lease_until)
Index(
    "ix_outbox_queue_tenant", outbox.c.kind, outbox.c.state, outbox.c.tenant, outbox.c.available_at
)
Index("ix_audit_aggregate", events.c.tenant, events.c.aggregate_id)

# One mutable row per queue/tenant, never one row per admission. Recent grant
# turns survive worker restarts and do not favor tenants with low lifetime use.
queue_admissions = Table(
    "queue_admissions",
    metadata,
    Column("queue", String(128), primary_key=True),
    Column("tenant", String(128), primary_key=True),
    Column("last_grant_turn", BigInteger, nullable=False),
)
Index("ix_queue_admissions_turn", queue_admissions.c.queue, queue_admissions.c.last_grant_turn)

# Reusable capacity slots bound metadata by configured fleet capacity. Every
# reassignment increments its fence; an expired holder cannot release a successor.
provider_permits = Table(
    "provider_permits",
    metadata,
    Column("pool", String(128), primary_key=True),
    Column("slot", Integer, primary_key=True),
    Column("tenant", String(128)),
    Column("model", String(256)),
    Column("owner", String(128)),
    Column("fence", Integer, nullable=False),
    Column("lease_until", Float, nullable=False),
    Column("max_until", Float, nullable=False),
)
Index("ix_provider_permits_expiry", provider_permits.c.lease_until)

# Additive schema v2: legacy operational records/outbox are unchanged.
claim_attempts = Table(
    "claim_attempts",
    metadata,
    Column("id", String(256), primary_key=True),
    Column("fence", Integer, primary_key=True),
    Column("tenant", String(128), nullable=False),
    Column("owner", String(128), nullable=False),
    Column("started_at", Float, nullable=False),
    Column("lease_until", Float, nullable=False),
    Column("outcome", String(32)),
)
claim_limits = Table(
    "claim_limits",
    metadata,
    Column("id", String(256), primary_key=True),
    Column("max_attempts", Integer, nullable=False),
)
read_snapshots = Table(
    "read_snapshots",
    metadata,
    Column("id", String(64), primary_key=True),
    Column("tenant", String(128), nullable=False),
    Column("filter_digest", String(64), nullable=False),
    Column("cursor_key", String(64), nullable=False),
    Column("expires_at", Float, nullable=False),
)
snapshot_entries = Table(
    "snapshot_entries",
    metadata,
    Column("snapshot_id", String(64), primary_key=True),
    Column("tenant", String(128), nullable=False),
    Column("kind", String(64), nullable=False),
    Column("id", String(256), primary_key=True),
    Column("revision", Integer, nullable=False),
    Column("payload", JSON, nullable=False),
    Column("updated_at", String(64), nullable=False),
)
Index("ix_read_snapshots_expiry", read_snapshots.c.expires_at)
Index("ix_outbox_kind_lease", outbox.c.kind, outbox.c.state, outbox.c.lease_until)
Index(
    "ix_records_corpus_scan",
    records.c.tenant,
    records.c.kind,
    func.coalesce(records.c.payload["corpus_id"].as_string(), "default"),
    records.c.id,
)
Index(
    "ix_records_graph_scan",
    records.c.tenant,
    records.c.kind,
    records.c.payload["graph"].as_string(),
    records.c.id,
)
Index(
    "ix_records_state_scan",
    records.c.tenant,
    records.c.kind,
    func.coalesce(records.c.payload["state"].as_string(), records.c.payload["status"].as_string()),
    records.c.id,
)
T = TypeVar("T")


@dataclass(frozen=True)
class Page(Generic[T]):
    items: list[T]
    next_cursor: str | None
    complete: bool
    total: int | None = None
    truncation_reason: str | None = None
    snapshot_id: str | None = None
    consistency: str = "snapshot"


class Ledger:
    audit_timeout_seconds: float = 5.0

    def __init__(self, url: str, *, clock=None):
        self._clock_injected = clock is not None
        self.clock = clock or (lambda: time.time())
        parsed = make_url(url)
        if parsed.get_backend_name() != "postgresql":
            raise ValueError("Runtime persistence requires PostgreSQL")
        if parsed.drivername == "postgresql":
            parsed = parsed.set(drivername="postgresql+psycopg")
        self.engine = create_engine(parsed, pool_pre_ping=True)
        # Guards must not reserve operational pool slots while awaiting nested reads.
        self._guard_engine = create_engine(parsed, poolclass=NullPool, pool_pre_ping=True)
        upgrade(self.engine, metadata)

    @contextmanager
    def corpus_guard(self, tenant: str, corpus: str, *, exclusive: bool = False):
        """Drain SDK mutations before sealing; never hold this during model calls.

        PostgreSQL locks coordinate workers across processes. The dedicated
        transaction contains no operational writes.
        """
        if self.engine.dialect.name == "postgresql":
            key = int.from_bytes(
                hashlib.sha256(f"kdocs:corpus:{tenant}:{corpus}".encode()).digest()[:8],
                "big",
                signed=True,
            )
            assert self._guard_engine is not None
            with self._guard_engine.begin() as conn:
                conn.execute(text("SET LOCAL lock_timeout = '30s'"))
                function = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
                try:
                    conn.execute(text(f"SELECT {function}(:key)"), {"key": key})
                except DBAPIError as exc:
                    raise ConflictError(
                        "Corpus is busy; retry after in-flight operations drain"
                    ) from exc
                yield

    def repairable_jobs(self, limit: int = 100, queue_kind: str | None = None):
        with self.engine.connect() as conn:
            return [
                dict(r)
                for r in conn.execute(
                    select(records.c.tenant, records.c.id, records.c.payload)
                    .where(
                        records.c.kind == "job",
                        records.c.payload["state"].as_string() == "queued",
                        records.c.payload["queue_kind"].as_string() == queue_kind
                        if queue_kind
                        else true(),
                    )
                    .order_by(records.c.updated_at)
                    .limit(limit)
                ).mappings()
            ]

    def get(self, kind: str, id: str, *, tenant: str) -> dict | None:
        with self.engine.connect() as conn:
            row = (
                conn.execute(
                    select(records).where(
                        records.c.tenant == tenant, records.c.kind == kind, records.c.id == id
                    )
                )
                .mappings()
                .first()
            )
            return dict(row) if row else None

    def list(
        self, kind: str, *, tenant: str, limit: int = 100, offset: int = 0
    ) -> builtins.list[dict]:
        with self.engine.connect() as conn:
            return [
                dict(r)
                for r in conn.execute(
                    select(records)
                    .where(records.c.tenant == tenant, records.c.kind == kind)
                    .order_by(records.c.updated_at.desc())
                    .limit(min(limit, 1000))
                    .offset(offset)
                ).mappings()
            ]

    def put(
        self,
        kind: str,
        id: str,
        payload: dict,
        *,
        tenant: str,
        parents: builtins.list[str] | None = None,
        expected_revision: int | None = None,
        actor: str = "system",
    ) -> dict:
        with self._write_transaction() as conn:
            return self._put_record(
                conn,
                kind,
                id,
                payload,
                tenant=tenant,
                parents=parents,
                expected_revision=expected_revision,
                actor=actor,
            )

    def put_records(self, values: builtins.list[dict], *, tenant: str, actor="system"):
        """Commit related records and their CAS checks in one transaction."""
        with self._write_transaction() as conn:
            return [
                self._put_record(
                    conn,
                    item["kind"],
                    item["id"],
                    item["payload"],
                    tenant=tenant,
                    expected_revision=item.get("expected_revision"),
                    parents=item.get("parents"),
                    actor=actor,
                )
                for item in values
            ]

    def _put_record(
        self,
        conn,
        kind,
        id,
        payload,
        *,
        tenant,
        parents=None,
        expected_revision=None,
        actor="system",
    ):
        query = (
            select(records)
            .where(records.c.tenant == tenant, records.c.kind == kind, records.c.id == id)
            .with_for_update()
        )
        old = conn.execute(query).mappings().first()
        revision = old["revision"] if old else 0
        if expected_revision is not None and revision != expected_revision:
            raise ConflictError("Operational record revision changed")
        if isinstance(payload, dict) and payload.get("provenance"):
            from .chunk_embedding import persist_bundle

            payload = {
                **payload,
                "provenance": persist_bundle(
                    self, conn, payload["provenance"], tenant=tenant, actor=actor
                ),
            }
        value = {
            "tenant": tenant,
            "kind": kind,
            "id": id,
            "revision": revision + 1,
            "payload": payload,
            "updated_at": datetime.now(UTC).isoformat(),
        }
        if old:
            changed = conn.execute(
                update(records)
                .where(
                    records.c.tenant == tenant,
                    records.c.kind == kind,
                    records.c.id == id,
                    records.c.revision == revision,
                )
                .values(**value)
            ).rowcount
            if changed != 1:
                raise ConflictError("Operational record changed concurrently")
        else:
            try:
                conn.execute(insert(records).values(**value))
            except IntegrityError as exc:
                raise ConflictError("Operational record created concurrently") from exc
        for parent in parents or []:
            exists = conn.execute(
                select(links).where(
                    links.c.tenant == tenant,
                    links.c.parent == parent,
                    links.c.child == id,
                    links.c.relation == "derived_from",
                )
            ).first()
            if not exists:
                conn.execute(
                    insert(links).values(
                        tenant=tenant, parent=parent, child=id, relation="derived_from"
                    )
                )
        conn.execute(
            insert(events).values(
                event_id=uuid.uuid4().hex,
                tenant=tenant,
                aggregate_id=id,
                event_type=f"{kind}.updated",
                actor=actor,
                created_at=value["updated_at"],
                payload={"revision": revision + 1, "payload_digest": digest(payload)},
            )
        )
        return value

    def audit(self, tenant: str, aggregate_id: str, event_type: str, *, actor: str, payload: dict):
        from monitoring_audit import AuditContext, AuditRecord, PostgresAuditSink
        from monitoring_audit.catalog import fields_for_event
        from monitoring_audit.integration import legacy_identity
        from monitoring_audit.metadata import sanitize_metadata

        payload = sanitize_metadata(payload, allowed_keys=fields_for_event(event_type))
        record = AuditRecord(
            event_name=legacy_identity(event_type),
            action="observe",
            target_ref=legacy_identity(aggregate_id),
            context=AuditContext(
                tenant_id=legacy_identity(tenant),
                actor_id=legacy_identity(actor),
                emitter="knowledge-docs",
            ),
            attributes=payload,
        )
        with self.engine.begin() as conn:
            conn.execute(
                insert(events).values(
                    event_id=record.event_id,
                    tenant=tenant,
                    aggregate_id=aggregate_id,
                    event_type=event_type,
                    actor=actor,
                    created_at=record.occurred_at.isoformat(),
                    payload=payload,
                )
            )
            PostgresAuditSink(
                engine=self.engine,
                tenant_id=legacy_identity(tenant),
                timeout_seconds=getattr(self, "audit_timeout_seconds", 5),
            ).append_in_transaction(conn, [record])

    def history(self, aggregate_id: str, *, tenant: str, limit: int = 100):
        with self.engine.connect() as conn:
            return [
                dict(r)
                for r in conn.execute(
                    select(events)
                    .where(events.c.tenant == tenant, events.c.aggregate_id == aggregate_id)
                    .order_by(events.c.created_at)
                    .limit(limit)
                ).mappings()
            ]

    def trace(self, id: str, *, tenant: str, depth: int = 8, edge_limit: int = 1000) -> dict:
        if not 0 <= depth <= 16 or edge_limit < 1:
            raise ValueError("Lineage depth must be 0..16 and edge limit positive")
        seen, frontier = {id}, {id}
        result_edges: dict[tuple[str, str, str], dict] = {}
        reason = None
        with self.engine.connect() as conn:
            conn = conn.execution_options(isolation_level="REPEATABLE READ")
            conn.begin()
            for level in range(depth + 1):
                if not frontier:
                    break
                query = (
                    select(links)
                    .where(
                        links.c.tenant == tenant,
                        or_(links.c.parent.in_(frontier), links.c.child.in_(frontier)),
                    )
                    .order_by(links.c.parent, links.c.child, links.c.relation)
                    .limit(edge_limit + 1)
                )
                # Exclude visited edges in Python while streaming; known edges do
                # not consume the result budget. Fetching stops at limit + 1.
                next_ids: set[str] = set()
                for row in conn.execute(query).mappings():
                    key = (row["parent"], row["child"], row["relation"])
                    if key in result_edges:
                        continue
                    if level == depth:
                        reason = "depth_limit"
                        break
                    if len(result_edges) >= edge_limit:
                        reason = "edge_limit"
                        break
                    result_edges[key] = dict(row)
                    next_ids.update((row["parent"], row["child"]))
                if reason:
                    break
                frontier = next_ids - seen
                seen.update(next_ids)
            # Include endpoints of retained edges even when traversal was cut.
            seen.update(
                value[key] for value in result_edges.values() for key in ("parent", "child")
            )
            nodes = [
                dict(row)
                for row in conn.execute(
                    select(records).where(
                        records.c.tenant == tenant,
                        records.c.id.in_(seen),
                    )
                ).mappings()
            ]
        return {
            "nodes": nodes,
            "edges": list(result_edges.values()),
            "truncated": reason is not None,
            "complete": reason is None,
            "truncation_reason": reason,
            "edge_limit": edge_limit,
            "depth_limit": depth,
            "consistency": "snapshot",
        }

    def enqueue(self, id: str, tenant: str, kind: str, payload: dict):
        checksum = digest({"tenant": tenant, "kind": kind, "payload": payload})
        try:
            with self._write_transaction() as conn:
                old = conn.execute(select(outbox).where(outbox.c.id == id)).mappings().first()
                if old:
                    if old["checksum"] != checksum:
                        raise ConflictError("Operation ID reused with different payload")
                    return
                conn.execute(
                    insert(outbox).values(
                        id=id,
                        tenant=tenant,
                        kind=kind,
                        payload=payload,
                        checksum=checksum,
                        state="pending",
                        fence=0,
                        attempts=0,
                        lease_until=0,
                        available_at=0,
                    )
                )
        except IntegrityError as exc:
            with self.engine.connect() as conn:
                existing = conn.execute(
                    select(outbox.c.checksum).where(outbox.c.id == id)
                ).scalar_one_or_none()
            if existing != checksum:
                raise ConflictError("Operation ID reused with different payload") from exc

    def _enqueue_record(self, conn, id, tenant, kind, payload):
        checksum = digest({"tenant": tenant, "kind": kind, "payload": payload})
        old = conn.execute(select(outbox).where(outbox.c.id == id)).mappings().first()
        if old:
            if old["checksum"] != checksum:
                raise ConflictError("Operation ID reused with different payload")
            return
        conn.execute(
            insert(outbox).values(
                id=id,
                tenant=tenant,
                kind=kind,
                payload=payload,
                checksum=checksum,
                state="pending",
                fence=0,
                attempts=0,
                lease_until=0,
                available_at=0,
            )
        )

    def capture_operation(
        self,
        operation_id,
        payload,
        *,
        tenant,
        document_id,
        readers,
        queue_kind,
        dispatch_payload=None,
        actor="system",
    ):
        """Capture a document job, initial ACL and durable dispatch atomically.

        Blob upload precedes this transaction. Failure can leave an unreferenced
        immutable blob, but can never leave an accepted job without its dispatch.
        An immutable capture digest makes retries safe after the job advances.
        """
        dispatch_payload = (
            dispatch_payload if dispatch_payload is not None else {"job_id": operation_id}
        )
        fingerprint = digest(
            {
                "payload": payload,
                "document_id": document_id,
                "readers": sorted(set(readers)),
                "queue_kind": queue_kind,
                "dispatch_payload": dispatch_payload,
            }
        )
        with self._write_transaction() as conn:
            # Serialize first captures and ACL epoch initialization on PostgreSQL.
            if self.engine.dialect.name == "postgresql":
                self._advisory_lock(conn, "capture:" + tenant)
            old = (
                conn.execute(
                    select(records).where(
                        records.c.tenant == tenant,
                        records.c.kind == "operation_capture",
                        records.c.id == operation_id,
                    )
                )
                .mappings()
                .first()
            )
            if old:
                if old["payload"]["digest"] != fingerprint:
                    raise ConflictError("Operation ID reused with different capture")
                return dict(
                    conn.execute(
                        select(records).where(
                            records.c.tenant == tenant,
                            records.c.kind == "job",
                            records.c.id == operation_id,
                        )
                    )
                    .mappings()
                    .one()
                )
            result = self._put_record(
                conn, "job", operation_id, payload, tenant=tenant, expected_revision=0, actor=actor
            )
            self._put_record(
                conn,
                "operation_capture",
                operation_id,
                {"digest": fingerprint},
                tenant=tenant,
                expected_revision=0,
                actor=actor,
            )
            epoch_row = (
                conn.execute(
                    select(records)
                    .where(
                        records.c.tenant == tenant,
                        records.c.kind == "authorization",
                        records.c.id == "epoch",
                    )
                    .with_for_update()
                )
                .mappings()
                .first()
            )
            epoch = self._put_record(
                conn,
                "authorization",
                "epoch",
                {},
                tenant=tenant,
                expected_revision=epoch_row["revision"] if epoch_row else 0,
                actor=actor,
            )["revision"]
            # Initial capture must not overwrite an existing document's policy.
            conn.execute(
                insert(acls).values(
                    tenant=tenant,
                    document_id=document_id,
                    readers=sorted(set(readers)),
                    deleted=False,
                    epoch=epoch,
                )
            )
            self._enqueue_record(conn, operation_id, tenant, queue_kind, dispatch_payload)
            return result

    @staticmethod
    def _advisory_lock(conn, identity):
        key = int.from_bytes(hashlib.sha256(identity.encode()).digest()[:8], "big", signed=True)
        conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})

    def acquire_provider_permit(
        self,
        pool,
        *,
        tenant,
        model,
        owner,
        limits,
        lease_seconds=120,
        max_duration=3600,
    ):
        from .scheduling import ProviderPermit

        if not 0 < lease_seconds <= 3600 or not 0 < max_duration <= 86400:
            raise ValueError("Provider permit duration exceeds finite bounds")
        with self._write_transaction() as conn:
            if self.engine.dialect.name == "postgresql":
                self._advisory_lock(conn, "provider:" + pool)
            now = self._provider_time(conn)
            rows = (
                conn.execute(
                    select(provider_permits)
                    .where(
                        provider_permits.c.pool == pool,
                    )
                    .order_by(provider_permits.c.slot)
                    .with_for_update()
                )
                .mappings()
                .all()
            )
            active = [row for row in rows if row["owner"] and row["lease_until"] > now]
            if (
                len(active) >= limits.global_limit
                or sum(row["tenant"] == tenant for row in active) >= limits.tenant_limit
                or sum(row["model"] == model for row in active) >= limits.model_limit
            ):
                return None
            reusable = next((row for row in rows if row["lease_until"] <= now), None)
            slot = (
                reusable["slot"] if reusable else max((row["slot"] for row in rows), default=-1) + 1
            )
            fence = reusable["fence"] + 1 if reusable else 1
            values = dict(
                pool=pool,
                slot=slot,
                tenant=tenant,
                model=model,
                owner=owner,
                fence=fence,
                lease_until=now + min(lease_seconds, max_duration),
                max_until=now + max_duration,
            )
            if reusable:
                conn.execute(
                    update(provider_permits)
                    .where(
                        provider_permits.c.pool == pool,
                        provider_permits.c.slot == slot,
                    )
                    .values(**values)
                )
            else:
                conn.execute(insert(provider_permits).values(**values))
            return ProviderPermit(
                pool, slot, tenant, model, owner, fence, values["lease_until"], values["max_until"]
            )

    def _provider_time(self, conn):
        # Fleet workers may have skewed wall clocks. Production PostgreSQL uses
        # one authoritative clock; constructor injection remains for deterministic
        # expiry tests. Existing work-claim clock behavior stays unchanged.
        if self.engine.dialect.name == "postgresql" and not self._clock_injected:
            return float(
                conn.execute(text("SELECT EXTRACT(EPOCH FROM clock_timestamp())")).scalar_one()
            )
        return self.clock()

    def _provider_permit_row(self, conn, permit):
        now = self._provider_time(conn)
        row = (
            conn.execute(
                select(provider_permits)
                .where(
                    provider_permits.c.pool == permit.pool,
                    provider_permits.c.slot == permit.slot,
                    provider_permits.c.tenant == permit.tenant_id,
                    provider_permits.c.model == permit.model,
                    provider_permits.c.owner == permit.owner,
                    provider_permits.c.fence == permit.fence,
                    provider_permits.c.lease_until > now,
                    provider_permits.c.max_until > now,
                )
                .with_for_update()
            )
            .mappings()
            .first()
        )
        if row is None or min(row["lease_until"], row["max_until"]) <= self._provider_time(conn):
            raise ConflictError("Provider permit lease is stale")
        return row

    def assert_provider_permit(self, permit):
        with self._write_transaction() as conn:
            self._provider_permit_row(conn, permit)

    def renew_provider_permit(self, permit, *, lease_seconds=120):
        from dataclasses import replace

        if not 0 < lease_seconds <= 3600:
            raise ValueError("Provider lease duration exceeds finite bounds")
        with self._write_transaction() as conn:
            row = self._provider_permit_row(conn, permit)
            until = min(
                row["max_until"], max(row["lease_until"], self._provider_time(conn) + lease_seconds)
            )
            conn.execute(
                update(provider_permits)
                .where(
                    provider_permits.c.pool == permit.pool,
                    provider_permits.c.slot == permit.slot,
                )
                .values(lease_until=until)
            )
            return replace(permit, lease_until=until)

    def release_provider_permit(self, permit):
        with self._write_transaction() as conn:
            self._provider_permit_row(conn, permit)
            conn.execute(
                update(provider_permits)
                .where(
                    provider_permits.c.pool == permit.pool,
                    provider_permits.c.slot == permit.slot,
                )
                .values(owner=None, tenant=None, model=None, lease_until=0, max_until=0)
            )

    def cleanup_provider_permits(self, *, limit=100):
        """Clear bounded expired holders; retain slots and monotonic fences."""
        if not 1 <= limit <= 1000:
            raise ValueError("Cleanup limit must be 1..1000")
        with self._write_transaction() as conn:
            expired = (
                conn.execute(
                    select(provider_permits)
                    .where(
                        provider_permits.c.lease_until <= self._provider_time(conn),
                        provider_permits.c.owner.is_not(None),
                    )
                    .order_by(provider_permits.c.lease_until)
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                )
                .mappings()
                .all()
            )
            for row in expired:
                conn.execute(
                    update(provider_permits)
                    .where(
                        provider_permits.c.pool == row["pool"],
                        provider_permits.c.slot == row["slot"],
                    )
                    .values(owner=None, tenant=None, model=None, lease_until=0, max_until=0)
                )
            return len(expired)

    def claim(
        self,
        owner: str,
        *,
        limit: int = 10,
        lease_seconds: float = 60,
        max_attempts: int = 5,
        kind: str | None = None,
    ) -> builtins.list[dict]:
        """Rotate eligible tenants durably within each queue, across batches.

        Rank-one jobs precede rank-two jobs in a batch; at each rank the least
        recently granted tenant wins. New tenants join at the current queue
        turn. This is admission fairness, not equal processing time or capacity.
        Known-ID acquire_claim intentionally does not participate in scheduling.
        """
        if limit < 1 or lease_seconds <= 0 or max_attempts < 1:
            raise ValueError("Claim bounds must be positive")
        self.expire_claims(queue_kind=kind, limit=max(limit, 100), max_attempts=max_attempts)
        with self.engine.connect() as conn:
            conn.begin()
            try:
                if self.engine.dialect.name == "postgresql":
                    # Scoped queues proceed independently. An unscoped legacy
                    # consumer excludes scoped schedulers while choosing jobs.
                    gate = int.from_bytes(
                        hashlib.sha256(b"kdocs:queue-scheduler:all").digest()[:8],
                        "big",
                        signed=True,
                    )
                    conn.execute(text("SET LOCAL lock_timeout = '10s'"))
                    function = (
                        "pg_advisory_xact_lock" if kind is None else "pg_advisory_xact_lock_shared"
                    )
                    conn.execute(text(f"SELECT {function}(:key)"), {"key": gate})
                    if kind is not None:
                        key = int.from_bytes(
                            hashlib.sha256(f"kdocs:queue-scheduler:{kind}".encode()).digest()[:8],
                            "big",
                            signed=True,
                        )
                        conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})
                now = self.clock()
                eligible = [
                    outbox.c.state == "pending",
                    outbox.c.available_at <= now,
                    outbox.c.lease_until <= now,
                    outbox.c.attempts < max_attempts,
                ]
                if kind is not None:
                    eligible.append(outbox.c.kind == kind)
                recent = queue_admissions.alias("recent_queue_admissions")
                turn = (
                    select(func.coalesce(func.max(recent.c.last_grant_turn), 0))
                    .where(recent.c.queue == outbox.c.kind)
                    .correlate(outbox)
                    .scalar_subquery()
                )
                # SQL initializes only previously unseen eligible queue/tenant
                # pairs. No queue contents are materialized in Python.
                unseen = (
                    select(outbox.c.kind, outbox.c.tenant, turn)
                    .select_from(
                        outbox.outerjoin(
                            queue_admissions,
                            (queue_admissions.c.queue == outbox.c.kind)
                            & (queue_admissions.c.tenant == outbox.c.tenant),
                        )
                    )
                    .where(*eligible, queue_admissions.c.tenant.is_(None))
                    .distinct()
                )
                conn.execute(
                    insert(queue_admissions).from_select(
                        ["queue", "tenant", "last_grant_turn"], unseen
                    )
                )
                ranked = (
                    select(
                        outbox.c.id,
                        func.row_number()
                        .over(
                            partition_by=(outbox.c.kind, outbox.c.tenant),
                            order_by=(outbox.c.available_at, outbox.c.id),
                        )
                        .label("tenant_rank"),
                    )
                    .where(*eligible)
                    .subquery()
                )
                query = (
                    select(outbox)
                    .join(ranked, ranked.c.id == outbox.c.id)
                    .join(
                        queue_admissions,
                        (queue_admissions.c.queue == outbox.c.kind)
                        & (queue_admissions.c.tenant == outbox.c.tenant),
                    )
                    .where(*eligible)
                    .order_by(
                        ranked.c.tenant_rank,
                        queue_admissions.c.last_grant_turn,
                        outbox.c.available_at,
                        outbox.c.kind,
                        outbox.c.tenant,
                        outbox.c.id,
                    )
                    .limit(limit)
                    .with_for_update(of=outbox, skip_locked=True)
                )
                rows = conn.execute(query).mappings().all()
                result = []
                turns: dict[str, int] = {}
                for row in rows:
                    queue = row["kind"]
                    if queue not in turns:
                        turns[queue] = conn.execute(
                            select(func.max(queue_admissions.c.last_grant_turn)).where(
                                queue_admissions.c.queue == queue
                            )
                        ).scalar_one()
                    turns[queue] += 1
                    conn.execute(
                        update(queue_admissions)
                        .where(
                            queue_admissions.c.queue == queue,
                            queue_admissions.c.tenant == row["tenant"],
                        )
                        .values(last_grant_turn=turns[queue])
                    )
                    values = {
                        "owner": owner,
                        "state": "leased",
                        "fence": row["fence"] + 1,
                        "attempts": row["attempts"] + 1,
                        "lease_until": now + lease_seconds,
                    }
                    conn.execute(update(outbox).where(outbox.c.id == row["id"]).values(**values))
                    conn.execute(
                        insert(claim_attempts).values(
                            id=row["id"],
                            tenant=row["tenant"],
                            fence=values["fence"],
                            owner=owner,
                            started_at=now,
                            lease_until=values["lease_until"],
                        )
                    )
                    self._set_claim_limit(conn, row["id"], max_attempts)
                    result.append({**dict(row), **values})
                conn.commit()
                return result
            except BaseException:
                conn.rollback()
                raise

    def ack(self, id: str, owner: str, fence: int):
        with self._write_transaction() as conn:
            row = self._owned_claim(conn, id, owner, fence)
            conn.execute(
                update(outbox).where(outbox.c.id == id).values(state="complete", lease_until=0)
            )
            self._finish_attempt(conn, row, "complete")

    def _owned_claim(self, conn, id, owner, fence):
        row = (
            conn.execute(
                select(outbox)
                .where(
                    outbox.c.id == id,
                    outbox.c.owner == owner,
                    outbox.c.fence == fence,
                    outbox.c.state == "leased",
                    outbox.c.lease_until > self.clock(),
                )
                .with_for_update()
            )
            .mappings()
            .first()
        )
        if row is None or row["lease_until"] <= self.clock():
            raise ConflictError("Outbox lease is stale")
        return row

    def retry(self, id: str, owner: str, fence: int, *, delay: float = 1, terminal: bool = False):
        with self._write_transaction() as conn:
            row = self._owned_claim(conn, id, owner, fence)
            bound = conn.execute(
                select(claim_limits.c.max_attempts).where(claim_limits.c.id == id)
            ).scalar_one_or_none()
            exhausted = row["attempts"] >= (bound if bound is not None else 5)
            conn.execute(
                update(outbox)
                .where(outbox.c.id == id)
                .values(
                    state="failed" if terminal or exhausted else "pending",
                    lease_until=0,
                    available_at=self.clock() + delay,
                )
            )
            self._finish_attempt(
                conn, row, "exhausted" if exhausted else "failed" if terminal else "retry"
            )
            if exhausted:
                self._record_exhaustion(conn, row)

    @contextmanager
    def _write_transaction(self):
        # Ownership and revision checks use PostgreSQL row locks.
        with self.engine.connect() as conn:
            conn.begin()
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    def _claim_row(self, conn, claim):
        claim = WorkClaim.from_row(claim)
        row = (
            conn.execute(
                select(outbox)
                .where(
                    outbox.c.id == claim.id,
                    outbox.c.tenant == claim.tenant_id,
                    outbox.c.owner == claim.owner,
                    outbox.c.fence == claim.fence,
                    outbox.c.state == "leased",
                    outbox.c.lease_until > self.clock(),
                )
                .with_for_update()
            )
            .mappings()
            .first()
        )
        if row is None or row["lease_until"] <= self.clock():
            raise ConflictError("Outbox lease is stale")
        return row

    def assert_claim(self, claim):
        with self._write_transaction() as conn:
            self._claim_row(conn, claim)

    def renew_claim(self, claim, *, lease_seconds):
        if lease_seconds <= 0:
            raise ValueError("Lease duration must be positive")
        with self._write_transaction() as conn:
            row = self._claim_row(conn, claim)
            until = max(row["lease_until"], self.clock() + lease_seconds)
            conn.execute(update(outbox).where(outbox.c.id == row["id"]).values(lease_until=until))
            return WorkClaim(row["id"], row["tenant"], row["owner"], row["fence"], until)

    def commit_claim(
        self,
        claim,
        *,
        records: builtins.list[dict],
        checkpoint=None,
        terminal_state=None,
        release_pending=False,
        actor="system",
        dispatches=None,
    ):
        if terminal_state not in (None, "complete", "failed", "cancelled", "uncertain"):
            raise ValueError("Unsupported terminal claim state")
        if release_pending and terminal_state:
            raise ValueError("A claim cannot be terminal and handed off together")
        with self._write_transaction() as conn:
            row = self._claim_row(conn, claim)
            result = []
            for record in records:
                if record.get("tenant", row["tenant"]) != row["tenant"]:
                    raise ConflictError("Claim cannot write another tenant")
                result.append(
                    self._put_record(
                        conn,
                        record["kind"],
                        record["id"],
                        record["payload"],
                        tenant=row["tenant"],
                        expected_revision=record.get("expected_revision"),
                        parents=record.get("parents"),
                        actor=record.get("actor", actor),
                    )
                )
            if checkpoint is not None:
                self._put_record(
                    conn,
                    "work_checkpoint",
                    row["id"],
                    checkpoint,
                    tenant=row["tenant"],
                    actor=actor,
                )
            for dispatch in dispatches or []:
                if dispatch.get("tenant", row["tenant"]) != row["tenant"]:
                    raise ConflictError("Claim cannot dispatch another tenant's work")
                self._enqueue_record(
                    conn,
                    dispatch["id"],
                    row["tenant"],
                    dispatch["kind"],
                    dispatch["payload"],
                )
            # A slow commit may cross expiry after admission; never accept then.
            if row["lease_until"] <= self.clock():
                raise ConflictError("Outbox lease expired during commit")
            if terminal_state:
                conn.execute(
                    update(outbox)
                    .where(outbox.c.id == row["id"])
                    .values(state=terminal_state, lease_until=0)
                )
                self._finish_attempt(conn, row, terminal_state)
            elif release_pending:
                # Accept a phase receipt and make the next phase claimable in
                # the same transaction. A crash cannot leave accepted progress
                # hidden behind an obsolete live owner.
                conn.execute(
                    update(outbox)
                    .where(outbox.c.id == row["id"])
                    .values(state="pending", lease_until=0, available_at=self.clock())
                )
                self._finish_attempt(conn, row, "checkpointed")
            return result

    def _set_claim_limit(self, conn, id, max_attempts):
        old = conn.execute(select(claim_limits).where(claim_limits.c.id == id)).first()
        if old:
            conn.execute(
                update(claim_limits)
                .where(claim_limits.c.id == id)
                .values(max_attempts=max_attempts)
            )
        else:
            conn.execute(insert(claim_limits).values(id=id, max_attempts=max_attempts))

    def _finish_attempt(self, conn, row, outcome):
        # Only the active attempt can transition once to a final outcome.
        conn.execute(
            update(claim_attempts)
            .where(
                claim_attempts.c.id == row["id"],
                claim_attempts.c.fence == row["fence"],
                claim_attempts.c.outcome.is_(None),
            )
            .values(outcome=outcome)
        )

    def claim_history(self, id, *, tenant):
        with self.engine.connect() as conn:
            return [
                dict(row)
                for row in conn.execute(
                    select(claim_attempts)
                    .where(
                        claim_attempts.c.id == id,
                        claim_attempts.c.tenant == tenant,
                    )
                    .order_by(claim_attempts.c.fence)
                ).mappings()
            ]

    def expire_claims(self, *, queue_kind=None, limit=100, max_attempts=5):
        expired, exhausted = [], []
        with self._write_transaction() as conn:
            bound = func.coalesce(
                select(claim_limits.c.max_attempts)
                .where(claim_limits.c.id == outbox.c.id)
                .scalar_subquery(),
                max_attempts,
            )
            query = select(outbox).where(
                or_(
                    (outbox.c.state == "leased") & (outbox.c.lease_until <= self.clock()),
                    (outbox.c.state == "pending") & (outbox.c.attempts >= bound),
                )
            )
            if queue_kind is not None:
                query = query.where(outbox.c.kind == queue_kind)
            rows = (
                conn.execute(
                    query.order_by(outbox.c.lease_until, outbox.c.id)
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                )
                .mappings()
                .all()
            )
            for row in rows:
                bound = conn.execute(
                    select(claim_limits.c.max_attempts).where(claim_limits.c.id == row["id"])
                ).scalar_one_or_none()
                final = row["attempts"] >= (bound if bound is not None else max_attempts)
                state = "failed" if final else "pending"
                conn.execute(
                    update(outbox)
                    .where(outbox.c.id == row["id"])
                    .values(state=state, lease_until=0)
                )
                self._finish_attempt(conn, row, "exhausted" if final else "expired")
                expired.append(row["id"])
                if final:
                    exhausted.append(row["id"])
                    self._record_exhaustion(conn, row)
        return ExpiryReceipt(expired, exhausted)

    def _record_exhaustion(self, conn, row):
        job_id = row["id"]
        record_kind = (
            "release_operation"
            if row["kind"] == "workflow.dispatch"
            and row["payload"].get("workflow_kind") == "release"
            else "job"
        )
        operation_id = row["payload"].get("operation_id")
        if (
            row["kind"].startswith("document.stage.")
            and isinstance(operation_id, str)
            and 0 < len(operation_id) <= 256
        ):
            # Stage claim IDs are independently fenced hashes. The visible job
            # remains the originating operation; attempts/failures retain the
            # exact stage ID below. Never follow arbitrary queue payloads.
            job_id = operation_id
        job = (
            conn.execute(
                select(records)
                .where(
                    records.c.tenant == row["tenant"],
                    records.c.kind == record_kind,
                    records.c.id == job_id,
                )
                .with_for_update()
            )
            .mappings()
            .first()
        )
        if job and job["payload"].get("state") in ("queued", "running"):
            error = (
                {"code": "attempts_exhausted", "message": "Workflow dispatch attempts exhausted"}
                if record_kind == "release_operation"
                else "Execution attempts exhausted"
            )
            payload = {**job["payload"], "state": "failed", "error": error}
            self._put_record(
                conn,
                record_kind,
                job_id,
                payload,
                tenant=row["tenant"],
                expected_revision=job["revision"],
            )
        self._put_record(
            conn,
            "work_failure",
            row["id"],
            {
                "state": "exhausted",
                "kind": row["kind"],
                "attempts": row["attempts"],
                "last_owner": row["owner"],
                "fence": row["fence"],
            },
            tenant=row["tenant"],
        )

    @staticmethod
    def _cursor_signature(key, snapshot_id, after):
        return hmac.new(
            key.encode(), json.dumps([snapshot_id, after]).encode(), hashlib.sha256
        ).hexdigest()

    def acquire_claim(
        self, id, *, tenant, kind, owner, payload=None, lease_seconds=60, max_attempts=5
    ):
        """Claim one known operation without consuming unrelated queue items."""
        if lease_seconds <= 0 or max_attempts < 1:
            raise ValueError("Claim bounds must be positive")
        self.enqueue(id, tenant, kind, payload or {})
        self.expire_claims(queue_kind=kind, max_attempts=max_attempts)
        with self._write_transaction() as conn:
            row = (
                conn.execute(
                    select(outbox)
                    .where(
                        outbox.c.id == id,
                        outbox.c.tenant == tenant,
                        outbox.c.kind == kind,
                    )
                    .with_for_update()
                )
                .mappings()
                .first()
            )
            if (
                not row
                or row["state"] != "pending"
                or row["available_at"] > self.clock()
                or row["attempts"] >= max_attempts
            ):
                return None
            fence, until = row["fence"] + 1, self.clock() + lease_seconds
            conn.execute(
                update(outbox)
                .where(outbox.c.id == id)
                .values(
                    owner=owner,
                    state="leased",
                    fence=fence,
                    attempts=row["attempts"] + 1,
                    lease_until=until,
                )
            )
            conn.execute(
                insert(claim_attempts).values(
                    id=id,
                    tenant=tenant,
                    fence=fence,
                    owner=owner,
                    started_at=self.clock(),
                    lease_until=until,
                )
            )
            self._set_claim_limit(conn, id, max_attempts)
            return WorkClaim(id, tenant, owner, fence, until)

    def scan_records(
        self,
        kind,
        *,
        tenant,
        corpus_id=None,
        graph=None,
        state=None,
        cursor=None,
        limit=100,
        snapshot_ttl=300,
    ) -> Page[dict]:
        """Page immutable SQL membership and payloads, ordered by record ID.

        Current authorization must still be checked by the caller for each page.
        Snapshot acceptance must call assert_snapshot_current to detect stale bases.
        """
        if not 1 <= limit <= 1000 or not 0 < snapshot_ttl <= 3600:
            raise ValueError("Page limit must be 1..1000 and snapshot lifetime 0..3600 seconds")
        if isinstance(state, (list, tuple, set)):
            state = sorted(set(state))
        fingerprint = digest(
            {"tenant": tenant, "kind": kind, "corpus_id": corpus_id, "graph": graph, "state": state}
        )
        after = None
        if cursor:
            try:
                decoded = json.loads(base64.urlsafe_b64decode(cursor.encode()))
                snapshot_id, after = decoded["snapshot_id"], decoded["after"]
                if not isinstance(snapshot_id, str) or not isinstance(after, str):
                    raise ValueError("Invalid cursor values")
            except (ValueError, KeyError, TypeError, UnicodeError) as exc:
                raise ConflictError("Invalid scan cursor") from exc
        else:
            snapshot_id = uuid.uuid4().hex
        with self._write_transaction() as conn:
            if not cursor:
                conn.execute(
                    insert(read_snapshots).values(
                        id=snapshot_id,
                        tenant=tenant,
                        filter_digest=fingerprint,
                        expires_at=self.clock() + snapshot_ttl,
                        cursor_key=uuid.uuid4().hex,
                    )
                )
                query = select(
                    literal(snapshot_id),
                    records.c.tenant,
                    records.c.kind,
                    records.c.id,
                    records.c.revision,
                    records.c.payload,
                    records.c.updated_at,
                ).where(records.c.tenant == tenant, records.c.kind == kind)
                if corpus_id is not None:
                    query = query.where(
                        func.coalesce(records.c.payload["corpus_id"].as_string(), "default")
                        == corpus_id
                    )
                if graph is not None:
                    query = query.where(records.c.payload["graph"].as_string() == graph)
                if state is not None:
                    values = state if isinstance(state, (list, tuple, set)) else [state]
                    query = query.where(
                        func.coalesce(
                            records.c.payload["state"].as_string(),
                            records.c.payload["status"].as_string(),
                        ).in_(values)
                    )
                conn.execute(
                    insert(snapshot_entries).from_select(
                        [
                            "snapshot_id",
                            "tenant",
                            "kind",
                            "id",
                            "revision",
                            "payload",
                            "updated_at",
                        ],
                        query,
                    )
                )
            snapshot = (
                conn.execute(select(read_snapshots).where(read_snapshots.c.id == snapshot_id))
                .mappings()
                .first()
            )
            if not snapshot or snapshot["expires_at"] <= self.clock():
                raise ConflictError("Read snapshot expired; start a new scan")
            if snapshot["tenant"] != tenant or snapshot["filter_digest"] != fingerprint:
                raise ConflictError("Cursor filters or tenant changed")
            if cursor:
                signature = self._cursor_signature(snapshot["cursor_key"], snapshot_id, after)
                if not hmac.compare_digest(str(decoded.get("signature", "")), signature):
                    raise ConflictError("Invalid scan cursor signature")
            scope = snapshot_entries.c.snapshot_id == snapshot_id
            query = select(snapshot_entries).where(scope)
            if after is not None:
                query = query.where(snapshot_entries.c.id > after)
            rows = (
                conn.execute(query.order_by(snapshot_entries.c.id).limit(limit + 1))
                .mappings()
                .all()
            )
            total = conn.execute(
                select(func.count()).select_from(snapshot_entries).where(scope)
            ).scalar_one()
            more = len(rows) > limit
            items = [
                {key: value for key, value in dict(row).items() if key != "snapshot_id"}
                for row in rows[:limit]
            ]
            next_cursor = (
                base64.urlsafe_b64encode(
                    json.dumps(
                        {
                            "snapshot_id": snapshot_id,
                            "after": items[-1]["id"],
                            "signature": self._cursor_signature(
                                snapshot["cursor_key"], snapshot_id, items[-1]["id"]
                            ),
                        }
                    ).encode()
                ).decode()
                if more
                else None
            )
            return Page(items, next_cursor, not more, total=total, snapshot_id=snapshot_id)

    def assert_snapshot_current(self, snapshot_id, *, tenant):
        with self.engine.connect() as conn:
            snapshot = (
                conn.execute(
                    select(read_snapshots).where(
                        read_snapshots.c.id == snapshot_id,
                        read_snapshots.c.tenant == tenant,
                    )
                )
                .mappings()
                .first()
            )
            if not snapshot or snapshot["expires_at"] <= self.clock():
                raise ConflictError("Read snapshot expired")
            joined = snapshot_entries.outerjoin(
                records,
                (
                    (records.c.tenant == snapshot_entries.c.tenant)
                    & (records.c.kind == snapshot_entries.c.kind)
                    & (records.c.id == snapshot_entries.c.id)
                ),
            )
            changed = conn.execute(
                select(snapshot_entries.c.id)
                .select_from(joined)
                .where(
                    snapshot_entries.c.snapshot_id == snapshot_id,
                    or_(records.c.id.is_(None), records.c.revision != snapshot_entries.c.revision),
                )
                .limit(1)
            ).first()
            if changed:
                raise ConflictError("Snapshot dependencies changed; refresh before acceptance")

    def cleanup_snapshots(self, *, limit=100):
        with self._write_transaction() as conn:
            expired = (
                conn.execute(
                    select(read_snapshots.c.id)
                    .where(read_snapshots.c.expires_at <= self.clock())
                    .limit(limit)
                )
                .scalars()
                .all()
            )
            if expired:
                conn.execute(
                    delete(snapshot_entries).where(snapshot_entries.c.snapshot_id.in_(expired))
                )
                conn.execute(delete(read_snapshots).where(read_snapshots.c.id.in_(expired)))
            return len(expired)

    def publish_release(
        self,
        *,
        tenant,
        corpus_id,
        release_id,
        expected_pointer_revision,
        expected_release_revision,
        actor,
        rollback=False,
    ):
        """Publish operational eligibility, active pointer and audit atomically.

        Graph/search/manifest validation happens before this call. The caller pins
        that validated record revision; changing it invalidates the transaction.
        """
        with self._write_transaction() as conn:
            release = (
                conn.execute(
                    select(records)
                    .where(
                        records.c.tenant == tenant,
                        records.c.kind == "release",
                        records.c.id == release_id,
                    )
                    .with_for_update()
                )
                .mappings()
                .first()
            )
            if not release or release["revision"] != expected_release_revision:
                raise ConflictError("Validated release revision changed")
            payload = release["payload"]
            if (
                payload.get("corpus_id", "default") != corpus_id
                or payload.get("state") not in ("ready", "published")
                or not payload.get("validation", {}).get("conforms")
            ):
                raise ConflictError("Only a validated release in this corpus may be published")
            pointer = (
                conn.execute(
                    select(records)
                    .where(
                        records.c.tenant == tenant,
                        records.c.kind == "active_release",
                        records.c.id == corpus_id,
                    )
                    .with_for_update()
                )
                .mappings()
                .first()
            )
            previous = pointer["payload"]["release_id"] if pointer else None
            self._put_record(
                conn,
                "active_release",
                corpus_id,
                {
                    "release_id": release_id,
                    "previous_release_id": previous,
                },
                tenant=tenant,
                expected_revision=expected_pointer_revision,
                parents=[release_id],
                actor=actor,
            )
            publication = {
                "corpus_id": corpus_id,
                "release_id": release_id,
                "manifest": payload.get("manifest"),
                "graph": payload.get("graph"),
                "index": payload.get("index"),
                "pointer_revision": expected_pointer_revision + 1,
                "previous_release_id": previous,
            }
            existing = (
                conn.execute(
                    select(records).where(
                        records.c.tenant == tenant,
                        records.c.kind == "publication",
                        records.c.id == release_id,
                    )
                )
                .mappings()
                .first()
            )
            # First publication is immutable; subsequent activations have audit receipts.
            if not existing:
                self._put_record(
                    conn,
                    "publication",
                    release_id,
                    publication,
                    tenant=tenant,
                    expected_revision=0,
                    actor=actor,
                    parents=[release_id],
                )
            result = self._put_record(
                conn,
                "release",
                release_id,
                {
                    **payload,
                    "state": "published",
                    "published_at": datetime.now(UTC).isoformat(),
                },
                tenant=tenant,
                expected_revision=expected_release_revision,
                actor=actor,
            )
            conn.execute(
                insert(events).values(
                    event_id=uuid.uuid4().hex,
                    tenant=tenant,
                    aggregate_id=release_id,
                    event_type="release.rollback" if rollback else "release.published",
                    actor=actor,
                    created_at=datetime.now(UTC).isoformat(),
                    payload=publication,
                )
            )
            return result
