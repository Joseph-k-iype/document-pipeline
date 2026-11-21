"""Optional, tenant-bound append-only audit storage on PostgreSQL.

Construction performs no DDL. Call ``initialize`` as an explicit migration step.
SQLAlchemy is imported lazily, so importing the core SDK needs no database extras.
The host must supply its authenticated tenant and authorize protected metadata.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from functools import lru_cache
from typing import Any

from .errors import AuditPersistenceError, CapabilityUnavailableError, GovernanceError
from .provenance import ProvenanceBundle


@lru_cache(maxsize=1)
def _record_adapter():
    from pydantic import TypeAdapter

    from .provenance import Record

    return TypeAdapter(Record)


def _canonical(value: Any) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


class PostgresAuditSink:
    """A transactional audit sink scoped to a host-authenticated tenant.

    ``authorize(tenant_id, action, subject_id)`` must return true to expose source
    metadata. The callback is application policy, not caller-supplied provenance.
    Pass a PostgreSQL SQLAlchemy engine or a ``postgresql+psycopg://`` db_url.
    Credentials remain in the engine and never enter an audit record.
    """

    SCHEMA_VERSION = 1

    def __init__(
        self,
        db_url: str | None = None,
        *,
        engine: Any = None,
        tenant_id: str,
        authorize: Callable[[str, str, str | None], bool] | None = None,
    ) -> None:
        if not tenant_id or len(tenant_id) > 256:
            raise ValueError("a trusted tenant_id is required")
        if (db_url is None) == (engine is None):
            raise ValueError("provide exactly one db_url or engine")
        try:
            import sqlalchemy as sa
        except ImportError as exc:
            raise CapabilityUnavailableError(
                "install chunk-embed[postgres] for PostgreSQL audit"
            ) from exc
        if engine is None:
            if db_url is None or not db_url.startswith(("postgresql://", "postgresql+psycopg://")):
                raise ValueError("db_url must select PostgreSQL")
            try:
                engine = sa.create_engine(
                    db_url.replace("postgresql://", "postgresql+psycopg://", 1)
                )
            except ImportError as exc:
                raise CapabilityUnavailableError(
                    "install chunk-embed[postgres] for PostgreSQL audit"
                ) from exc
        if engine.dialect.name != "postgresql":
            raise ValueError("audit storage requires PostgreSQL")
        self.engine = engine
        self.tenant_id = tenant_id
        self.authorize = authorize
        self.durable = engine.dialect.name == "postgresql"
        self._sa = sa
        from monitoring_audit.integration import legacy_identity
        from monitoring_audit.postgres import PostgresAuditSink as NeutralAuditSink

        self._monitoring_sink = NeutralAuditSink(
            engine=engine, tenant_id=legacy_identity(tenant_id)
        )
        metadata = sa.MetaData()
        self._metadata = metadata
        text = sa.Text
        self._versions = sa.Table(
            "chunk_embed_schema_versions",
            metadata,
            sa.Column("version", sa.Integer, primary_key=True),
        )
        self._runs = sa.Table(
            "chunk_embed_runs",
            metadata,
            sa.Column("tenant_id", sa.String(256), primary_key=True),
            sa.Column("run_id", sa.String(512), primary_key=True),
            sa.Column("status", sa.String(32), nullable=False),
            sa.Column("identity_digest", sa.String(64), nullable=False),
            sa.Column("terminal_digest", sa.String(64)),
        )
        self._events = sa.Table(
            "chunk_embed_events",
            metadata,
            sa.Column("tenant_id", sa.String(256), primary_key=True),
            sa.Column("id", sa.String(512), primary_key=True),
            sa.Column("run_id", sa.String(512), nullable=False, index=True),
            sa.Column("event_type", sa.String(128), nullable=False),
            sa.Column("subject_id", sa.String(512), index=True),
            sa.Column("occurred_at", sa.String(64), nullable=False),
            sa.Column("digest", sa.String(64), nullable=False),
            sa.Column("payload", text, nullable=False),
        )
        self._records = sa.Table(
            "chunk_embed_records",
            metadata,
            sa.Column("tenant_id", sa.String(256), primary_key=True),
            sa.Column("id", sa.String(512), primary_key=True),
            sa.Column("record_type", sa.String(64), nullable=False),
            sa.Column("digest", sa.String(64), nullable=False),
            sa.Column("payload", text, nullable=False),
        )
        self._edges = sa.Table(
            "chunk_embed_edges",
            metadata,
            sa.Column("tenant_id", sa.String(256), primary_key=True),
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("parent_id", sa.String(512), nullable=False, index=True),
            sa.Column("child_id", sa.String(512), nullable=False, index=True),
            sa.Column("relation", sa.String(128), nullable=False),
            sa.Column("digest", sa.String(64), nullable=False),
            sa.Column("payload", text, nullable=False),
        )
        self._manifests = sa.Table(
            "chunk_embed_manifests",
            metadata,
            sa.Column("tenant_id", sa.String(256), primary_key=True),
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("run_id", sa.String(512), nullable=False, index=True),
            sa.Column("digest", sa.String(64), nullable=False),
            sa.Column("payload", text, nullable=False),
        )

    def initialize(self) -> None:
        """Apply the additive v1 schema migration explicitly, without erasing data."""
        sa = self._sa
        with self.engine.begin() as connection:
            if sa.inspect(connection).has_table(self._versions.name):
                versions = set(connection.execute(sa.select(self._versions.c.version)).scalars())
                if versions - {self.SCHEMA_VERSION}:
                    raise AuditPersistenceError("unsupported audit schema version", stage="audit")
            self._metadata.create_all(connection)
            self._monitoring_sink.initialize_in_transaction(connection)
            exists = connection.execute(sa.select(self._versions.c.version)).scalar_one_or_none()
            if exists is None:
                connection.execute(self._versions.insert().values(version=self.SCHEMA_VERSION))

    def _where(self, table: Any, identifier: str):
        return (table.c.tenant_id == self.tenant_id) & (table.c.id == identifier)

    def _immutable_rows(self, connection: Any, table: Any, rows: list[dict]) -> None:
        from monitoring_audit.persistence import accept_immutable

        accept_immutable(
            connection,
            table,
            rows,
            keys=("tenant_id", "id"),
            compare=("digest",),
            conflict=lambda: AuditPersistenceError(
                "immutable audit identifier has conflicting payload", stage="audit"
            ),
        )

    def _row(self, identifier: str, payload: dict, **columns: Any) -> dict:
        return dict(
            tenant_id=self.tenant_id,
            id=identifier,
            digest=_digest(payload),
            payload=_canonical(payload),
            **columns,
        )

    def _insert_ignore(self, table: Any):
        from sqlalchemy.dialects.postgresql import insert

        return insert(table).on_conflict_do_nothing()

    def append(self, bundle: ProvenanceBundle) -> None:
        """Atomically append a snapshot. Identical stable IDs are safe to retry."""
        if bundle.context.tenant_id != self.tenant_id:
            raise GovernanceError(
                "audit tenant does not match authenticated tenant", stage="audit", provenance=bundle
            )
        # Validate copies too: callers must not bypass contracts with model_copy.
        bundle = ProvenanceBundle.model_validate(bundle.model_dump())
        if bundle.schema_version in {"1.1", "1.2"} and bundle.status != "running":
            from .lineage import validate_lineage

            validate_lineage(bundle)
        if any(
            getattr(record, "tenant_id", self.tenant_id) not in (None, self.tenant_id)
            for record in bundle.records
        ):
            raise GovernanceError(
                "source metadata crosses tenant boundary", stage="audit", provenance=bundle
            )
        manifest = {
            "schema_version": bundle.schema_version,
            "context": bundle.context.model_dump(mode="json"),
            "manifest_id": bundle.manifest_id,
            "parent_manifest_id": bundle.parent_manifest_id,
            "config_digest": bundle.config_digest,
            "status": bundle.status,
            "completeness": bundle.completeness,
            "missing_source_ids": list(bundle.missing_source_ids),
            "durability": bundle.durability,
            "output_ids": list(bundle.output_ids),
            "record_ids": [r.id for r in bundle.records],
            "event_ids": [e.id for e in bundle.events],
            "edge_ids": [_digest(e.model_dump(mode="json")) for e in bundle.edges],
        }
        manifest_id = _digest(manifest)
        identity_digest = _digest(
            {
                key: getattr(bundle.context, key)
                for key in (
                    "ingestion_id",
                    "run_id",
                    "tenant_id",
                    "actor_id",
                    "actor_ref",
                    "workspace_id",
                    "corpus_id",
                )
            }
        )
        sa = self._sa
        run_where = (self._runs.c.tenant_id == self.tenant_id) & (
            self._runs.c.run_id == bundle.context.run_id
        )
        try:
            with self.engine.begin() as connection:
                from monitoring_audit.integration import provenance_records

                self._monitoring_sink.append_in_transaction(
                    connection, list(provenance_records(bundle))
                )
                # Historical lineage is reusable only if its exact event was
                # previously accepted under this authenticated tenant. A claimed
                # foreign run ID alone never grants authority to import an event.
                from monitoring_audit.persistence import require_existing

                require_existing(
                    connection,
                    self._events,
                    [
                        self._row(event.id, event.model_dump(mode="json"))
                        for event in bundle.events
                        if event.run_id != bundle.context.run_id
                    ],
                    keys=("tenant_id", "id"),
                    compare=("digest",),
                    conflict=lambda: GovernanceError(
                        "cross-run events require identical persisted tenant evidence",
                        stage="audit",
                        provenance=bundle,
                    ),
                )
                row = (
                    connection.execute(sa.select(self._runs).where(run_where).with_for_update())
                    .mappings()
                    .first()
                )
                if row is None:
                    connection.execute(
                        self._insert_ignore(self._runs).values(
                            tenant_id=self.tenant_id,
                            run_id=bundle.context.run_id,
                            status="running",
                            identity_digest=identity_digest,
                        )
                    )
                    row = (
                        connection.execute(sa.select(self._runs).where(run_where).with_for_update())
                        .mappings()
                        .one()
                    )
                if row["identity_digest"] != identity_digest:
                    raise AuditPersistenceError(
                        "run execution identity cannot change", stage="audit"
                    )
                if row["status"] != "running" and row["terminal_digest"] != manifest_id:
                    raise AuditPersistenceError(
                        "terminal audit run cannot be changed or reopened", stage="audit"
                    )
                self._immutable_rows(
                    connection,
                    self._records,
                    [
                        self._row(
                            record.id,
                            record.model_dump(mode="json"),
                            record_type=record.record_type,
                        )
                        for record in bundle.records
                    ],
                )
                self._immutable_rows(
                    connection,
                    self._events,
                    [
                        self._row(
                            event.id,
                            event.model_dump(mode="json"),
                            run_id=event.run_id,
                            event_type=event.event_type,
                            subject_id=event.subject_id,
                            occurred_at=event.occurred_at.isoformat(),
                        )
                        for event in bundle.events
                    ],
                )
                self._immutable_rows(
                    connection,
                    self._edges,
                    [
                        self._row(
                            _digest(edge.model_dump(mode="json")),
                            edge.model_dump(mode="json"),
                            parent_id=edge.parent_id,
                            child_id=edge.child_id,
                            relation=edge.relation,
                        )
                        for edge in bundle.edges
                    ],
                )
                self._immutable_rows(
                    connection,
                    self._manifests,
                    [self._row(manifest_id, manifest, run_id=bundle.context.run_id)],
                )
                terminal_digest = manifest_id if bundle.status != "running" else None
                if row["status"] != bundle.status or row["terminal_digest"] != terminal_digest:
                    connection.execute(
                        self._runs.update()
                        .where(run_where)
                        .values(
                            status=bundle.status,
                            terminal_digest=terminal_digest,
                        )
                    )
        except GovernanceError:
            raise
        except AuditPersistenceError as exc:
            exc.provenance = bundle
            raise
        except Exception as exc:
            # Database exception strings may contain URLs/credentials/parameters.
            raise AuditPersistenceError(
                "audit transaction failed", stage="audit", provenance=bundle
            ) from exc

    def _metadata_visible(self, row) -> bool:
        from .provenance import RelatedMetadataRecord
        from .related import references

        authorize = self.authorize
        if authorize is None or not authorize(self.tenant_id, "read_source_metadata", row["id"]):
            return False
        record = _record_adapter().validate_json(row["payload"])
        if isinstance(record, RelatedMetadataRecord):
            neighbors = {reference.node_id for reference in references(record)}
            neighbors.update(
                identity
                for identity in (
                    record.supersedes_id,
                    record.parent_id,
                    record.run_id,
                    record.operation_id,
                    record.attempt_id,
                )
                if identity
            )
            if not all(
                authorize(self.tenant_id, "read_lineage", identity) for identity in neighbors
            ):
                return False
        return True

    def _protected(self, include_source_metadata: bool, subject_id: str | None) -> None:
        if include_source_metadata and (
            self.authorize is None
            or not self.authorize(self.tenant_id, "read_source_metadata", subject_id)
        ):
            raise GovernanceError(
                "host authorization is required for source metadata", stage="audit"
            )

    @staticmethod
    def _pagination(offset: int, limit: int) -> None:
        if offset < 0 or not 1 <= limit <= 1000:
            raise ValueError("offset must be nonnegative and limit must be between 1 and 1000")

    def history(
        self,
        *,
        run_id: str | None = None,
        subject_id: str | None = None,
        event_type: str | None = None,
        offset: int = 0,
        limit: int = 100,
        include_source_metadata: bool = False,
    ) -> list[dict]:
        self._pagination(offset, limit)
        from monitoring_audit import AuditContext, AuditRecord
        from monitoring_audit.integration import legacy_identity

        def access(outcome):
            return AuditRecord(
                event_name="audit.history",
                action="read",
                target_type="legacy_audit_history",
                outcome=outcome,
                context=AuditContext(
                    tenant_id=legacy_identity(self.tenant_id), emitter="chunk-embed"
                ),
            )

        try:
            authorized = (
                self.authorize is not None
                and self.authorize(self.tenant_id, "read_audit", subject_id) is True
            )
            if include_source_metadata:
                authorized = (
                    authorized
                    and self.authorize is not None
                    and self.authorize(self.tenant_id, "read_source_metadata", subject_id) is True
                )
        except Exception:
            authorized = False
        if not authorized:
            self._monitoring_sink.append([access("denied")])
            raise GovernanceError("host authorization is required for audit history", stage="audit")
        sa = self._sa
        query = sa.select(self._events.c.payload).where(self._events.c.tenant_id == self.tenant_id)
        if run_id is not None:
            query = query.where(self._events.c.run_id == run_id)
        if subject_id is not None:
            query = query.where(self._events.c.subject_id == subject_id)
        if event_type is not None:
            query = query.where(self._events.c.event_type == event_type)
        query = (
            query.order_by(self._events.c.occurred_at, self._events.c.id)
            .offset(offset)
            .limit(limit)
        )
        with self.engine.begin() as connection:
            rows = [json.loads(payload) for payload in connection.execute(query).scalars()]
            self._monitoring_sink.append_in_transaction(connection, [access("success")])
            return rows

    def lineage(
        self,
        subject_id: str,
        *,
        offset: int = 0,
        limit: int = 100,
        include_source_metadata: bool = False,
    ) -> dict:
        """Return one paginated hop. Every query includes the trusted tenant."""
        self._pagination(offset, limit)
        if self.authorize is None or not self.authorize(self.tenant_id, "read_lineage", subject_id):
            raise GovernanceError(
                "host authorization is required for lineage queries", stage="audit"
            )
        self._protected(include_source_metadata, subject_id)
        sa = self._sa
        query = (
            sa.select(self._edges.c.payload)
            .where(
                (self._edges.c.tenant_id == self.tenant_id)
                & (
                    (self._edges.c.parent_id == subject_id) | (self._edges.c.child_id == subject_id)
                ),
            )
            .order_by(self._edges.c.id)
            .offset(offset)
            .limit(limit)
        )
        with self.engine.connect() as connection:
            candidate_edges = [json.loads(value) for value in connection.execute(query).scalars()]
            edges = [
                edge
                for edge in candidate_edges
                if all(
                    self.authorize(self.tenant_id, "read_lineage", edge[key])
                    for key in ("parent_id", "child_id")
                )
            ]
            ids = {subject_id} | {e["parent_id"] for e in edges} | {e["child_id"] for e in edges}
            records = connection.execute(
                sa.select(self._records)
                .where(
                    (self._records.c.tenant_id == self.tenant_id) & self._records.c.id.in_(ids),
                )
                .order_by(self._records.c.id)
                .limit(limit)
            ).mappings()
            metadata = [
                json.loads(row["payload"])
                if include_source_metadata and self._metadata_visible(row)
                else {"id": row["id"], "record_type": row["record_type"]}
                for row in records
            ]
        return {
            "subject_id": subject_id,
            "edges": edges,
            "records": metadata,
            "events": [
                event
                for event in self.history(subject_id=subject_id, offset=offset, limit=limit)
                if self.authorize(self.tenant_id, "read_lineage", event["id"])
            ],
            "authorization_limited": len(edges) != len(candidate_edges),
        }

    def traverse(
        self,
        subject_id: str,
        *,
        direction: str = "upstream",
        max_depth: int = 8,
        max_nodes: int = 1000,
        include_source_metadata: bool = False,
    ) -> dict:
        """Bounded tenant-local traversal; denied neighbors are never expanded."""
        from collections import deque

        if (
            direction not in {"upstream", "downstream", "both"}
            or not 0 <= max_depth <= 32
            or not 1 <= max_nodes <= 1000
        ):
            raise ValueError("invalid traversal bounds")
        self._protected(include_source_metadata, subject_id)
        pending = deque([(subject_id, 0)])
        if self.authorize is None or not self.authorize(self.tenant_id, "read_lineage", subject_id):
            raise GovernanceError(
                "host authorization is required for lineage traversal", stage="audit"
            )
        seen, records, edges = {subject_id}, {}, {}
        truncated, authorization_limited = False, False
        while pending:
            node, depth = pending.popleft()
            if not self.authorize(self.tenant_id, "read_lineage", node):
                authorization_limited = True
                continue
            page = self.lineage(node, limit=1000, include_source_metadata=include_source_metadata)
            authorization_limited = authorization_limited or page["authorization_limited"]
            for record in page["records"]:
                if record["id"] == node or record["id"] in seen:
                    records[record["id"]] = record
            if len(page["edges"]) == 1000:
                truncated = True
            for edge in page["edges"]:
                neighbor = None
                if direction in {"upstream", "both"} and edge["child_id"] == node:
                    neighbor = edge["parent_id"]
                elif direction in {"downstream", "both"} and edge["parent_id"] == node:
                    neighbor = edge["child_id"]
                if neighbor is None:
                    continue
                if neighbor not in seen:
                    if depth >= max_depth or len(seen) >= max_nodes:
                        truncated = True
                        continue
                    if not self.authorize(self.tenant_id, "read_lineage", neighbor):
                        authorization_limited = True
                        continue
                    else:
                        seen.add(neighbor)
                        pending.append((neighbor, depth + 1))
                key = (edge["parent_id"], edge["child_id"], edge["relation"])
                edges[key] = edge
        return {
            "subject_id": subject_id,
            "direction": direction,
            "node_ids": sorted(seen),
            "records": list(records.values()),
            "edges": list(edges.values()),
            "truncated": truncated,
            "authorization_limited": authorization_limited,
        }


PostgresProvenanceSink = PostgresAuditSink
