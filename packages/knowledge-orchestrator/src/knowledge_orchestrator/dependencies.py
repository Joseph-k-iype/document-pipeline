"""Versioned dependency records and indexed, bounded reverse traversal."""

from collections import deque

from .contracts import Contract, digest


class DependencyRecord(Contract):
    id: str
    tenant_id: str
    entity_id: str
    version: str
    kind: str
    inputs: tuple[str, ...]
    producer_pin: str
    dependencies_complete: bool = True


class ImpactResult(Contract):
    records: tuple[DependencyRecord, ...]
    complete: bool
    revision: int


class DependencyIndex:
    """A SyncStore adapter supplies indexed SQL pages or explicitly local memory.

    The index locates impact; it never accepts processing results or graph facts.
    Every record is immutable and records its actual producer/version.
    """

    def __init__(self, store):
        self.store = store

    def revision(self, tenant_id):
        with self.store.transaction(tenant_id, "__dependencies__") as tx:
            return (tx.get("epoch", "current") or {"revision": 0})["revision"]

    def record(self, record):
        record = DependencyRecord.model_validate(record)
        self.record_many([record], tenant_id=record.tenant_id)

    def record_many(self, records, *, tenant_id, expected_revision=None):
        """Accept a generation atomically; replay after a lost receipt is harmless."""
        records = tuple(DependencyRecord.model_validate(record) for record in records)
        if any(record.tenant_id != tenant_id for record in records):
            raise PermissionError("Dependency tenant mismatch")
        with self.store.transaction(tenant_id, "__dependencies__") as tx:
            epoch = (tx.get("epoch", "current") or {"revision": 0})["revision"]
            additions = []
            for record in records:
                payload = record.model_dump(mode="json")
                previous = tx.get("node", record.id)
                if previous is not None and previous != payload:
                    raise ValueError("Dependency identity reused with different content")
                if previous is None:
                    additions.append(record)
            if additions and expected_revision is not None and epoch != expected_revision:
                raise ValueError("Dependency revision changed before acceptance")
            for record in additions:
                tx.put("node", record.id, record.model_dump(mode="json"))
                for parent in record.inputs:
                    tx.put("edge:" + digest(parent), record.id, {"node": record.id})
            if additions:
                tx.put("epoch", "current", {"revision": epoch + 1})

    def dependents(self, reference, *, tenant_id, after="", limit=100):
        with self.store.transaction(tenant_id, "__dependencies__") as tx:
            rows = tx.page("edge:" + digest(reference), after=after, limit=limit)
            return tuple(
                DependencyRecord.model_validate(tx.get("node", row["node"])) for _, row in rows
            )

    def impact(self, reference, *, tenant_id, max_nodes=1000):
        if not 1 <= max_nodes <= 10000:
            raise ValueError("Impact node budget must be between 1 and 10000")
        revision = self.revision(tenant_id)
        frontier, seen = deque([(reference, "")]), set()
        results: list[DependencyRecord] = []
        complete = True
        while frontier:
            parent, after = frontier.popleft()
            page = self.dependents(
                parent, tenant_id=tenant_id, after=after, limit=min(100, max_nodes + 1)
            )
            for record in page:
                if record.id in seen:
                    continue
                if len(results) == max_nodes:
                    complete = False
                    frontier.clear()
                    break
                seen.add(record.id)
                results.append(record)
                complete = complete and record.dependencies_complete
                frontier.append((record.id, ""))
            else:
                if len(page) == min(100, max_nodes + 1):
                    frontier.appendleft((parent, page[-1].id))
        if revision != self.revision(tenant_id):
            raise ValueError("Dependency index changed during impact preview")
        return ImpactResult(records=tuple(results), complete=complete, revision=revision)
