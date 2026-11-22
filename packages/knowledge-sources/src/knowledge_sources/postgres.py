"""Explicit PostgreSQL metadata; source transactions serialize only metadata I/O."""

from __future__ import annotations

import hashlib
import time
from contextlib import contextmanager

from .stores import _Store


class PostgresTransaction:
    def __init__(self, connection, table, tenant, source):
        self.connection, self.table = connection, table
        self.tenant, self.source = tenant, source

    def _where(self, kind):
        return (
            self.table.c.tenant_id == self.tenant,
            self.table.c.source_id == self.source,
            self.table.c.kind == kind,
        )

    def get(self, kind, key):
        from sqlalchemy import select

        return self.connection.execute(
            select(self.table.c.payload).where(*self._where(kind), self.table.c.key == key)
        ).scalar_one_or_none()

    def put(self, kind, key, value):
        import json

        from sqlalchemy.dialects.postgresql import insert

        json.dumps(value, allow_nan=False)
        if len(key.encode()) > 1500:
            raise ValueError("Metadata key exceeds supported 1500-byte index budget")
        self.connection.execute(
            insert(self.table)
            .values(tenant_id=self.tenant, source_id=self.source, kind=kind, key=key, payload=value)
            .on_conflict_do_update(
                index_elements=["tenant_id", "source_id", "kind", "key"], set_={"payload": value}
            )
        )

    def delete(self, kind, key):
        from sqlalchemy import delete

        self.connection.execute(
            delete(self.table).where(*self._where(kind), self.table.c.key == key)
        )

    def page(self, kind, *, after="", limit=100):
        from sqlalchemy import select

        if not 1 <= limit <= 10000:
            raise ValueError("Page limit must be between 1 and 10000")
        return [
            tuple(row)
            for row in self.connection.execute(
                select(self.table.c.key, self.table.c.payload)
                .where(*self._where(kind), self.table.c.key > after)
                .order_by(self.table.c.key)
                .limit(limit)
            )
        ]


class PostgresSyncStore(_Store):
    durable = True

    def __init__(self, engine, *, clock=time.time):
        super().__init__(clock=clock)
        if engine.dialect.name != "postgresql":
            raise ValueError("Source state requires PostgreSQL")
        from sqlalchemy import Column, MetaData, Table, Text
        from sqlalchemy.dialects.postgresql import JSONB

        self.engine = engine
        self.metadata = MetaData()
        self.table = Table(
            "ks_records",
            self.metadata,
            Column("tenant_id", Text, primary_key=True),
            Column("source_id", Text, primary_key=True),
            Column("kind", Text, primary_key=True),
            Column("key", Text, primary_key=True),
            Column("payload", JSONB, nullable=False),
        )

    def initialize(self):
        self.metadata.create_all(self.engine)

    @contextmanager
    def transaction(self, tenant, source):
        from sqlalchemy import text

        if not tenant or not source:
            raise ValueError("Tenant and source scope required")
        lock = int.from_bytes(
            hashlib.sha256(f"ks:{tenant}:{source}".encode()).digest()[:8], "big", signed=True
        )
        with self.engine.begin() as connection:
            connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock})
            yield PostgresTransaction(connection, self.table, tenant, source)


class LedgerSyncStore(PostgresSyncStore):
    """Use the host ledger's engine, never a second database or workflow authority.

    Source metadata has its own normalized table in that operational database;
    graph assertions and processing acceptance remain with their existing owners.
    """

    def __init__(self, ledger, *, clock=time.time):
        self.ledger = ledger
        super().__init__(ledger.engine, clock=clock)
