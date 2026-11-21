"""Tenant-bound immutable snapshots, atomic acceptance, and indexed lineage."""

from collections import defaultdict
from heapq import nsmallest
from threading import RLock
from typing import Any

from .errors import ConflictError, SecurityPolicyError
from .metadata import MetadataBundle, metadata_references
from .references import links, references


def identity(record):
    return getattr(record, "logical_id", None) or record.id


def revision(record):
    return getattr(record, "revision", 1)


class MemoryMetadataStore:
    durable = False

    def __init__(self, *, tenant_id, authorize=None):
        self.tenant_id, self.authorize = tenant_id, authorize
        self._snapshots, self._history = {}, {}
        self._adjacency = defaultdict(set)
        self._lock = RLock()

    def _check(self, action, record=None):
        if record is not None and getattr(record, "tenant_id", None) not in (None, self.tenant_id):
            raise SecurityPolicyError("Metadata belongs to another tenant")
        if self.authorize and self.authorize(action, record) is not True:
            raise SecurityPolicyError("Metadata access denied")
        if action == "read" and record is not None and self.authorize:
            for reference in metadata_references(record):
                if self.authorize("read_reference", reference) is not True:
                    raise SecurityPolicyError("Metadata reference access denied")

    def _prepare(self, bundle):
        value = MetadataBundle.model_validate(bundle.model_dump(mode="json"))
        for record in value.records:
            self._check("write", record)
        for edge in value.edges:
            self._check("write", edge)
        return value

    @staticmethod
    def _expected(record, expected_revisions):
        return (expected_revisions or {}).get(identity(record), revision(record) - 1)

    @staticmethod
    def _advance(record, history, expected):
        if len(history) != expected or revision(record) != expected + 1:
            raise ConflictError("Metadata revision changed")
        if history and (
            getattr(record, "previous_id", None) != history[-1].id
            or record.record_type != history[-1].record_type
        ):
            raise ConflictError("Metadata predecessor differs")

    def put(self, record, *, expected_revision):
        return self.put_bundle(
            MetadataBundle(records=(record,)),
            expected_revisions={identity(record): expected_revision},
        ).records[0]

    def put_bundle(self, bundle, *, expected_revisions=None):
        """Validate and accept the entire ordered batch, or accept nothing.

        Explicit expected revisions bind the first new snapshot of each logical
        identity; later snapshots in the same batch advance from that snapshot.
        Identical immutable replays are idempotent and never advance the head.
        """
        value = self._prepare(bundle)
        with self._lock:
            snapshots: dict[str, Any] = {}
            histories: dict[str, list] = {}
            advanced = set()
            for record in value.records:
                prior = snapshots.get(record.id, self._snapshots.get(record.id))
                if prior is not None:
                    if prior != record:
                        raise ConflictError("Immutable metadata ID conflicts")
                    continue
                logical = identity(record)
                history = histories.get(logical, self._history.get(logical, []))
                expected = (
                    len(history)
                    if logical in advanced
                    else self._expected(record, expected_revisions)
                )
                self._advance(record, history, expected)
                snapshots[record.id] = record
                histories[logical] = [*history, record]
                advanced.add(logical)
            # Publish only after every schema, tenant, policy, identity and CAS check.
            self._snapshots.update(snapshots)
            self._history.update(histories)
            for parent, child in links(value):
                self._adjacency[parent].add(child)
                self._adjacency[child].add(parent)
        return value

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
        self._pagination(limit, offset)
        with self._lock:
            rows = sorted(
                (
                    h[-1]
                    for h in self._history.values()
                    if h and (record_type is None or h[-1].record_type == record_type)
                ),
                key=lambda r: r.id,
            )[offset : offset + limit]
            for record in rows:
                self._check("read", record)
            return rows

    @staticmethod
    def _pagination(limit, offset):
        if not 1 <= limit <= 1000 or offset < 0:
            raise ValueError("Invalid pagination")

    def _lineage_records(self, identifiers):
        with self._lock:
            result = {}
            for key in identifiers:
                if key in self._snapshots:
                    result[key] = self._snapshots[key]
                history = self._history.get(key, ())
                if history:
                    result[history[-1].id] = history[-1]
            return sorted(result.values(), key=lambda r: r.id)

    def _lineage_neighbors(self, identifiers, limit):
        with self._lock:
            neighbors = set()
            limited = False
            for key in sorted(identifiers):
                page = nsmallest(limit + 1, self._adjacency.get(key, ()))
                limited |= len(page) > limit
                neighbors.update(page)
            return nsmallest(limit + 1, neighbors), limited or len(neighbors) > limit

    def lineage(self, subject_id, *, max_depth=8, max_nodes=1000):
        """Walk indexed identities, including historical snapshots.

        Budgets count visited graph identities (including unresolved references).
        Only resolved, currently authorized identities are returned. Reached denied
        records fail the whole read, so their IDs cannot leak in partial results.
        """
        self._check("read")
        if not 0 <= max_depth <= 32 or not 1 <= max_nodes <= 10000:
            raise ValueError("Invalid traversal budget")
        found: dict[str, Any] = {}
        reached: set[str] = set()
        frontier = {subject_id}
        truncated = unresolved = False
        for depth in range(max_depth + 1):
            ordered = sorted(frontier - reached)
            remaining = max_nodes - len(reached)
            if len(ordered) > remaining:
                ordered = ordered[:remaining]
                truncated = True
            if not ordered:
                break
            reached.update(ordered)
            records = self._lineage_records(ordered)
            resolved: set[str] = set()
            for record in records:
                self._check("read", record)
                if record.id not in found and len(found) >= max_nodes:
                    truncated = True
                else:
                    found[record.id] = record
                resolved.update((record.id, identity(record)))
            unresolved |= bool(set(ordered) - resolved)
            neighbors, limited = self._lineage_neighbors(ordered, max_nodes)
            truncated |= limited
            upcoming = set(neighbors) - reached
            if not upcoming:
                break
            if depth == max_depth or len(reached) >= max_nodes:
                truncated = True
                break
            frontier = upcoming
        # Records themselves contain IDs: authorize their directly referenced
        # known metadata even when the traversal depth would otherwise stop.
        related = {ref for record in found.values() for ref in references(record)}
        for record in self._lineage_records(related):
            self._check("read", record)
        return {
            "records": sorted(found.values(), key=lambda r: r.id),
            "reference_ids": sorted({v for r in found.values() for v in (r.id, identity(r))}),
            "truncated": truncated,
            "unresolved_references": unresolved,
        }
