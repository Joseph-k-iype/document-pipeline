"""Versioned additive operational schema upgrades.

Version 2 adds durable execution attempts/limits and pinned read snapshots.
Existing outbox rows and records retain their identities, leases and revisions.
Historical attempts before upgrade are unavailable and are not reconstructed.
Version 3 adds durable queue/tenant admission turns and a queue lookup index.
Admission metadata is initialized lazily without changing existing work leases.
Version 4 adds reusable, fenced fleet provider-capacity slots. No legacy claim
identities, authorization epochs or accepted outputs are rewritten.
Downgrading requires draining newer workers; do not delete accepted checkpoints or
publication records as part of a binary rollback.
"""

from datetime import UTC, datetime

from sqlalchemy import Column, Integer, MetaData, String, Table, insert, select, text
from sqlalchemy.schema import CreateIndex

_versions = MetaData()
schema_versions = Table(
    "operational_schema_versions",
    _versions,
    Column("version", Integer, primary_key=True),
    Column("applied_at", String(64), nullable=False),
)
CURRENT_SCHEMA_VERSION = 4


def upgrade(engine, operational_metadata):
    if engine.dialect.name != "postgresql":
        raise ValueError("Operational migrations require PostgreSQL")
    # Serialize schema discovery/creation when multiple workers start together.
    with engine.connect() as conn:
        conn.begin()
        conn.execute(text("SELECT pg_advisory_xact_lock(6843600277493632)"))
        try:
            # create_all adds missing tables, never rewrites legacy JSON/outbox rows.
            operational_metadata.create_all(conn)
            from monitoring_audit.postgres import PostgresAuditSink

            PostgresAuditSink(engine=engine, tenant_id="schema").initialize_in_transaction(conn)
            _versions.create_all(conn)
            # create_all does not add indexes to preexisting tables.
            # PostgreSQL IF NOT EXISTS preserves additive upgrades.
            for name in ("operational_records", "outbox", "read_snapshots", "queue_admissions"):
                for index in operational_metadata.tables[name].indexes:
                    conn.execute(CreateIndex(index, if_not_exists=True))
            version = conn.execute(
                select(schema_versions.c.version).where(
                    schema_versions.c.version == CURRENT_SCHEMA_VERSION
                )
            ).first()
            if not version:
                conn.execute(
                    insert(schema_versions).values(
                        version=CURRENT_SCHEMA_VERSION,
                        applied_at=datetime.now(UTC).isoformat(),
                    )
                )
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
