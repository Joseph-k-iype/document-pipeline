"""Audit collection with explicit persistence checkpoints and content-free failures."""

from __future__ import annotations

from asyncio import CancelledError
from typing import Protocol

from .errors import AuditPersistenceError, GovernanceError
from .provenance import (
    AuditEvent,
    ExecutionContext,
    MetadataRecord,
    ProvenanceBundle,
    ProvenanceEdge,
)


class AuditSink(Protocol):
    durable: bool

    def append(self, bundle: ProvenanceBundle) -> None: ...


class MemoryAuditSink:
    """Process-local test/inspection sink. It never claims durable persistence."""

    durable = False

    def __init__(self) -> None:
        self._events: dict[str, AuditEvent] = {}
        self.bundles: list[ProvenanceBundle] = []

    def append(self, bundle: ProvenanceBundle) -> None:
        for event in bundle.events:
            prior = self._events.get(event.id)
            if prior is not None and prior != event:
                raise AuditPersistenceError("audit event identifier conflicts", provenance=bundle)
        self._events.update((event.id, event) for event in bundle.events)
        self.bundles.append(bundle)

    def history(
        self, *, run_id: str | None = None, offset: int = 0, limit: int = 100
    ) -> list[dict]:
        if offset < 0 or not 1 <= limit <= 1000:
            raise ValueError("invalid pagination")
        values = [
            event.model_dump(mode="json")
            for event in self._events.values()
            if run_id is None or event.run_id == run_id
        ]
        return values[offset : offset + limit]


