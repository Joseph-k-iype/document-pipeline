"""Explicit PostgreSQL snapshots and indexed lineage in one transaction."""

import hashlib
import json

from .errors import ConflictError
from .metadata import MetadataBundle
from .references import links
from .storage import MemoryMetadataStore, identity, revision


class PostgresMetadataStore(MemoryMetadataStore):
    def __init__(self, *, engine, tenant_id, authorize=None):
        super().__init__(tenant_id=tenant_id, authorize=authorize)
        import sqlalchemy as sa

        if engine.dialect.name != "postgresql":
            raise ValueError("Metadata persistence requires PostgreSQL")
        self.engine, self.sa, self.durable = engine, sa, True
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
        self.links = sa.Table(
            "entity_extract_metadata_links",
            md,
            sa.Column("tenant", sa.String(256), primary_key=True),
            sa.Column("parent", sa.String(512), primary_key=True),
            sa.Column("child", sa.String(512), primary_key=True),
        )
        sa.Index("ix_entity_extract_metadata_links_child", self.links.c.tenant, self.links.c.child)
        sa.Index(
            "ix_entity_extract_metadata_type_id",
            self.records.c.tenant,
            self.records.c.record_type,
            self.records.c.id,
        )
        self.schema = md

    def initialize(self):
        """Explicit schema creation and field-reference backfill for old snapshots.

        Previously discarded bundle-only edges cannot be reconstructed. Hosts may
        replay those bundles idempotently to install their explicit links.
        """
        from monitoring_audit.persistence import accept_immutable

        with self.engine.begin() as conn:
            self.schema.create_all(conn)
            for table in self.schema.tables.values():
                for index in table.indexes:
                    index.create(conn, checkfirst=True)
            for partition in conn.execute(
                self.sa.select(self.records.c.payload).where(
                    self.records.c.tenant == self.tenant_id
                )
            ).partitions(500):
                bundle = MetadataBundle(records=tuple(self._decode(row[0]) for row in partition))
                accept_immutable(
                    conn,
                    self.links,
                    self._link_rows(bundle),
                    keys=("tenant", "parent", "child"),
                    compare=(),
                    conflict=lambda: ConflictError("Metadata link conflicts"),
                )

    @staticmethod
    def _decode(value):
        return MetadataBundle.model_validate({"records": [json.loads(value)]}).records[0]

    def _link_rows(self, bundle):
        return [
            dict(tenant=self.tenant_id, parent=parent, child=child)
            for parent, child in links(bundle)
        ]

    def put_bundle(self, bundle, *, expected_revisions=None):
        from monitoring_audit.persistence import accept_immutable, batches, read_rows
        from sqlalchemy.exc import IntegrityError

        value = self._prepare(bundle)
        sa, t, h = self.sa, self.records, self.heads
        record_rows = [
            dict(
                tenant=self.tenant_id,
                id=r.id,
                logical_id=identity(r),
                revision=revision(r),
                record_type=r.record_type,
                payload=json.dumps(
                    r.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
                ),
            )
            for r in value.records
        ]
        head_rows = [
            dict(tenant=self.tenant_id, logical_id=key)
            for key in sorted({identity(r) for r in value.records})
        ]
        try:
            with self.engine.begin() as conn:
                # Serialize intersecting logical histories across fresh clients.
                # Sorted keys avoid lock-order inversions across multi-record bundles.
                for row in head_rows:
                    framed = json.dumps(
                        ["entity-extract-metadata", self.tenant_id, row["logical_id"]]
                    )
                    lock = int.from_bytes(
                        hashlib.sha256(framed.encode()).digest()[:8], "big", signed=True
                    )
                    conn.execute(sa.text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock})
                existing = {}
                for page in batches(conn, t, record_rows):
                    existing.update(read_rows(conn, t, page, ("tenant", "id"), ("payload",)))
                heads = {}
                for page in batches(conn, h, head_rows):
                    heads.update(read_rows(conn, h, page, ("tenant", "logical_id"), ("revision",)))
                current = {}
                for page in batches(conn, h, head_rows):
                    keys = [row["logical_id"] for row in page]
                    query = (
                        sa.select(t.c.payload)
                        .join(
                            h,
                            (t.c.tenant == h.c.tenant)
                            & (t.c.logical_id == h.c.logical_id)
                            & (t.c.revision == h.c.revision),
                        )
                        .where(t.c.tenant == self.tenant_id, t.c.logical_id.in_(keys))
                    )
                    for raw in conn.execute(query).scalars():
                        record = self._decode(raw)
                        current[identity(record)] = record
                advanced = set()
                for record in value.records:
                    old = existing.get((self.tenant_id, record.id))
                    if old:
                        if self._decode(old["payload"]) != record:
                            raise ConflictError("Immutable metadata ID conflicts")
                        continue
                    logical = identity(record)
                    previous = current.get(logical)
                    observed = revision(previous) if previous else 0
                    expected = (
                        observed
                        if logical in advanced
                        else self._expected(record, expected_revisions)
                    )
                    if observed != expected or revision(record) != expected + 1:
                        raise ConflictError("Metadata revision changed")
                    if previous and (
                        getattr(record, "previous_id", None) != previous.id
                        or record.record_type != previous.record_type
                    ):
                        raise ConflictError("Metadata predecessor differs")
                    current[logical] = record
                    advanced.add(logical)
                accept_immutable(
                    conn,
                    t,
                    [row for row in record_rows if (self.tenant_id, row["id"]) not in existing],
                    keys=("tenant", "id"),
                    compare=("logical_id", "revision", "record_type", "payload"),
                    conflict=lambda: ConflictError("Immutable metadata ID conflicts"),
                )
                for logical in sorted(advanced):
                    prior = heads.get((self.tenant_id, logical))
                    if prior is None:
                        conn.execute(
                            h.insert().values(
                                tenant=self.tenant_id,
                                logical_id=logical,
                                revision=revision(current[logical]),
                            )
                        )
                    else:
                        changed = conn.execute(
                            h.update()
                            .where(
                                h.c.tenant == self.tenant_id,
                                h.c.logical_id == logical,
                                h.c.revision == prior["revision"],
                            )
                            .values(revision=revision(current[logical]))
                        )
                        if changed.rowcount != 1:
                            raise ConflictError("Metadata revision changed")
                accept_immutable(
                    conn,
                    self.links,
                    self._link_rows(value),
                    keys=("tenant", "parent", "child"),
                    compare=(),
                    conflict=lambda: ConflictError("Metadata link conflicts"),
                )
        except IntegrityError as exc:
            raise ConflictError("Concurrent metadata write conflicts") from exc
        return value

    def get(self, logical_id, *, revision=None):
        self._check("read")
        t, sa = self.records, self.sa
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
        self._pagination(limit, offset)
        t, h = self.records, self.heads
        query = (
            self.sa.select(t.c.payload)
            .join(
                h,
                (t.c.tenant == h.c.tenant)
                & (t.c.logical_id == h.c.logical_id)
                & (t.c.revision == h.c.revision),
            )
            .where(t.c.tenant == self.tenant_id)
        )
        if record_type is not None:
            query = query.where(t.c.record_type == record_type)
        with self.engine.connect() as conn:
            rows = conn.execute(query.order_by(t.c.id).offset(offset).limit(limit)).scalars().all()
        records = [self._decode(r) for r in rows]
        for record in records:
            self._check("read", record)
        return records

    def _lineage_records(self, identifiers):
        t, sa = self.records, self.sa
        result = {}
        # Bound binds even for a large source graph frontier.
        with self.engine.connect() as conn:
            values = sorted(identifiers)
            for start in range(0, len(values), 500):
                page = values[start : start + 500]
                h = self.heads
                current = (
                    sa.select(h.c.revision)
                    .where(h.c.tenant == self.tenant_id, h.c.logical_id == t.c.logical_id)
                    .correlate(t)
                    .scalar_subquery()
                )
                for raw in conn.execute(
                    sa.select(t.c.payload).where(
                        t.c.tenant == self.tenant_id,
                        sa.or_(
                            t.c.id.in_(page),
                            sa.and_(t.c.logical_id.in_(page), t.c.revision == current),
                        ),
                    )
                ).scalars():
                    record = self._decode(raw)
                    result[record.id] = record
        return sorted(result.values(), key=lambda r: r.id)

    def _lineage_neighbors(self, identifiers, limit):
        t, sa = self.links, self.sa
        result = set()
        with self.engine.connect() as conn:
            values = sorted(identifiers)
            for start in range(0, len(values), 500):
                page = values[start : start + 500]
                # UNION permits both index directions and limits unique neighbors.
                query = (
                    sa.select(t.c.child.label("neighbor"))
                    .where(t.c.tenant == self.tenant_id, t.c.parent.in_(page))
                    .union(
                        sa.select(t.c.parent.label("neighbor")).where(
                            t.c.tenant == self.tenant_id, t.c.child.in_(page)
                        )
                    )
                    .order_by("neighbor")
                    .limit(limit + 1)
                )
                result.update(conn.execute(query).scalars())
                if len(result) > limit:
                    break
        return sorted(result)[: limit + 1], len(result) > limit
