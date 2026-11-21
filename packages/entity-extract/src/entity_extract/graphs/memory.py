"""Process-local graph for offline examples and adapter conformance tests."""

from threading import RLock

from ..errors import ConflictError, ResourceLimitError, ValidationFailure
from ..identity import digest
from ..semantic import GraphMutation


class MemoryGraph:
    supports_execution_guards = False
    maximum_assertions_per_operation = 32
    durable = False

    def __init__(self, name):
        self.name = name
        self._revision = 0
        self._markers = {}
        self._entities = {}
        self._assertions = {}
        self._lock = RLock()

    def initialize(self):
        return self

    def head(self):
        with self._lock:
            return {"revision": self._revision, "state": "draft"}

    def marker(self, operation_id):
        with self._lock:
            return self._markers.get(operation_id)

    def entities_by_ids(self, ids):
        with self._lock:
            return [self._entities[i].model_dump() for i in ids if i in self._entities]

    def assertions_by_ids(self, ids):
        with self._lock:
            return [self._assertions[i].model_dump() for i in ids if i in self._assertions]

    def apply(self, mutation, *, execution_guard=None):
        mutation = GraphMutation.model_validate(mutation.model_dump())
        if execution_guard is not None:
            raise ValidationFailure("Memory adapter cannot enforce execution guards")
        if len(mutation.assertions) > self.maximum_assertions_per_operation:
            raise ResourceLimitError("Atomic graph batch exceeded")
        checksum = digest(mutation)
        with self._lock:
            if mutation.operation_id in self._markers:
                marker = self._markers[mutation.operation_id]
                if marker["checksum"] != checksum:
                    raise ConflictError("Graph operation checksum conflicts")
                return marker
            if mutation.expected_revision != self._revision:
                raise ConflictError("Graph revision changed")
            entities = {**self._entities}
            assertions = {**self._assertions}
            for record, table in [(r, entities) for r in mutation.entities] + [
                (r, assertions) for r in mutation.assertions
            ]:
                if record.id in table and table[record.id] != record:
                    raise ConflictError("Graph identity conflicts")
                table[record.id] = record
            if any(
                a.subject_id not in entities
                or a.object_id is not None
                and a.object_id not in entities
                for a in assertions.values()
            ):
                raise ValidationFailure("Missing graph endpoint")
            if mutation.decisions or mutation.records:
                raise ValidationFailure("Extraction adapter accepts candidate mutations only")
            self._entities, self._assertions = entities, assertions
            self._revision += 1
            marker = {
                "operation_id": mutation.operation_id,
                "checksum": checksum,
                "revision": self._revision,
            }
            self._markers[mutation.operation_id] = marker
            return dict(marker)
