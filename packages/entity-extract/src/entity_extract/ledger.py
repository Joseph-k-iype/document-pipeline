"""Adapter to an existing host ledger; no application-runtime imports."""

from .errors import ConflictError
from .metadata import MetadataBundle
from .storage import MemoryMetadataStore, identity, revision


class LedgerMetadataStore(MemoryMetadataStore):
    durable = True

    def __init__(self, ledger, *, tenant_id, actor, authorize, claim=None):
        super().__init__(tenant_id=tenant_id, authorize=authorize)
        self.ledger, self.actor, self.claim = ledger, actor, claim
        self.durable = ledger.engine.dialect.name == "postgresql"

    @staticmethod
    def _decode(row):
        return (
            MetadataBundle.model_validate({"records": [row["payload"]["record"]]}).records[0]
            if row
            else None
        )

    def put(self, record, *, expected_revision):
        record = MetadataBundle.model_validate(
            {"records": [record.model_dump(mode="json")]}
        ).records[0]
        self._check("write", record)
        old = self.ledger.get("extraction_metadata_snapshot", record.id, tenant=self.tenant_id)
        if old:
            if self._decode(old) != record:
                raise ConflictError("Immutable metadata payload conflicts")
            return record
        logical = identity(record)
        head = self.ledger.get("extraction_metadata_head", logical, tenant=self.tenant_id)
        if (head["revision"] if head else 0) != expected_revision or revision(
            record
        ) != expected_revision + 1:
            raise ConflictError("Metadata revision changed")
        if head and (
            getattr(record, "previous_id", None) != head["payload"]["snapshot_id"]
            or record.record_type != head["payload"]["record_type"]
        ):
            raise ConflictError("Metadata predecessor differs")
        rows = [
            dict(
                kind="extraction_metadata_snapshot",
                id=record.id,
                payload={"record": record.model_dump(mode="json")},
                expected_revision=0,
                parents=[record.parent_id] if record.parent_id else [],
            ),
            dict(
                kind="extraction_metadata_head",
                id=logical,
                payload={"snapshot_id": record.id, "record_type": record.record_type},
                expected_revision=expected_revision,
                parents=[record.id],
            ),
        ]
        if self.claim:
            claim = self.claim() if callable(self.claim) else self.claim
            self.ledger.commit_claim(
                claim, records=[{**row, "tenant": self.tenant_id} for row in rows], actor=self.actor
            )
        else:
            self.ledger.put_records(rows, tenant=self.tenant_id, actor=self.actor)
        return record

    def get(self, logical_id, *, revision=None):
        self._check("read")
        if revision is not None:
            return next(
                (r for r in self.history(logical_id) if globals()["revision"](r) == revision), None
            )
        head = self.ledger.get("extraction_metadata_head", logical_id, tenant=self.tenant_id)
        record = (
            self._decode(
                self.ledger.get(
                    "extraction_metadata_snapshot",
                    head["payload"]["snapshot_id"],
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
                    self.ledger.get("extraction_metadata_snapshot", prior, tenant=self.tenant_id)
                )
                if prior
                else None
            )
        return list(reversed(result))

    def query(self, *, record_type=None, limit=100, offset=0):
        self._check("read")
        if not 1 <= limit <= 1000 or offset < 0:
            raise ValueError("Invalid pagination")
        rows = self.ledger.list(
            "extraction_metadata_head", tenant=self.tenant_id, limit=limit, offset=offset
        )
        values = []
        for head in rows:
            if record_type and head["payload"]["record_type"] != record_type:
                continue
            record = self._decode(
                self.ledger.get(
                    "extraction_metadata_snapshot",
                    head["payload"]["snapshot_id"],
                    tenant=self.tenant_id,
                )
            )
            self._check("read", record)
            values.append(record)
        return values
