"""Metadata on the host ledger's authoritative atomic transaction and fences."""

import hashlib
import json

from .errors import ConflictError
from .metadata import MetadataBundle
from .references import links
from .storage import MemoryMetadataStore, identity, revision


def _node_key(value):
    return "extraction-lineage:" + hashlib.sha256(value.encode()).hexdigest()


def _storage_key(value):
    prefix = "extraction-metadata:"
    return (
        prefix + hashlib.sha256(value.encode()).hexdigest()
        if len(value) > 256 or value.startswith(prefix)
        else value
    )


class LedgerMetadataStore(MemoryMetadataStore):
    durable = True

    def __init__(self, ledger, *, tenant_id, actor, authorize, claim=None):
        super().__init__(tenant_id=tenant_id, authorize=authorize)
        self.ledger, self.actor, self.claim = ledger, actor, claim
        self.durable = ledger.engine.dialect.name == "postgresql"
        import sqlalchemy as sa

        # Describe the host's existing public ledger schema without importing the
        # application runtime or acquiring transaction ownership from the host.
        self.sa = sa
        self.records = sa.table(
            "operational_records",
            sa.column("tenant", sa.String),
            sa.column("kind", sa.String),
            sa.column("id", sa.String),
            sa.column("revision", sa.Integer),
            sa.column("payload", sa.JSON),
        )
        self.links = sa.table(
            "lineage_edges",
            sa.column("tenant", sa.String),
            sa.column("parent", sa.String),
            sa.column("child", sa.String),
        )

    @staticmethod
    def _decode(row):
        return (
            MetadataBundle.model_validate({"records": [row["payload"]["record"]]}).records[0]
            if row
            else None
        )

    def _commit(self, rows):
        if self.claim:
            claim = self.claim() if callable(self.claim) else self.claim
            self.ledger.commit_claim(
                claim, records=[{**row, "tenant": self.tenant_id} for row in rows], actor=self.actor
            )
        elif rows:
            self.ledger.put_records(rows, tenant=self.tenant_id, actor=self.actor)

    def _link_rows(self, bundle):
        result = []
        for parent, child in sorted(links(bundle)):
            framed = json.dumps([parent, child], separators=(",", ":"))
            key = "extraction-link:" + hashlib.sha256(framed.encode()).hexdigest()
            old = self.ledger.get("extraction_metadata_link", key, tenant=self.tenant_id)
            payload = {"parent": parent, "child": child}
            if old:
                if old["payload"] != payload:
                    raise ConflictError("Immutable metadata link conflicts")
                continue
            result.append(
                dict(
                    kind="extraction_metadata_link",
                    id=key,
                    payload=payload,
                    expected_revision=0,
                    parents=sorted({_node_key(parent), _node_key(child)}),
                )
            )
        return result

    def initialize(self):
        """Explicitly index prior snapshots; replay bundles for prior explicit edges.

        Index rows and their lineage entries are accepted through the host ledger.
        No schema, approval, entitlement or graph authority is introduced here.
        """
        t, sa = self.records, self.sa
        offset = 0
        while True:
            with self.ledger.engine.connect() as conn:
                rows = (
                    conn.execute(
                        sa.select(t.c.payload)
                        .where(
                            t.c.tenant == self.tenant_id, t.c.kind == "extraction_metadata_snapshot"
                        )
                        .order_by(t.c.id)
                        .offset(offset)
                        .limit(500)
                    )
                    .scalars()
                    .all()
                )
            if not rows:
                break
            bundle = MetadataBundle.model_validate({"records": [row["record"] for row in rows]})
            for record in bundle.records:
                self._check("write", record)
            self._commit(self._link_rows(bundle))
            offset += len(rows)

    def put_bundle(self, bundle, *, expected_revisions=None):
        value = self._prepare(bundle)
        rows, current, advanced = [], {}, set()
        for record in value.records:
            old = self.ledger.get(
                "extraction_metadata_snapshot", _storage_key(record.id), tenant=self.tenant_id
            )
            if old:
                if self._decode(old) != record:
                    raise ConflictError("Immutable metadata payload conflicts")
                continue
            logical = identity(record)
            if logical not in current:
                current[logical] = self.ledger.get(
                    "extraction_metadata_head", _storage_key(logical), tenant=self.tenant_id
                )
            head = current[logical]
            observed = head["revision"] if head else 0
            expected = (
                observed if logical in advanced else self._expected(record, expected_revisions)
            )
            if observed != expected or revision(record) != expected + 1:
                raise ConflictError("Metadata revision changed")
            if head and (
                getattr(record, "previous_id", None) != head["payload"]["snapshot_id"]
                or record.record_type != head["payload"]["record_type"]
            ):
                raise ConflictError("Metadata predecessor differs")
            payload = {
                "snapshot_id": record.id,
                "record_type": record.record_type,
                "storage_snapshot_id": _storage_key(record.id),
            }
            rows.extend(
                [
                    dict(
                        kind="extraction_metadata_snapshot",
                        id=_storage_key(record.id),
                        payload={"record": record.model_dump(mode="json")},
                        expected_revision=0,
                        parents=[_storage_key(record.parent_id)] if record.parent_id else [],
                    ),
                    dict(
                        kind="extraction_metadata_head",
                        id=_storage_key(logical),
                        payload=payload,
                        expected_revision=observed,
                        parents=[_storage_key(record.id)],
                    ),
                ]
            )
            current[logical] = {"revision": revision(record), "payload": payload}
            advanced.add(logical)
        rows.extend(self._link_rows(value))
        # All mutations, CAS checks, derived indexes and host claim checks belong
        # to this single ledger transaction. Any conflict rolls back the bundle.
        self._commit(rows)
        return value

    def get(self, logical_id, *, revision=None):
        self._check("read")
        if revision is not None:
            return next(
                (r for r in self.history(logical_id) if globals()["revision"](r) == revision), None
            )
        head = self.ledger.get(
            "extraction_metadata_head", _storage_key(logical_id), tenant=self.tenant_id
        )
        record = (
            self._decode(
                self.ledger.get(
                    "extraction_metadata_snapshot",
                    _storage_key(head["payload"]["snapshot_id"]),
                    tenant=self.tenant_id,
                )
            )
            if head
            else None
        )
        if record:
            self._check("read", record)
        return record

    def history(self, logical_id):
        record = self.get(logical_id)
        result = []
        while record:
            self._check("read", record)
            result.append(record)
            prior = getattr(record, "previous_id", None)
            record = (
                self._decode(
                    self.ledger.get(
                        "extraction_metadata_snapshot", _storage_key(prior), tenant=self.tenant_id
                    )
                )
                if prior
                else None
            )
        return list(reversed(result))

    def query(self, *, record_type=None, limit=100, offset=0):
        self._check("read")
        self._pagination(limit, offset)
        sa = self.sa
        heads, snapshots = self.records.alias("heads"), self.records.alias("snapshots")
        query = (
            sa.select(snapshots.c.payload)
            .join(
                heads,
                (snapshots.c.tenant == heads.c.tenant)
                & (
                    snapshots.c.id
                    == sa.func.coalesce(
                        heads.c.payload["storage_snapshot_id"].as_string(),
                        heads.c.payload["snapshot_id"].as_string(),
                    )
                ),
            )
            .where(
                heads.c.tenant == self.tenant_id,
                heads.c.kind == "extraction_metadata_head",
                snapshots.c.kind == "extraction_metadata_snapshot",
            )
        )
        if record_type is not None:
            query = query.where(heads.c.payload["record_type"].as_string() == record_type)
        with self.ledger.engine.connect() as conn:
            rows = (
                conn.execute(
                    query.order_by(snapshots.c.payload["record"]["id"].as_string())
                    .offset(offset)
                    .limit(limit)
                )
                .scalars()
                .all()
            )
        values = [self._decode({"payload": row}) for row in rows]
        for record in values:
            self._check("read", record)
        return values

    def _lineage_records(self, identifiers):
        t, sa = self.records, self.sa
        result, targets = {}, set()
        with self.ledger.engine.connect() as conn:
            values = sorted(identifiers)
            for start in range(0, len(values), 500):
                page = values[start : start + 500]
                rows = conn.execute(
                    sa.select(t.c.kind, t.c.payload).where(
                        t.c.tenant == self.tenant_id,
                        t.c.kind.in_(["extraction_metadata_head", "extraction_metadata_snapshot"]),
                        t.c.id.in_([_storage_key(v) for v in page]),
                    )
                ).mappings()
                for row in rows:
                    if row["kind"] == "extraction_metadata_head":
                        targets.add(row["payload"]["snapshot_id"])
                    else:
                        record = self._decode(row)
                        result[record.id] = record
            targets.difference_update(result)
            values = sorted(targets)
            for start in range(0, len(values), 500):
                for row in conn.execute(
                    sa.select(t.c.payload).where(
                        t.c.tenant == self.tenant_id,
                        t.c.kind == "extraction_metadata_snapshot",
                        t.c.id.in_([_storage_key(v) for v in values[start : start + 500]]),
                    )
                ).mappings():
                    record = self._decode(row)
                    result[record.id] = record
        return sorted(result.values(), key=lambda r: r.id)

    def _lineage_neighbors(self, identifiers, limit):
        t, e, sa = self.records, self.links, self.sa
        result = set()
        limited = False
        with self.ledger.engine.connect() as conn:
            values = sorted(identifiers)
            for start in range(0, len(values), 500):
                page = values[start : start + 500]
                membership = (
                    sa.select(e.c.child)
                    .where(
                        e.c.tenant == t.c.tenant,
                        e.c.child == t.c.id,
                        e.c.parent.in_([_node_key(v) for v in page]),
                    )
                    .exists()
                )
                query = (
                    sa.select(t.c.payload)
                    .where(
                        t.c.tenant == self.tenant_id,
                        t.c.kind == "extraction_metadata_link",
                        membership,
                    )
                    .order_by(t.c.id)
                    .limit(limit + 1)
                )
                rows = conn.execute(query).scalars().all()
                limited |= len(rows) > limit
                for row in rows:
                    if row["parent"] in identifiers:
                        result.add(row["child"])
                    if row["child"] in identifiers:
                        result.add(row["parent"])
                if len(result) > limit:
                    break
        return sorted(result)[: limit + 1], limited or len(result) > limit
