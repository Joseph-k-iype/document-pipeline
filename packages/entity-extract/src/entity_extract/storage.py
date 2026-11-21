"""Tenant-bound immutable snapshots with optimistic lifecycle revisions."""

from threading import RLock
from typing import Any

from .errors import ConflictError, SecurityPolicyError
from .metadata import MetadataBundle


def identity(record):
    return getattr(record, "logical_id", None) or record.id


def revision(record):
    return getattr(record, "revision", 1)


class MemoryMetadataStore:
    durable = False

    def __init__(self, *, tenant_id, authorize=None):
        self.tenant_id, self.authorize = tenant_id, authorize
        self._snapshots, self._history = {}, {}
        self._lock = RLock()

    def _check(self, action, record=None):
        if record is not None and record.tenant_id not in (None, self.tenant_id):
            raise SecurityPolicyError("Metadata belongs to another tenant")
        if self.authorize and self.authorize(action, record) is not True:
            raise SecurityPolicyError("Metadata access denied")

    def put(self, record, *, expected_revision):
        record = MetadataBundle.model_validate(
            {"records": [record.model_dump(mode="json")]}
        ).records[0]
        self._check("write", record)
        with self._lock:
            prior = self._snapshots.get(record.id)
            if prior is not None:
                if prior != record:
                    raise ConflictError("Immutable metadata ID conflicts")
                return prior
            key = identity(record)
            history = self._history.get(key, [])
            if len(history) != expected_revision or revision(record) != expected_revision + 1:
                raise ConflictError("Metadata revision changed")
            if history and (
                getattr(record, "previous_id", None) != history[-1].id
                or record.record_type != history[-1].record_type
            ):
                raise ConflictError("Metadata predecessor differs")
            self._snapshots[record.id] = record
            self._history[key] = [*history, record]
            return record

    def get(self, logical_id, *, revision=None):
        self._check("read")
        with self._lock:
            rows = self._history.get(logical_id, [])
            record = (
                rows[-1]
                if rows and revision is None
                else next((r for r in rows if globals()["revision"](r) == revision), None)
            )
            if record:
                self._check("read", record)
            return record

    def history(self, logical_id):
        self._check("read")
        with self._lock:
            rows = list(self._history.get(logical_id, []))
            for record in rows:
                self._check("read", record)
            return rows

    def query(self, *, record_type=None, limit=100, offset=0):
        self._check("read")
        if not 1 <= limit <= 1000 or offset < 0:
            raise ValueError("Invalid pagination")
        with self._lock:
            rows = [
                h[-1]
                for h in self._history.values()
                if h and (record_type is None or h[-1].record_type == record_type)
            ]
            for record in rows:
                self._check("read", record)
            return sorted(rows, key=lambda r: r.id)[offset : offset + limit]

    def lineage(self, subject_id, *, max_depth=8, max_nodes=1000):
        self._check("read")
        if not 0 <= max_depth <= 32 or not 1 <= max_nodes <= 10000:
            raise ValueError("Invalid traversal budget")
        rows = self.query(limit=1000)

        def refs(record):
            singles = (
                "parent_id",
                "previous_id",
                "run_id",
                "operation_id",
                "target_ref",
                "node_id",
                "edge_id",
                "subject_id",
                "object_id",
                "assertion_ref",
                "source_version_id",
                "document_generation_id",
                "fingerprint_id",
                "record_version_id",
            )
            multiples = (
                "input_ids",
                "output_ids",
                "source_ids",
                "source_record_ids",
                "evidence_refs",
                "assessment_refs",
                "issue_refs",
                "decision_refs",
                "affected_refs",
            )
            return {v for k in singles if (v := getattr(record, k, None))} | {
                v for k in multiples for v in getattr(record, k, ()) if isinstance(v, str)
            }

        references = {r.id: refs(r) for r in rows}
        found: dict[str, Any] = {}
        reached, frontier = {subject_id}, {subject_id}
        truncated = len(rows) >= 1000
        for depth in range(max_depth + 1):
            upcoming = set()
            for record in rows:
                if record.id in found:
                    continue
                if ({record.id, identity(record)} | references[record.id]) & frontier:
                    if len(found) >= max_nodes:
                        truncated = True
                        break
                    found[record.id] = record
                    upcoming.update({record.id, identity(record)} | references[record.id])
            frontier = upcoming - reached
            reached.update(upcoming)
            if not frontier:
                break
            if depth == max_depth:
                truncated = True
        return {
            "records": list(found.values()),
            "reference_ids": sorted(reached),
            "truncated": truncated,
        }