class AuditSession:
    """One run's normalized provenance. Call checkpoint before external side effects.

    A checkpoint means a sink accepted the complete snapshot transactionally. Only
    a sink declaring durable storage yields ``persisted``; no sink means no I/O.
    """

    def __init__(
        self,
        context: ExecutionContext | None = None,
        *,
        sink: AuditSink | None = None,
        bundle: ProvenanceBundle | None = None,
        require_durable: bool = False,
    ) -> None:
        if context is not None and bundle is not None and context != bundle.context:
            raise ValueError("bundle and session execution contexts differ")
        self.context = context or (bundle.context if bundle is not None else ExecutionContext())
        self.bundle = bundle or ProvenanceBundle(context=self.context)
        self.sink = sink
        self.require_durable = require_durable
        if require_durable and (sink is None or not sink.durable):
            raise GovernanceError(
                "a durable audit sink is required", stage="audit", provenance=self.bundle
            )

    def _running(self) -> None:
        if self.bundle.status != "running":
            raise ValueError("a terminal audit session cannot be reopened")

    def _update(self, **values) -> None:
        # model_copy bypasses validators; validate each immutable replacement instead.
        self.bundle = ProvenanceBundle.model_validate(
            {
                **{field: getattr(self.bundle, field) for field in type(self.bundle).model_fields},
                **values,
            }
        )

    def import_provenance(self, *upstream: ProvenanceBundle) -> None:
        """Atomically import evidence without adopting producer execution state.

        Identical identities are reusable; conflicting records/events or tenant
        scopes reject the entire batch before changing this session. Completeness
        is conservative: partial dominates unknown, which dominates complete.
        This does not persist, reconcile gaps, verify bytes or authorize access.
        """
        from .composition import compose_provenance

        self._running()
        if upstream:
            self.bundle = compose_provenance(self.bundle, *upstream)

    def record_related(self, *records: MetadataRecord) -> None:
        """Validate and attach the entire observation batch and its lineage atomically."""
        from .related import compose_related

        self._running()
        if records:
            self.bundle = compose_related(self.bundle, records)

    def event(
        self,
        event_type: str,
        *,
        subject_id: str | None = None,
        details: dict | None = None,
        parents: list[str] | None = None,
        operation_id: str | None = None,
    ) -> AuditEvent:
        self._running()
        from monitoring_audit.monitor import current_operation

        active = current_operation()
        details = dict(details or {})
        if active is not None and active.context.trace_id:
            details["trace_id"] = active.context.trace_id
            details["span_id"] = active.context.span_id
        event = AuditEvent(
            event_type=event_type,
            subject_id=subject_id,
            details=details or {},
            run_id=self.context.run_id,
            operation_id=operation_id or self.context.operation_id,
            attempt_id=self.context.attempt_id,
        )
        edges = tuple(
            ProvenanceEdge(parent_id=parent, child_id=event.id, relation="causes")
            for parent in (parents or [])
        )
        self._update(events=(*self.bundle.events, event), edges=(*self.bundle.edges, *edges))
        from monitoring_audit.integration import observe_provenance_event

        observe_provenance_event(event, self.context)
        return event

    def record(self, record: MetadataRecord) -> None:
        self._running()
        if not isinstance(record, MetadataRecord):
            raise ValueError("audit records must be typed provenance metadata")
        for prior in self.bundle.records:
            if prior.id == record.id:
                if prior != record:
                    raise ValueError("audit record identifier conflicts")
                return
        self._update(records=(*self.bundle.records, record))

    def edge(self, parent: str, child: str, relation: str) -> None:
        self._running()
        edge = ProvenanceEdge(parent_id=parent, child_id=child, relation=relation)
        if edge not in self.bundle.edges:
            self._update(edges=(*self.bundle.edges, edge))

    def checkpoint(self) -> None:
        if self.sink is None:
            return
        desired = "persisted" if self.sink.durable else "returned_only"
        self._update(durability=desired)
        try:
            self.sink.append(self.bundle)
        except Exception as exc:
            self._update(
                durability="partial",
                status="partial" if self.bundle.status == "complete" else self.bundle.status,
            )
            raise AuditPersistenceError(
                "audit persistence failed", stage="audit", provenance=self.bundle
            ) from exc

    def finish(
        self, status: str = "complete", *, output_ids: list[str] | None = None
    ) -> ProvenanceBundle:
        self._running()
        if status == "running":
            raise ValueError("finish requires a terminal status")
        if self.bundle.schema_version in {"1.1", "1.2"}:
            from .lineage import validate_lineage

            validate_lineage(self.bundle)
        self._update(status=status, output_ids=tuple(output_ids or ()))
        self.checkpoint()
        return self.bundle

    def fail(self, error: BaseException) -> None:
        # Preserve the original exception, including when its audit write also fails.
        # Do not copy str(error), request bodies, or arbitrary exception metadata.
        if self.bundle.status == "running" or (
            self.bundle.durability == "partial"
            and self.bundle.status not in {"failed", "cancelled"}
        ):
            self._update(status="running")
            safe_code = getattr(error, "code", None)
            details = {
                "error_code": safe_code if isinstance(safe_code, str) else type(error).__name__
            }
            cancelled = isinstance(error, CancelledError) or safe_code == "cancelled"
            occurrence = self.event(
                "operation.cancelled" if cancelled else "operation.failed", details=details
            )
            self.issue(
                details["error_code"], stage="processing", severity="error", occurrence=occurrence
            )
            self._update(status="cancelled" if cancelled else "failed")
        try:
            self.checkpoint()
        except AuditPersistenceError:
            pass
        try:
            setattr(error, "provenance", self.bundle)  # noqa: B010
        except (AttributeError, TypeError):
            pass

    def issue(self, code, *, stage, severity="error", occurrence, attempt_id=None, targets=()):
        """Record one SDK-observed issue per actual occurrence; never retain error text."""
        import re

        from .identity import identifier
        from .provenance import LineageReference, RunIssue

        safe_code = (
            code
            if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", code)
            else "processing_error"
        )
        identity = identifier("run-issue", occurrence.id, safe_code)
        issue = RunIssue(
            id=identity,
            issue_id=identity,
            created_at=occurrence.occurred_at,
            run_id=self.context.run_id,
            operation_id=occurrence.operation_id,
            attempt_id=attempt_id or occurrence.attempt_id,
            tenant_id=self.context.tenant_id,
            stage=stage,
            code=safe_code,
            severity=severity,
            targets=tuple(targets)
            or (LineageReference(identity=self.context.operation_id, kind="operation"),),
            occurrence_refs=(LineageReference(identity=occurrence.id, kind="event"),),
        )
        self.record_related(issue)
        return issue

    def recover_issues(self, issues, *, occurrence, resolution_refs=()):
        """Append immutable recovery evidence for explicitly successful work."""
        from .identity import identifier
        from .provenance import LineageReference

        successors = tuple(
            issue.model_copy(
                update={
                    "id": identifier("issue-recovery", issue.id, occurrence.id),
                    "created_at": occurrence.occurred_at,
                    "state": "recovered",
                    "supersedes_id": issue.id,
                    "resolution_refs": (
                        LineageReference(identity=occurrence.id, kind="event"),
                        *resolution_refs,
                    ),
                }
            )
            for issue in issues
            if issue.state == "open"
        )
        self.record_related(*successors)


class StageAuditSink:
    """Persist an inner stage without closing its enclosing run."""

    def __init__(self, sink, run_id):
        self.sink, self.durable, self.run_id = sink, sink.durable, run_id

    def append(self, bundle):
        self.sink.append(
            bundle.model_copy(update={"status": "running"})
            if bundle.context.run_id == self.run_id
            else bundle
        )
