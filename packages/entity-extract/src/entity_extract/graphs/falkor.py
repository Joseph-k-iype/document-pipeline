"""Authoritative graph adapter with revision fencing and graph-side receipts.

Only bounded generated parameterized queries mutate facts. No arbitrary Cypher is
accepted by this interface. Operational intents belong in the runtime service.
"""

import json
import math
import re
import time
from collections.abc import Mapping
from dataclasses import asdict, is_dataclass

from falkordb import FalkorDB
from redis import Redis
from redis.exceptions import ResponseError

from ..errors import ConflictError, ResourceLimitError, ValidationFailure
from ..identity import digest
from ..semantic import (
    AssertionDecision,
    AssertionRecord,
    EntityRecord,
    GraphMutation,
    permits_positive_shortcut,
)

__all__ = ["AssertionDecision", "AssertionRecord", "EntityRecord", "GraphMutation", "FalkorGraph"]


class FalkorGraph:
    durable = True

    supports_execution_guards = True
    # Generated per-assertion MATCH/CREATE scopes can overflow the pinned
    # engine planner at large depths. Runtime integration checkpoints batches;
    # never split a single requested atomic mutation invisibly inside apply.
    maximum_assertions_per_operation = 32
    maximum_scoped_updates_per_operation = 32
    # Guarded fact queries have a 15-second server timeout. Fail closed unless
    # SQL lease validity covers that budget plus the clock-skew safety margin.
    # Deployments must qualify host/graph clock skew <= this configured bound;
    # a timestamp outside it is rejected by the generated graph query itself.
    execution_clock_skew_seconds = 1.0
    execution_query_budget_seconds = 15.0
    maximum_execution_lease_seconds = 3600.0

    def __init__(self, url: str, name: str):
        if not re.fullmatch(r"[A-Za-z0-9_:.-]{1,180}", name):
            raise ValidationFailure("Invalid graph identity")
        self.url, self.name = url, name
        self.db = FalkorDB.from_url(url, socket_timeout=30, socket_connect_timeout=5)
        self.graph = self.db.select_graph(name)

    def exists(self):
        return bool(self.db.connection.exists(self.name))

    def initialize(self):
        self.graph.query(
            "MERGE (h:GraphHead {id:'head'}) ON CREATE SET h.revision=0, h.state='draft',h.birth=$name RETURN h.revision",
            {"name": self.name},
        )
        for label in (
            "GraphHead",
            "Entity",
            "Assertion",
            "AppliedOperation",
            "ExecutionFence",
            "KnowledgeRecord",
        ):
            try:
                self.graph.query(f"CREATE INDEX FOR (n:{label}) ON (n.id)")
            except ResponseError as exc:
                if "already indexed" not in str(exc).lower():
                    raise
            existing = self.graph.list_constraints()
            if not any(c.get("label") == label and c.get("type") == "UNIQUE" for c in existing):
                try:
                    self.graph.create_node_unique_constraint(label, "id")
                except ResponseError as exc:
                    if "already exists" not in str(exc).lower():
                        raise
        deadline = time.monotonic() + 10
        while True:
            constraints = self.graph.list_constraints()
            states = [c.get("status") for c in constraints]
            if len(states) >= 6 and all(s == "OPERATIONAL" for s in states):
                return self
            if "FAILED" in states or time.monotonic() > deadline:
                raise ValidationFailure("Graph uniqueness constraints are not operational")
            time.sleep(0.02)

    def _rows(self, query: str, params: dict | None = None):
        return self.graph.query(query, params, timeout=15000).result_set

    def head(self):
        rows = self._rows("MATCH (h:GraphHead {id:'head'}) RETURN h.revision,h.state")
        if len(rows) != 1:
            raise ConflictError("Graph head is missing or ambiguous")
        return {"revision": rows[0][0], "state": rows[0][1]}

    def marker(self, operation_id: str):
        rows = self._rows(
            "MATCH (o:AppliedOperation {id:$id}) RETURN o.checksum,o.revision", {"id": operation_id}
        )
        if not rows:
            return None
        if len(rows) != 1:
            raise ConflictError("Ambiguous operation marker")
        return {"operation_id": operation_id, "checksum": rows[0][0], "revision": rows[0][1]}

    def _execution_params(self, guard):
        if is_dataclass(guard) and not isinstance(guard, type):
            guard = asdict(guard)
        if not isinstance(guard, Mapping):
            raise ValidationFailure("Execution guard must be a finite claim snapshot")
        execution_id, tenant = guard.get("id"), guard.get("tenant_id", guard.get("tenant"))
        owner, fence = guard.get("owner"), guard.get("fence")
        if any(
            not isinstance(value, str) or not 1 <= len(value) <= bound
            for value, bound in ((execution_id, 256), (tenant, 128), (owner, 128))
        ):
            raise ValidationFailure("Execution guard identity is invalid")
        if not isinstance(fence, int) or isinstance(fence, bool) or not 1 <= fence <= 2**53:
            raise ValidationFailure("Execution guard fence is invalid")
        issued, until = guard.get("issued_at", time.time()), guard.get("lease_until")
        if any(
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            for value in (issued, until)
        ):
            raise ValidationFailure("Execution guard times must be finite")
        assert isinstance(issued, (int, float)) and isinstance(until, (int, float))
        if (
            not 0 <= self.execution_clock_skew_seconds <= 5
            or self.execution_query_budget_seconds < 15
        ):
            raise ValidationFailure(
                "Execution guard requires <=5-second skew and >=15-second query safety budget"
            )
        if not 30 <= self.maximum_execution_lease_seconds <= 3600:
            raise ValidationFailure(
                "Execution guard maximum lease horizon is outside qualified limits"
            )
        if until - issued > self.maximum_execution_lease_seconds:
            raise ValidationFailure("Execution guard exceeds maximum accepted lease horizon")
        return {
            "execution_guard_id": digest({"tenant": tenant, "id": execution_id}),
            "execution_guard_owner": owner,
            "execution_guard_fence": fence,
            "execution_guard_issued_at": int(issued * 1000),
            "execution_guard_lease_until": int(until * 1000),
            "execution_guard_skew": int(self.execution_clock_skew_seconds * 1000),
            "execution_guard_margin": math.ceil(
                (self.execution_clock_skew_seconds + self.execution_query_budget_seconds) * 1000
            ),
        }

    def register_execution_guard(self, guard):
        """Advance only operational execution state, never knowledge revision.

        A newer fence supersedes an older owner even before its first fact
        mutation. Same-fence renewal cannot shorten the accepted lease. These
        nodes are reconciliation aids, not PostgreSQL ownership authority.
        """
        params = self._execution_params(guard)
        rows = self._rows(
            "WITH timestamp() AS now WHERE abs(now-$execution_guard_issued_at)<=$execution_guard_skew "
            "AND now+$execution_guard_margin<$execution_guard_lease_until "
            "MERGE (f:ExecutionFence {id:$execution_guard_id}) "
            "ON CREATE SET f.fence=0,f.owner='',f.lease_until=0 "
            "WITH f WHERE f.fence<$execution_guard_fence OR "
            "(f.fence=$execution_guard_fence AND f.owner=$execution_guard_owner) "
            "SET f.lease_until=CASE WHEN f.fence=$execution_guard_fence AND f.lease_until>$execution_guard_lease_until "
            "THEN f.lease_until ELSE $execution_guard_lease_until END, "
            "f.fence=$execution_guard_fence,f.owner=$execution_guard_owner "
            "RETURN f.fence,f.lease_until",
            params,
        )
        if len(rows) != 1:
            raise ConflictError(
                "Execution fence is stale, expired, too near expiry or outside the qualified clock-skew bound"
            )
        return {"fence": rows[0][0], "lease_until": rows[0][1] / 1000}

    def apply(self, mutation: GraphMutation, *, execution_guard=None):
        guard_params = None
        if execution_guard is not None:
            guard_params = self._execution_params(execution_guard)
            self.register_execution_guard(execution_guard)
        mutation = GraphMutation.model_validate(mutation.model_dump())
        checksum = digest(mutation)
        marker = self.marker(mutation.operation_id)
        if marker:
            if marker["checksum"] != checksum:
                raise ConflictError("Operation ID reused with changed graph payload")
            return marker
        if (
            len(mutation.assertions)
            + len(mutation.decisions)
            + len(mutation.purge_record_ids or [])
            > self.maximum_scoped_updates_per_operation
        ):
            raise ResourceLimitError(
                "FalkorDB assertion/review/purge mutation exceeds the qualified 32-update query bound; "
                "submit separately checkpointed operations"
            )
        if not (
            mutation.entities
            or mutation.assertions
            or mutation.decisions
            or mutation.records
            or mutation.purge_record_ids
        ):
            raise ValidationFailure("Empty graph mutations are forbidden")
        if len({e.id for e in mutation.entities}) != len(mutation.entities) or len(
            {a.id for a in mutation.assertions}
        ) != len(mutation.assertions):
            raise ValidationFailure("Duplicate identifiers in graph operation")
        record_ids = [record.id for record in mutation.records or []]
        purge_ids = mutation.purge_record_ids or []
        if (
            len(set(record_ids)) != len(record_ids)
            or len(set(purge_ids)) != len(purge_ids)
            or set(record_ids) & set(purge_ids)
            or any(not isinstance(value, str) or not 1 <= len(value) <= 256 for value in purge_ids)
            or len({decision.id for decision in mutation.decisions}) != len(mutation.decisions)
        ):
            raise ValidationFailure("Duplicate or invalid record identifiers in graph operation")
        # Existing immutable-equal candidates may be observed by a different extraction.
        # The graph-head revision check fences the read/compare/write sequence.
        existing_assertions = {
            a["id"]: AssertionRecord.model_validate(a)
            for a in (
                self.assertions_by_ids([a.id for a in mutation.assertions])
                if mutation.assertions
                else []
            )
        }
        for a in mutation.assertions:
            if a.id in existing_assertions and existing_assertions[a.id] != a:
                raise ConflictError("Immutable assertion identity conflicts")
        existing_entities = {
            e["id"]: e for e in self.entities_by_ids([e.id for e in mutation.entities])
        }
        for e in mutation.entities:
            if e.id in existing_entities and existing_entities[e.id] != e.model_dump():
                raise ConflictError("Immutable entity identity conflicts")
        new_ids = {e.id for e in mutation.entities}
        required = sorted(
            {i for a in mutation.assertions for i in (a.subject_id, a.object_id) if i is not None}
            - new_ids
        )
        params = {
            "revision": mutation.expected_revision,
            "op": mutation.operation_id,
            "checksum": checksum,
            "required": required,
            "assertions": [a.id for a in mutation.assertions if a.id not in existing_assertions],
            "decisions": [d.id for d in mutation.decisions],
            "records": record_ids,
            "purges": purge_ids,
        }
        # Every cardinality check precedes all writes. Aggregation preserves one
        # row for empty lists, so entity-only operations still create a marker.
        clauses = [
            "MATCH (h:GraphHead {id:'head'}) WHERE h.revision=$revision AND h.state='draft'",
            "OPTIONAL MATCH (e:Entity) WHERE e.id IN $required",
            "WITH h,collect(e.id) AS found WHERE size(found)=size($required)",
            "OPTIONAL MATCH (a:Assertion) WHERE a.id IN $assertions",
            "WITH h,count(a) AS collisions WHERE collisions=0",
            "OPTIONAL MATCH (d:Assertion) WHERE d.id IN $decisions",
            "WITH h,collect(d.id) AS decisions WHERE size(decisions)=size($decisions)",
            "OPTIONAL MATCH (r:KnowledgeRecord) WHERE r.id IN $records",
            "WITH h,count(r) AS record_collisions WHERE record_collisions=0",
            "OPTIONAL MATCH (p:KnowledgeRecord) WHERE p.id IN $purges",
            "WITH h,collect(p.id) AS purges WHERE size(purges)=size($purges)",
        ]
        if guard_params is not None:
            params.update(guard_params)
            clauses[1:1] = [
                "MATCH (f:ExecutionFence {id:$execution_guard_id}) WHERE "
                "f.fence=$execution_guard_fence AND f.owner=$execution_guard_owner "
                "AND timestamp()+$execution_guard_margin<$execution_guard_lease_until "
                "AND timestamp()+$execution_guard_margin<f.lease_until "
                "AND abs(timestamp()-$execution_guard_issued_at)<=$execution_guard_skew WITH h",
            ]
        for i, entity in enumerate(mutation.entities):
            params[f"entity{i}"] = entity.model_dump()
            clauses.append(
                f"MERGE (e{i}:Entity {{id:$entity{i}.id}}) ON CREATE SET e{i}.label=$entity{i}.label,e{i}.kind=$entity{i}.kind"
            )
        for i, assertion in enumerate(mutation.assertions):
            if assertion.id in existing_assertions:
                continue
            properties = assertion.model_dump(mode="json", exclude_none=True)
            for name in ("qualifiers", "validity", "support_groups"):
                if name in properties:
                    properties[name + "_json"] = json.dumps(
                        properties.pop(name),
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
            params[f"assertion{i}"] = properties
            clauses.extend(
                [
                    f"WITH h MATCH (s{i}:Entity {{id:$assertion{i}.subject_id}})",
                    f"CREATE (a{i}:Assertion) SET a{i}=$assertion{i}",
                    f"CREATE (s{i})-[:HAS_ASSERTION]->(a{i})",
                ]
            )
            if assertion.object_id:
                clauses.extend(
                    [
                        f"WITH h,s{i},a{i} MATCH (o{i}:Entity {{id:$assertion{i}.object_id}})",
                        f"CREATE (a{i})-[:OBJECT]->(o{i})",
                    ]
                )
                if permits_positive_shortcut(assertion):
                    clauses.append(
                        f"CREATE (s{i})-[:RELATES {{assertion_id:$assertion{i}.id,predicate_uri:$assertion{i}.predicate_uri}}]->(o{i})"
                    )
        for i, record in enumerate(mutation.records or []):
            params[f"record{i}"] = record.model_dump()
            clauses.append(f"CREATE (r{i}:KnowledgeRecord) SET r{i}=$record{i}")
        for i, record_id in enumerate(purge_ids):
            params[f"purge{i}"] = record_id
            clauses.append(f"WITH h MATCH (p{i}:KnowledgeRecord {{id:$purge{i}}}) DELETE p{i}")
        for i, decision in enumerate(mutation.decisions):
            params[f"decision{i}"] = decision.model_dump()
            clauses.extend(
                [
                    f"WITH h MATCH (d{i}:Assertion {{id:$decision{i}.id}})",
                    f"CREATE (c{i}:CurationDecision {{operation_id:$op,assertion_id:$decision{i}.id,old_state:d{i}.state,state:$decision{i}.state,rationale:$decision{i}.rationale,actor_id:$decision{i}.actor_id}})",
                    f"SET d{i}.state=$decision{i}.state",
                ]
            )
        clauses.append(
            "WITH h SET h.revision=h.revision+1 CREATE (op:AppliedOperation {id:$op,checksum:$checksum,revision:h.revision}) RETURN op.revision"
        )
        self._rows("\n".join(clauses), params)
        marker = self.marker(mutation.operation_id)
        if marker is None or marker["checksum"] != checksum:
            raise ConflictError("Graph mutation preconditions failed; no completion marker")
        return marker

    def entities_by_ids(self, ids: list[str]):
        if not ids:
            return []
        if len(ids) > 400:
            raise ValidationFailure("Entity lookup exceeds bounded query budget")
        return [
            row[0].properties
            for row in self._rows(
                "MATCH (e:Entity) WHERE e.id IN $ids RETURN e ORDER BY e.id", {"ids": ids}
            )
        ]

    def raw_entities(self):
        rows = self._rows("MATCH (e:Entity) RETURN e ORDER BY e.id LIMIT 10001")
        if len(rows) > 10000:
            raise ResourceLimitError("Entity scan exceeds the initial release validation budget")
        return [row[0].properties for row in rows]

    @staticmethod
    def _assertion_properties(properties):
        value = dict(properties)
        for name in ("qualifiers", "validity", "support_groups"):
            encoded = value.pop(name + "_json", None)
            if encoded is not None:
                try:
                    value[name] = json.loads(encoded)
                except (TypeError, ValueError) as exc:
                    raise ValidationFailure(
                        "Stored assertion qualifier payload is invalid"
                    ) from exc
        return value

    def records_by_ids(self, ids: list[str]):
        """Trusted bounded lookup; runtime enforces record and supporting-source ACLs."""
        if not ids:
            return []
        if len(ids) > 200 or any(not isinstance(value, str) or not value for value in ids):
            raise ValidationFailure("Semantic record lookup exceeds bounded query contract")
        return [
            row[0].properties
            for row in self._rows(
                "MATCH (r:KnowledgeRecord) WHERE r.id IN $ids RETURN r ORDER BY r.id", {"ids": ids}
            )
        ]

    def records_page(self, *, kinds, cursor=None, limit=200):
        """Revision-pinned trusted scan; runtime authorizes every admitted record."""
        if (
            not isinstance(kinds, (list, tuple))
            or not 1 <= len(kinds) <= 200
            or any(not isinstance(kind, str) or not 1 <= len(kind) <= 128 for kind in kinds)
            or not 1 <= limit <= 200
        ):
            raise ValidationFailure("Semantic record page exceeds bounded query contract")
        head = self.head()
        fingerprint = digest({"graph": self.name, "head": head, "kinds": sorted(set(kinds))})
        after = ""
        if cursor:
            try:
                value = json.loads(cursor)
                if value["fingerprint"] != fingerprint or not isinstance(value["after"], str):
                    raise ValueError("Stale graph continuation")
                after = value["after"]
            except (ValueError, TypeError, KeyError) as exc:
                raise ConflictError("Semantic record continuation is stale or invalid") from exc
        rows = self._rows(
            "MATCH (r:KnowledgeRecord) WHERE r.kind IN $kinds AND r.id>$after "
            "RETURN r ORDER BY r.id LIMIT $limit",
            {"kinds": list(kinds), "after": after, "limit": limit + 1},
        )
        if self.head() != head:
            raise ConflictError("Graph changed during semantic record scan")
        items = [row[0].properties for row in rows]
        return dict(
            items=items[:limit],
            complete=len(items) <= limit,
            next_cursor=json.dumps({"fingerprint": fingerprint, "after": items[limit - 1]["id"]})
            if len(items) > limit
            else None,
            snapshot_id=fingerprint,
            consistency="generation" if head["state"] == "sealed" else "revision",
        )

    def adjacent_assertions(self, *, entity_ids, states, limit=200, authorized_document_ids=None):
        """One bounded hop through assertion endpoints, including qualified claims."""
        if (
            not 1 <= len(entity_ids) <= 200
            or not 1 <= limit <= 200
            or not states
            or len(states) > 7
            or any(not isinstance(value, str) or not value for value in entity_ids)
        ):
            raise ValidationFailure("Assertion adjacency exceeds bounded query contract")
        head = self.head()
        if authorized_document_ids is not None and (
            not isinstance(authorized_document_ids, list)
            or len(authorized_document_ids) > 20000
            or any(not isinstance(id, str) or not id for id in authorized_document_ids)
        ):
            raise ValidationFailure("Graph source authorization scope exceeds its budget")
        authorization = (
            "AND size(a.document_ids) > 0 AND all(d IN a.document_ids WHERE d IN $documents) "
            if authorized_document_ids is not None
            else ""
        )
        rows = self._rows(
            "MATCH (a:Assertion) WHERE a.state IN $states "
            + authorization
            + "AND (a.subject_id IN $ids OR a.object_id IN $ids) RETURN a ORDER BY a.id LIMIT $limit",
            {
                "states": states,
                "ids": entity_ids,
                "limit": limit,
                **(
                    {"documents": authorized_document_ids}
                    if authorized_document_ids is not None
                    else {}
                ),
            },
        )
        if self.head() != head:
            raise ConflictError("Graph changed during assertion adjacency query")
        return [self._assertion_properties(row[0].properties) for row in rows]

    def scoped_assertions(self, *, subject_id, page_type, authorized_document_ids, limit=200):
        if page_type not in ("source", "entity") or not subject_id or not 1 <= limit <= 200:
            raise ValidationFailure("Invalid bounded wiki assertion scope")
        if not isinstance(authorized_document_ids, list) or len(authorized_document_ids) > 20000:
            raise ValidationFailure("Wiki source authorization scope exceeds its budget")
        head = self.head()
        selection = (
            "$subject IN a.document_ids"
            if page_type == "source"
            else "(a.subject_id = $subject OR a.object_id = $subject)"
        )
        rows = self._rows(
            "MATCH (a:Assertion) WHERE a.state IN $states AND size(a.document_ids) > 0 "
            "AND all(d IN a.document_ids WHERE d IN $documents) AND "
            + selection
            + " RETURN a ORDER BY a.id LIMIT $limit",
            {
                "states": ["policy_approved", "human_verified"],
                "subject": subject_id,
                "documents": authorized_document_ids,
                "limit": limit + 1,
            },
        )
        if self.head() != head:
            raise ConflictError("Graph changed during wiki scope query")
        return {
            "items": [self._assertion_properties(r[0].properties) for r in rows[:limit]],
            "complete": len(rows) <= limit,
        }

    def assertions(
        self, *, states: list[str] | None = None, limit: int = 1000, require_complete: bool = False
    ):
        if not 1 <= limit <= 10000:
            raise ValidationFailure("Assertion scan exceeds bounded query budget")
        rows = self._rows(
            "MATCH (a:Assertion) WHERE a.state IN $states RETURN a ORDER BY a.id LIMIT $limit",
            {
                "states": states or ["policy_approved", "human_verified"],
                "limit": limit + 1 if require_complete else limit,
            },
        )
        if require_complete and len(rows) > limit:
            raise ResourceLimitError(
                "Complete assertion validation exceeds the configured release budget; partition this corpus"
            )
        return [self._assertion_properties(row[0].properties) for row in rows]

    def assertions_by_ids(self, ids: list[str]):
        if not 1 <= len(ids) <= 200:
            raise ValidationFailure("Assertion lookup exceeds bounded query budget")
        return [
            self._assertion_properties(row[0].properties)
            for row in self._rows("MATCH (a:Assertion) WHERE a.id IN $ids RETURN a", {"ids": ids})
        ]

    def assertions_page(self, *, states, cursor=None, limit=200):
        """Internal complete scan pinned to one graph revision; caller authorizes rows."""
        import json

        if not 1 <= limit <= 200 or not states:
            raise ValidationFailure("Assertion page exceeds its query contract")
        head = self.head()
        fingerprint = digest({"graph": self.name, "head": head, "states": sorted(states)})
        after = ""
        if cursor:
            try:
                value = json.loads(cursor)
                if value["fingerprint"] != fingerprint or not isinstance(value["after"], str):
                    raise ValueError("Stale graph continuation")
                after = value["after"]
            except (ValueError, TypeError, KeyError) as exc:
                raise ConflictError("Assertion continuation is stale or invalid") from exc
        rows = self._rows(
            "MATCH (a:Assertion) WHERE a.state IN $states AND a.id>$after "
            "RETURN a ORDER BY a.id LIMIT $limit",
            {"states": states, "after": after, "limit": limit + 1},
        )
        if self.head() != head:
            raise ConflictError("Graph changed during assertion scan")
        items = [self._assertion_properties(row[0].properties) for row in rows]
        return dict(
            items=items[:limit],
            complete=len(items) <= limit,
            next_cursor=json.dumps({"fingerprint": fingerprint, "after": items[limit - 1]["id"]})
            if len(items) > limit
            else None,
            snapshot_id=fingerprint,
            consistency="generation" if head["state"] == "sealed" else "revision",
        )

    def supporting_assertions(
        self, *, document_ids=None, authorized_scope, states, cursor=None, limit=100
    ):
        """Filter source scope and all supporting ACLs before result admission."""
        if not 1 <= limit <= 200 or len(authorized_scope) > 20000:
            raise ValidationFailure("Supporting graph query exceeds its partition budget")
        head = self.head()
        fingerprint = digest(
            {
                "graph": self.name,
                "head": head,
                "documents": document_ids,
                "authorized": sorted(authorized_scope),
                "states": sorted(states),
            }
        )
        after = ""
        if cursor:
            import json

            try:
                value = json.loads(cursor)
                if value["fingerprint"] != fingerprint:
                    raise ValueError("Graph or authorization changed")
                after = value["after"]
                if not isinstance(after, str):
                    raise ValueError("Invalid continuation")
            except (ValueError, TypeError, KeyError) as exc:
                raise ConflictError("Graph continuation is stale or invalid") from exc
        rows = self._rows(
            "MATCH (a:Assertion) WHERE a.state IN $states AND a.id>$after "
            "AND size(a.document_ids)>0 "
            "AND all(d IN a.document_ids WHERE d IN $authorized) "
            "AND ($all_documents OR any(d IN a.document_ids WHERE d IN $documents)) "
            "RETURN a ORDER BY a.id LIMIT $limit",
            {
                "states": states,
                "after": after,
                "authorized": list(authorized_scope),
                "all_documents": document_ids is None,
                "documents": document_ids or [],
                "limit": limit + 1,
            },
        )
        if self.head() != head:
            raise ConflictError("Graph changed during supporting query; retry")
        values = [self._assertion_properties(row[0].properties) for row in rows]
        import json

        return {
            "items": values[:limit],
            "complete": len(values) <= limit,
            "next_cursor": json.dumps(
                {"fingerprint": fingerprint, "after": values[limit - 1]["id"]}
            )
            if len(values) > limit
            else None,
            "snapshot_id": fingerprint,
            "consistency": "generation" if head["state"] == "sealed" else "revision",
        }

    def seal(self, *, expected_revision: int):
        rows = self._rows(
            "MATCH (h:GraphHead {id:'head'}) WHERE h.revision=$revision AND h.state='draft' SET h.state='sealed' RETURN h.revision",
            {"revision": expected_revision},
        )
        if len(rows) != 1:
            raise ConflictError("Cannot seal a stale or immutable graph")
        return self.head()

    def clone(self, name: str):
        if self.head()["state"] != "sealed":
            raise ConflictError("Only sealed graphs may be cloned")
        result = FalkorGraph(self.url, name)
        self.graph.copy(result.name)
        return result

    def open_draft(self):
        # A graph records its birth identity. A copied graph can be opened only
        # once; a sealed original can never be reopened under the same name.
        rows = self._rows(
            "MATCH (h:GraphHead {id:'head'}) WHERE h.state='sealed' AND (h.birth IS NULL OR h.birth<>$name) SET h.state='draft',h.birth=$name RETURN h.revision",
            {"name": self.name},
        )
        if len(rows) != 1:
            raise ConflictError("Only a fresh clone may become an authoring draft")

    def backup(self) -> bytes:
        data = Redis.from_url(self.url, decode_responses=False).dump(self.name)
        if data is None:
            raise ValidationFailure("Graph disappeared before backup")
        return data

    def restore(self, name: str, data: bytes):
        graph = FalkorGraph(self.url, name)
        Redis.from_url(self.url, decode_responses=False).restore(name, 0, data, replace=False)
        graph.head()
        return graph

    def delete(self):
        self.graph.delete()
