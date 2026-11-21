"""Neo4j candidate persistence with transaction-local revision fencing and receipts."""

import json

from ..errors import ConflictError, ResourceLimitError, ValidationFailure
from ..identity import digest
from ..semantic import GraphMutation


class Neo4jGraph:
    maximum_assertions_per_operation = 32
    supports_execution_guards = False
    durable = True

    def __init__(self, url=None, name=None, *, auth=None, driver=None, database=None):
        if not name:
            raise ValueError("Graph namespace is required")
        if driver is None:
            from neo4j import GraphDatabase

            driver = GraphDatabase.driver(url, auth=auth)
        self.driver, self.database, self.name = driver, database, name

    def _read(self, query, params):
        with self.driver.session(database=self.database) as session:
            return [r.data() for r in session.run(query, params)]

    def initialize(self):
        with self.driver.session(database=self.database) as session:
            for label in (
                "ExtractionHead",
                "ExtractionEntity",
                "ExtractionAssertion",
                "ExtractionOperation",
            ):
                session.run(
                    f"CREATE CONSTRAINT {label.lower()}_identity IF NOT EXISTS FOR (n:{label}) REQUIRE (n.namespace,n.id) IS UNIQUE"
                ).consume()
            session.run(
                'MERGE (h:ExtractionHead {namespace:$namespace,id:"head"}) ON CREATE SET h.revision=0',
                namespace=self.name,
            ).consume()
        return self

    def head(self):
        rows = self._read(
            'MATCH (h:ExtractionHead {namespace:$namespace,id:"head"}) RETURN h.revision AS revision',
            {"namespace": self.name},
        )
        if len(rows) != 1:
            raise ConflictError("Initialize graph explicitly before writing")
        return {**rows[0], "state": "draft"}

    def marker(self, operation_id):
        rows = self._read(
            "MATCH (o:ExtractionOperation {namespace:$namespace,id:$id}) RETURN o.id AS operation_id,o.checksum AS checksum,o.revision AS revision",
            {"namespace": self.name, "id": operation_id},
        )
        return rows[0] if rows else None

    def _records(self, label, ids):
        return [
            json.loads(r["payload"])
            for r in self._read(
                f"MATCH (n:{label} {{namespace:$namespace}}) WHERE n.id IN $ids RETURN n.payload AS payload",
                {"namespace": self.name, "ids": ids},
            )
        ]

    def entities_by_ids(self, ids):
        return self._records("ExtractionEntity", ids)

    def assertions_by_ids(self, ids):
        return self._records("ExtractionAssertion", ids)

    def apply(self, mutation, *, execution_guard=None):
        mutation = GraphMutation.model_validate(mutation.model_dump())
        if execution_guard is not None:
            raise ValidationFailure(
                "Neo4j extraction adapter does not implement host lease fencing"
            )
        if mutation.decisions or mutation.records:
            raise ValidationFailure("Neo4j extraction adapter accepts candidate writes only")
        if len(mutation.assertions) > self.maximum_assertions_per_operation:
            raise ResourceLimitError("Atomic graph batch exceeded")
        if any(a.state != "candidate" for a in mutation.assertions):
            raise ValidationFailure("Candidate writes cannot promote claims")
        checksum = digest(mutation)

        def transaction(tx):
            # An exclusive write lock on the namespace head serializes revision checks.
            row = tx.run(
                'MATCH (h:ExtractionHead {namespace:$namespace,id:"head"}) SET h.lock=coalesce(h.lock,0)+1 RETURN h.revision AS revision',
                namespace=self.name,
            ).single()
            if row is None:
                raise ConflictError("Graph head is missing")
            existing = tx.run(
                "MATCH (o:ExtractionOperation {namespace:$namespace,id:$id}) RETURN o.checksum AS checksum,o.revision AS revision",
                namespace=self.name,
                id=mutation.operation_id,
            ).single()
            if existing:
                if existing["checksum"] != checksum:
                    raise ConflictError("Operation checksum conflicts")
                return {
                    "operation_id": mutation.operation_id,
                    "checksum": checksum,
                    "revision": existing["revision"],
                }
            if row["revision"] != mutation.expected_revision:
                raise ConflictError("Graph revision changed")
            for label, records in (
                ("ExtractionEntity", mutation.entities),
                ("ExtractionAssertion", mutation.assertions),
            ):
                values = [
                    {
                        "id": r.id,
                        "payload": r.model_dump_json(),
                        "properties": {
                            k: v
                            for k, v in r.model_dump().items()
                            if v is not None and isinstance(v, (str, int, float, bool))
                        },
                    }
                    for r in records
                ]
                if not values:
                    continue
                conflicts = tx.run(
                    f"UNWIND $rows AS row MATCH (n:{label} {{namespace:$namespace,id:row.id}}) WHERE n.payload<>row.payload RETURN count(n) AS count",
                    namespace=self.name,
                    rows=values,
                ).single()["count"]
                if conflicts:
                    raise ConflictError("Immutable graph identity conflicts")
                tx.run(
                    f"UNWIND $rows AS row MERGE (n:{label} {{namespace:$namespace,id:row.id}}) ON CREATE SET n.payload=row.payload, n += row.properties",
                    namespace=self.name,
                    rows=values,
                ).consume()
            for assertion in mutation.assertions:
                params = {
                    "namespace": self.name,
                    "id": assertion.id,
                    "subject": assertion.subject_id,
                    "object": assertion.object_id,
                }
                if (
                    tx.run(
                        "MATCH (n:ExtractionEntity {namespace:$namespace,id:$subject}) RETURN n.id",
                        params,
                    ).single()
                    is None
                ):
                    raise ValidationFailure("Missing subject endpoint")
                tx.run(
                    "MATCH (s:ExtractionEntity {namespace:$namespace,id:$subject}),(a:ExtractionAssertion {namespace:$namespace,id:$id}) MERGE (a)-[:SUBJECT]->(s)",
                    params,
                ).consume()
                if assertion.object_id:
                    if (
                        tx.run(
                            "MATCH (n:ExtractionEntity {namespace:$namespace,id:$object}) RETURN n.id",
                            params,
                        ).single()
                        is None
                    ):
                        raise ValidationFailure("Missing object endpoint")
                    tx.run(
                        "MATCH (a:ExtractionAssertion {namespace:$namespace,id:$id}),(o:ExtractionEntity {namespace:$namespace,id:$object}) MERGE (a)-[:OBJECT]->(o)",
                        params,
                    ).consume()
            rev = mutation.expected_revision + 1
            tx.run(
                'MATCH (h:ExtractionHead {namespace:$namespace,id:"head"}) SET h.revision=$revision CREATE (:ExtractionOperation {namespace:$namespace,id:$id,checksum:$checksum,revision:$revision})',
                namespace=self.name,
                id=mutation.operation_id,
                checksum=checksum,
                revision=rev,
            ).consume()
            return {"operation_id": mutation.operation_id, "checksum": checksum, "revision": rev}

        with self.driver.session(database=self.database) as session:
            return session.execute_write(transaction)
