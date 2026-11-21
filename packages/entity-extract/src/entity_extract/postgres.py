"""Optional PostgreSQL metadata snapshots; migrations are explicit."""

import json

from .errors import ConflictError
from .metadata import MetadataBundle
from .storage import MemoryMetadataStore, identity, revision


class PostgresMetadataStore(MemoryMetadataStore):
    def __init__(self, *, engine, tenant_id, authorize=None):
        super().__init__(tenant_id=tenant_id, authorize=authorize)
        import sqlalchemy as sa

        self.engine, self.sa = engine, sa
        self.durable = engine.dialect.name == "postgresql"
        md = sa.MetaData()
        self.records = sa.Table(
            "entity_extract_metadata",
            md,
            sa.Column("tenant", sa.String(256), primary_key=True),
            sa.Column("id", sa.String(512), primary_key=True),
            sa.Column("logical_id", sa.String(512), nullable=False),
            sa.Column("revision", sa.Integer, nullable=False),
            sa.Column("record_type", sa.String(64), nullable=False),
            sa.Column("payload", sa.Text, nullable=False),
            sa.UniqueConstraint("tenant", "logical_id", "revision"),
        )
        self.heads = sa.Table(
            "entity_extract_metadata_heads",
            md,
            sa.Column("tenant", sa.String(256), primary_key=True),
            sa.Column("logical_id", sa.String(512), primary_key=True),
            sa.Column("revision", sa.Integer, nullable=False),
        )
        self.schema = md

    def initialize(self):
        with self.engine.begin() as conn:
            self.schema.create_all(conn)

    @staticmethod
    def _decode(value):
        return MetadataBundle.model_validate({"records": [json.loads(value)]}).records[0]

    def put(self, record, *, expected_revision):
        from sqlalchemy.exc import IntegrityError

        record = MetadataBundle.model_validate(
            {"records": [record.model_dump(mode="json")]}
        ).records[0]
        self._check("write", record)
        sa = self.sa
        t = self.records
        h = self.heads
        try:
            with self.engine.begin() as conn:
                old = conn.execute(
                    sa.select(t.c.payload).where(t.c.tenant == self.tenant_id, t.c.id == record.id)
                ).scalar_one_or_none()
                if old:
                    if self._decode(old) != record:
                        raise ConflictError("Immutable metadata identity conflicts")
                    return record
                logical = identity(record)
                if revision(record) != expected_revision + 1:
                    raise ConflictError("Invalid snapshot revision")
                if expected_revision == 0:
                    conn.execute(
                        h.insert().values(tenant=self.tenant_id, logical_id=logical, revision=1)
                    )
                else:
                    prior = conn.execute(
                        sa.select(t.c.id, t.c.record_type).where(
                            t.c.tenant == self.tenant_id,
                            t.c.logical_id == logical,
                            t.c.revision == expected_revision,
                        )
                    ).first()
                    if (
                        prior is None
                        or getattr(record, "previous_id", None) != prior.id
                        or record.record_type != prior.record_type
                    ):
                        raise ConflictError("Metadata predecessor differs")
                    changed = conn.execute(
                        h.update()
                        .where(
                            h.c.tenant == self.tenant_id,
                            h.c.logical_id == logical,
                            h.c.revision == expected_revision,
                        )
                        .values(revision=expected_revision + 1)
                    )
                    if changed.rowcount != 1:
                        raise ConflictError("Metadata revision changed")
                conn.execute(
                    t.insert().values(
                        tenant=self.tenant_id,
                        id=record.id,
                        logical_id=logical,
                        revision=revision(record),
                        record_type=record.record_type,
                        payload=record.model_dump_json(),
                    )
                )
        except IntegrityError as exc:
            raise ConflictError("Concurrent metadata write conflicts") from exc
        return record

    def get(self, logical_id, *, revision=None):
        self._check("read")
        t = self.records
        sa = self.sa
        statement = sa.select(t.c.payload).where(
            t.c.tenant == self.tenant_id, t.c.logical_id == logical_id
        )
        if revision is not None:
            statement = statement.where(t.c.revision == revision)
        with self.engine.connect() as conn:
            raw = conn.execute(
                statement.order_by(t.c.revision.desc()).limit(1)
            ).scalar_one_or_none()
        record = self._decode(raw) if raw else None
        if record:
            self._check("read", record)
        return record

    def history(self, logical_id):
        self._check("read")
        t = self.records
        with self.engine.connect() as conn:
            rows = (
                conn.execute(
                    self.sa.select(t.c.payload)
                    .where(t.c.tenant == self.tenant_id, t.c.logical_id == logical_id)
                    .order_by(t.c.revision)
                )
                .scalars()
                .all()
            )
        records = [self._decode(r) for r in rows]
        for record in records:
            self._check("read", record)
        return records

    def query(self, *, record_type=None, limit=100, offset=0):
        self._check("read")
        if not 1 <= limit <= 1000 or offset < 0:
            raise ValueError("Invalid pagination")
        t, h = self.records, self.heads
        q = (
            self.sa.select(t.c.payload)
            .join(
                h,
                (t.c.tenant == h.c.tenant)
                & (t.c.logical_id == h.c.logical_id)
                & (t.c.revision == h.c.revision),
            )
            .where(t.c.tenant == self.tenant_id)
        )
        if record_type:
            q = q.where(t.c.record_type == record_type)
        with self.engine.connect() as conn:
            rows = conn.execute(q.order_by(t.c.id).offset(offset).limit(limit)).scalars().all()
        records = [self._decode(r) for r in rows]
        for record in records:
            self._check("read", record)
        return records
