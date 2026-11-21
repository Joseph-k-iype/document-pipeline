"""Durable fenced intent/receipt protocol around authoritative graph markers.

Graph acknowledgements can outlive source permission or SQL ownership. Such
uncertain effects retain their immutable intent and graph marker for recovery;
only a current owner and current admission may accept the operational receipt.
"""

from dataclasses import asdict

from ..errors import ConflictError, SecurityPolicyError
from ..identity import digest
from ..semantic import GraphMutation
from .artifacts import ArtifactStore
from .claims import WorkClaim
from .extensions import GraphAdapter
from .ledger import Ledger


class GraphWriter:
    def __init__(
        self,
        ledger: Ledger,
        artifacts: ArtifactStore,
        graph: GraphAdapter,
        tenant: str,
        *,
        claim=None,
        admission=None,
    ):
        self.ledger, self.artifacts, self.graph, self.tenant = ledger, artifacts, graph, tenant
        self.claim, self.admission = claim, admission

    def _authorize(self):
        if self.admission is not None and self.admission() is False:
            raise SecurityPolicyError("Current graph admission denied")
        if self.claim is None:
            return None
        value = self.claim() if callable(self.claim) else self.claim
        if value is None:
            raise ConflictError("Claimed graph write lost its execution guard")
        claim = WorkClaim.from_row(value)
        if claim.tenant_id != self.tenant:
            raise ConflictError("Graph execution claim belongs to another tenant")
        # Refresh the accepted SQL lease rather than trusting a token's original
        # expiry after heartbeat renewal. The sink independently checks this
        # finite snapshot and its monotonic execution fence inside its query.
        with self.ledger._write_transaction() as conn:
            row = self.ledger._claim_row(conn, claim)
            return WorkClaim.from_row(row)

    def _put(self, kind, id, payload, *, actor, parents=None):
        claim = self._authorize()
        if claim is None:
            return self.ledger.put(
                kind,
                id,
                payload,
                tenant=self.tenant,
                expected_revision=0,
                parents=parents,
                actor=actor,
            )
        return self.ledger.commit_claim(
            claim,
            records=[
                dict(
                    kind=kind,
                    id=id,
                    payload=payload,
                    tenant=self.tenant,
                    expected_revision=0,
                    parents=parents,
                )
            ],
            actor=actor,
        )[0]

    def apply(self, operation: GraphMutation, *, actor: str):
        operation = GraphMutation.model_validate(operation.model_dump())
        self._authorize()
        if self.claim is not None and not (
            getattr(self.graph, "supports_execution_guards", False) is True
            and callable(getattr(self.graph, "register_execution_guard", None))
        ):
            raise ConflictError("Graph adapter does not support atomic execution guards")
        checksum = digest(operation)
        intent = self.ledger.get("graph_intent", operation.operation_id, tenant=self.tenant)
        if intent and intent["payload"]["checksum"] != checksum:
            raise ConflictError("Operation ID already records a different immutable intent")
        if not intent:
            artifact = self.artifacts.put(
                operation.model_dump_json().encode(),
                tenant_id=self.tenant,
                kind="graph-operations",
                content_type="application/json",
            )
            # This admission happens AFTER the immutable sink acknowledgement.
            # A stale owner may retain an orphan blob; it cannot accept an intent.
            try:
                self._put(
                    "graph_intent",
                    operation.operation_id,
                    {
                        "checksum": checksum,
                        "graph": self.graph.name,
                        "operation": artifact.model_dump(),
                        "expected_revision": operation.expected_revision,
                        "approval_refs": operation.approval_refs,
                    },
                    actor=actor,
                )
            except ConflictError:
                self._authorize()
                winner = self.ledger.get("graph_intent", operation.operation_id, tenant=self.tenant)
                if (
                    not winner
                    or winner["payload"]["checksum"] != checksum
                    or winner["payload"]["graph"] != self.graph.name
                ):
                    raise
        elif intent["payload"]["graph"] != self.graph.name:
            raise ConflictError("Intent belongs to a different graph generation")
        claim = self._authorize()
        if claim is not None:
            guard = {**asdict(claim), "issued_at": self.ledger.clock()}
            self.graph.register_execution_guard(guard)
            # Registration is operational graph state, not mutation content or
            # revision. The same guard must also gate the actual fact query.
            self._authorize()
            marker = self.graph.apply(operation, execution_guard=guard)
        else:
            marker = self.graph.apply(operation)
        self._authorize()
        if marker["checksum"] != checksum:
            raise ConflictError("Authoritative graph marker disagrees with durable intent")
        receipt = self.ledger.get("graph_receipt", operation.operation_id, tenant=self.tenant)
        if not receipt:
            try:
                self._put(
                    "graph_receipt",
                    operation.operation_id,
                    {**marker, "graph": self.graph.name},
                    actor=actor,
                    parents=[operation.operation_id],
                )
            except ConflictError:
                self._authorize()
                winner = self.ledger.get(
                    "graph_receipt", operation.operation_id, tenant=self.tenant
                )
                if (
                    not winner
                    or winner["payload"]["checksum"] != checksum
                    or winner["payload"]["graph"] != self.graph.name
                ):
                    raise
        elif (
            receipt["payload"]["checksum"] != checksum
            or receipt["payload"]["graph"] != self.graph.name
        ):
            raise ConflictError("Accepted graph receipt disagrees with durable intent")
        return marker
