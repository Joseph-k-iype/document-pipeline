"""Small structural interfaces for trusted host extensions.

Async extensions must be cancellation-cooperative and route completion through the
provided call function. They receive no graph query or arbitrary fetch capability.
"""

from typing import Any, Protocol


class Strategy(Protocol):
    async def extract(self, payload: dict, *, call: Any, context: Any) -> Any: ...


class Planner(Protocol):
    async def plan(self, document: Any, *, windows: list, context: Any) -> Any: ...


class Verifier(Protocol):
    async def assess(
        self, assertions: Any, *, evidence: Any, document: Any, context: Any
    ) -> Any: ...


class Resolver(Protocol):
    async def propose(self, entities: Any, *, document: Any, context: Any) -> list[dict]: ...


class ContextReader(Protocol):
    async def read(self, document: Any, *, action: Any, context: Any) -> list[dict]: ...


class OntologyRetriever(Protocol):
    def retrieve(self, *, ontology_version_id: str, scope: Any, query: str, budget: Any) -> Any: ...


class CheckpointStore(Protocol):
    durable: bool

    def load(self, key: str) -> dict | None: ...
    def accept(self, key: str, value: dict) -> dict: ...


class MetadataStore(Protocol):
    durable: bool
    tenant_id: str

    def put(self, record: Any, *, expected_revision: int) -> Any: ...
    def put_bundle(self, bundle: Any, *, expected_revisions: Any = None) -> Any: ...
    def get(self, logical_id: str, *, revision: int | None = None) -> Any: ...
    def history(self, logical_id: str) -> list: ...
    def query(
        self, *, record_type: str | None = None, limit: int = 100, offset: int = 0
    ) -> list: ...

    def lineage(self, subject_id: str, *, max_depth: int = 8, max_nodes: int = 1000) -> dict: ...


class GraphAdapter(Protocol):
    name: str
    durable: bool
    maximum_assertions_per_operation: int

    def head(self) -> dict: ...
    def marker(self, operation_id: str) -> dict | None: ...
    def apply(self, mutation: Any) -> dict: ...
    def entities_by_ids(self, ids: list[str]) -> list[dict]: ...
    def assertions_by_ids(self, ids: list[str]) -> list[dict]: ...
