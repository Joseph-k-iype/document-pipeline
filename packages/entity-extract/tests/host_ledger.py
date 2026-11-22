"""Test-only PostgreSQL host contract for the SDK's optional ledger adapters.

CAS batches and lineage rows are real PostgreSQL transactions. Short-lived
claims model a trusted host's execution fences without an application runtime.
"""

import time
from dataclasses import dataclass

import sqlalchemy as sa
from entity_extract.errors import ConflictError


@dataclass(frozen=True)
class Claim:
    id: str
    tenant: str
    expires_at: float


class HostLedger:
    def __init__(self, url, *, clock=None):
        self.clock = clock or time.time
        self.engine = sa.create_engine(url)
        metadata = sa.MetaData()
        self.records = sa.Table(
            "operational_records",
            metadata,
            sa.Column("tenant", sa.String, primary_key=True),
            sa.Column("kind", sa.String, primary_key=True),
            sa.Column("id", sa.String, primary_key=True),
            sa.Column("revision", sa.Integer, nullable=False),
            sa.Column("payload", sa.JSON, nullable=False),
        )
        self.links = sa.Table(
            "lineage_edges",
            metadata,
            sa.Column("tenant", sa.String, primary_key=True),
            sa.Column("parent", sa.String, primary_key=True),
            sa.Column("child", sa.String, primary_key=True),
        )
        metadata.create_all(self.engine)
        self._claims = {}
        self._queue = []

    def get(self, kind, id, *, tenant):
        with self.engine.connect() as connection:
            row = (
                connection.execute(
                    sa.select(self.records).where(
                        self.records.c.tenant == tenant,
                        self.records.c.kind == kind,
                        self.records.c.id == id,
                    )
                )
                .mappings()
                .first()
            )
            return dict(row) if row else None

    def _put(self, connection, row, tenant):
        from sqlalchemy.dialects.postgresql import insert

        table = self.records
        condition = sa.and_(
            table.c.tenant == tenant, table.c.kind == row["kind"], table.c.id == row["id"]
        )
        previous = connection.execute(
            sa.select(table.c.revision).where(condition)
        ).scalar_one_or_none()
        revision = previous or 0
        if revision != row["expected_revision"]:
            raise ConflictError("Host record revision changed")
        values = dict(
            tenant=tenant,
            kind=row["kind"],
            id=row["id"],
            revision=revision + 1,
            payload=row["payload"],
        )
        if previous is None:
            connection.execute(table.insert().values(**values))
        else:
            connection.execute(table.update().where(condition).values(**values))
        for parent in row.get("parents", ()):
            connection.execute(
                insert(self.links)
                .values(tenant=tenant, parent=parent, child=row["id"])
                .on_conflict_do_nothing()
            )

    def put_records(self, values, *, tenant, actor="system"):
        with self.engine.begin() as connection:
            connection.execute(
                sa.text("SELECT pg_advisory_xact_lock(hashtext(:tenant))"), {"tenant": tenant}
            )
            for row in values:
                self._put(connection, row, tenant)

    def put(self, *, kind, id, tenant, payload, expected_revision, parents=(), actor="system"):
        self.put_records(
            [
                dict(
                    kind=kind,
                    id=id,
                    payload=payload,
                    expected_revision=expected_revision,
                    parents=parents,
                )
            ],
            tenant=tenant,
            actor=actor,
        )

    def acquire_claim(self, id, *, tenant, kind, owner, lease_seconds):
        claim = Claim(id, tenant, self.clock() + lease_seconds)
        self._claims[(tenant, id)] = claim
        return claim

    def assert_claim(self, claim):
        if self._claims.get((claim.tenant, claim.id)) != claim or self.clock() >= claim.expires_at:
            raise ConflictError("Host claim expired")

    def commit_claim(self, claim, *, records, actor):
        self.assert_claim(claim)
        self.put_records(records, tenant=claim.tenant, actor=actor)

    def enqueue(self, id, tenant, kind, payload):
        self._queue.append((id, tenant, kind))

    def claim(self, owner, *, lease_seconds):
        return [
            self.acquire_claim(
                id, tenant=tenant, kind=kind, owner=owner, lease_seconds=lease_seconds
            )
            for id, tenant, kind in self._queue
        ]
