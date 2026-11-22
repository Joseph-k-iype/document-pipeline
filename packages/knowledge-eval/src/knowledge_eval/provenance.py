"""Typed evaluation metadata and bounded, reference-only lineage."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field, JsonValue, TypeAdapter, model_validator

from .base import Contract, new_id, utc_now
from .contracts import MetricDefinition, MetricObservation


class EvaluationContext(Contract):
    run_id: str = Field(default_factory=new_id)
    operation_id: str = Field(default_factory=new_id)
    attempt_id: str = Field(default_factory=new_id)
    parent_run_id: str | None = None
    parent_operation_id: str | None = None
    rerun_of: str | None = None
    tenant_id: str | None = None
    workspace_id: str | None = None
    corpus_id: str | None = None
    actor_ref: str | None = None
    policy_ref: str | None = None
    trace_id: str | None = None
    span_id: str | None = None


class Record(Contract):
    id: str = Field(default_factory=new_id)
    logical_id: str | None = None
    revision: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    context: EvaluationContext = Field(default_factory=EvaluationContext)
    origin: Literal["observed", "host_declared", "imported"] = "observed"


class ExecutionRecord(Record):
    record_type: Literal["evaluation_execution"] = "evaluation_execution"
    started_at: datetime
    completed_at: datetime | None = None
    duration_seconds: float = Field(default=0, ge=0)
    status: Literal["running", "complete", "partial", "failed", "cancelled"] = "running"
    stopping_reason: str | None = None
    suite_digest: str
    sdk_version: str = "0.1.0"
    python_version: str
    code_revision: str | None = None
    budgets: dict[str, JsonValue] = Field(default_factory=dict)


class InputManifest(Record):
    record_type: Literal["input_manifest"] = "input_manifest"
    case_id: str
    dataset_id: str
    dataset_revision: str
    snapshot_id: str
    snapshot_revision: str
    snapshot_digest: str
    producer: dict[str, JsonValue] = Field(default_factory=dict)
    coverage: dict[str, JsonValue] | None = None
    ontology_digest: str | None = None
    upstream_manifest_refs: tuple[str, ...] = ()
    missing_refs: tuple[str, ...] = ()


class InputItem(Record):
    record_type: Literal[
        "source", "entity", "claim", "evidence", "upstream", "reference_entity", "reference_claim"
    ]
    case_id: str
    original_id: str
    content_digest: str | None = None
    content_sha256: str | None = None
    original_record_type: str | None = None
    original_namespace: str | None = None
    source_version: str | None = None
    source_ref: str | None = None
    start: int | None = None
    end: int | None = None
    artifact_ref: str | None = None


class ReferenceManifest(Record):
    record_type: Literal["reference_manifest"] = "reference_manifest"
    case_id: str
    label_id: str
    label_revision: str
    label_digest: str
    exhaustive: bool
    scope_entity_ids: tuple[str, ...] | None = None
    scope_claim_ids: tuple[str, ...] | None = None
    reviewed_scope_ref: str | None = None
    alignment_revision: str
    annotation_schema: str
    review_status: str
    review_refs: tuple[str, ...] = ()


class MetricDefinitionRecord(Record):
    record_type: Literal["metric_definition"] = "metric_definition"
    definition: MetricDefinition
    config_digest: str


class MetricExecution(Record):
    record_type: Literal["metric_execution"] = "metric_execution"
    metric_ref: str
    case_id: str
    input_refs: tuple[str, ...] = ()
    observation_refs: tuple[str, ...] = ()
    judge_call_refs: tuple[str, ...] = ()
    started_at: datetime
    completed_at: datetime
    duration_seconds: float = Field(ge=0)
    status: Literal["assessed", "unassessed", "failed", "cancelled"]
    reason_code: str | None = None
    budget_consumption: dict[str, JsonValue] = Field(default_factory=dict)


class JudgeCall(Record):
    record_type: Literal["judge_call"] = "judge_call"
    metric_execution_ref: str
    provider: str
    model: str
    model_revision: str | None = None
    revision_status: Literal["pinned", "reported", "unavailable"] = "unavailable"
    prompt_revision: str
    rubric_revision: str
    output_schema_revision: str
    request_digest: str
    context_refs: tuple[str, ...] = ()
    context_digest: str
    context_policy: dict[str, JsonValue] = Field(default_factory=dict)
    truncated: bool = False
    generation_settings: dict[str, JsonValue] = Field(default_factory=dict)
    request_id: str | None = None
    previous_attempt_ref: str | None = None
    reused_from_ref: str | None = None
    started_at: datetime
    completed_at: datetime
    duration_seconds: float = Field(ge=0)
    outcome: Literal["success", "failed", "denied", "cancelled"]
    reason_code: str | None = None
    response_digest: str | None = None
    response_artifact_ref: str | None = None
    request_artifact_ref: str | None = None
    usage: dict[str, float] = Field(default_factory=dict)
    usage_complete: bool = False


class ObservationRecord(Record):
    record_type: Literal["observation"] = "observation"
    case_id: str
    metric_id: str
    metric_execution_ref: str
    observation: MetricObservation


class AggregateRecord(Record):
    record_type: Literal["aggregate"] = "aggregate"
    metric_id: str
    slice: str | None = None
    value: float | None = None
    denominator: int = Field(default=0, ge=0)
    counts: dict[str, float] = Field(default_factory=dict)
    assessed: int = Field(default=0, ge=0)
    unassessed: int = Field(default=0, ge=0)
    failed: int = Field(default=0, ge=0)
    contributing_refs: tuple[str, ...] = ()
    reducer_ref: str


class IssueRecord(Record):
    record_type: Literal["issue"] = "issue"
    subject_ref: str
    reason_code: str


class ArtifactRecord(Record):
    record_type: Literal["artifact"] = "artifact"
    artifact_kind: str
    content_sha256: str
    size_bytes: int = Field(ge=0)
    media_type: str = "application/json"
    artifact_schema: str | None = None
    storage_ref: str | None = None
    destination_ref: str | None = None
    receipt_ref: str | None = None
    outcome: Literal["returned_only", "persisted", "failed", "unknown"] = "returned_only"


class ComparisonRecord(Record):
    record_type: Literal["comparison"] = "comparison"
    candidate_ref: str
    baseline_ref: str
    configuration_digest: str
    comparable: bool
    reasons: tuple[str, ...] = ()
    threshold_digest: str
    metric_deltas: dict[str, float | None] = Field(default_factory=dict)


ProvenanceRecord = Annotated[
    ExecutionRecord
    | InputManifest
    | InputItem
    | ReferenceManifest
    | MetricDefinitionRecord
    | MetricExecution
    | JudgeCall
    | ObservationRecord
    | AggregateRecord
    | IssueRecord
    | ArtifactRecord
    | ComparisonRecord,
    Field(discriminator="record_type"),
]
RECORD_ADAPTER = TypeAdapter(ProvenanceRecord)


class LineageEdge(Contract):
    subject: str
    relation: Literal["used", "generated_by", "derived_from", "evaluates", "compared_with"]
    target: str


class LineageResult(Contract):
    records: tuple[ProvenanceRecord, ...]
    edges: tuple[LineageEdge, ...]
    missing_refs: tuple[str, ...] = ()
    truncated: bool = False


class EvaluationProvenance(Contract):
    id: str = Field(default_factory=new_id)
    execution: ExecutionRecord
    records: tuple[ProvenanceRecord, ...] = ()
    edges: tuple[LineageEdge, ...] = ()
    completeness: Literal["complete", "partial", "unknown"] = "unknown"
    missing_refs: tuple[str, ...] = ()
    durability: Literal["returned_only", "persisted", "partial"] = "returned_only"

    @model_validator(mode="after")
    def identities(self):
        seen: dict[str, Record] = {}
        for record in (self.execution, *self.records):
            if record.id in seen and seen[record.id] != record:
                raise ValueError("Conflicting immutable provenance identity")
            seen[record.id] = record
            for field in ("tenant_id", "workspace_id", "corpus_id"):
                value = getattr(record.context, field)
                if value is not None and value != getattr(self.execution.context, field):
                    raise PermissionError("Provenance crosses declared scope")
        if self.completeness == "complete" and self.missing_refs:
            raise ValueError("Missing provenance cannot be complete")
        return self

    def lineage(self, subject_ref: str, max_depth: int = 8, max_nodes: int = 1000):
        if max_depth < 0 or max_nodes < 1:
            raise ValueError("Lineage bounds must be nonnegative depth and positive nodes")
        index = {r.id: r for r in (self.execution, *self.records)}
        adjacency: dict[str, list[LineageEdge]] = {}
        for edge in self.edges:
            adjacency.setdefault(edge.subject, []).append(edge)
        visited: set[str] = set()
        queue = [(subject_ref, 0)]
        nodes, edges, missing = [], [], []
        truncated = False
        while queue:
            current, depth = queue.pop(0)
            if current in visited:
                continue
            if len(visited) >= max_nodes:
                truncated = True
                break
            visited.add(current)
            record = index.get(current)
            if record is None:
                missing.append(current)
            else:
                nodes.append(record)
            children = adjacency.get(current, [])
            if depth == max_depth:
                truncated |= any(e.target not in visited for e in children)
                continue
            edges.extend(children)
            queue.extend((e.target, depth + 1) for e in children)
        return LineageResult(
            records=tuple(nodes),
            edges=tuple(dict.fromkeys(edges)),
            missing_refs=tuple(missing),
            truncated=truncated,
        )

    def compose(self, *upstream: EvaluationProvenance):
        records = {r.id: r for r in (self.execution, *self.records)}
        edges = list(self.edges)
        missing = set(self.missing_refs)
        states = {self.completeness}
        for original in upstream:
            bundle = EvaluationProvenance.model_validate(original.model_dump())
            for record in (bundle.execution, *bundle.records):
                for field in ("tenant_id", "workspace_id", "corpus_id"):
                    scope = getattr(record.context, field)
                    if scope is not None and scope != getattr(self.execution.context, field):
                        raise PermissionError("Provenance crosses declared scope")
                if record.id in records and records[record.id] != record:
                    raise ValueError("Conflicting immutable provenance identity")
                records[record.id] = record
            edges.extend(bundle.edges)
            states.add(bundle.completeness)
            missing.update(bundle.missing_refs)
        records.pop(self.execution.id)
        completeness = (
            "partial"
            if missing or "partial" in states
            else ("unknown" if "unknown" in states else "complete")
        )
        return EvaluationProvenance(
            **{
                **self.model_dump(),
                "execution": self.execution,
                "records": tuple(records.values()),
                "edges": tuple(dict.fromkeys(edges)),
                "missing_refs": tuple(sorted(missing)),
                "completeness": completeness,
            }
        )
