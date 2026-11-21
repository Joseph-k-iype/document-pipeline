"""Typed metadata snapshots, separate from semantic payloads and authorization."""

from collections.abc import Mapping
from typing import Annotated, Literal

from chunk_embed.contracts import Contract
from chunk_embed.metadata import ChunkVector, LifecycleRecord, SemanticRun
from chunk_embed.provenance import (
    DocumentSection,
    ExternalServiceCall,
    ProvenanceEdge,
    RunItem,
    SectionFingerprint,
    SourceRecord,
)
from pydantic import Field, model_validator


class OntologyVersion(LifecycleRecord):
    record_type: Literal["ontology_version"] = "ontology_version"
    ontology_version_id: str
    content_sha256: str
    artifact_ref: str | None = None
    imports: tuple[str, ...] = ()
    class_uris: tuple[str, ...] | None = None


class ReferenceData(LifecycleRecord):
    record_type: Literal["reference_data"] = "reference_data"
    dataset_id: str
    version: str
    content_sha256: str
    schema_ref: str
    artifact_ref: str
    provenance_refs: tuple[str, ...] = ()
    permitted_use_refs: tuple[str, ...] = ()


class EntitlementDefinition(LifecycleRecord):
    record_type: Literal["entitlement_definition"] = "entitlement_definition"
    authority_ref: str
    policy_revision: str
    resource_refs: tuple[str, ...] = ()
    actions: tuple[str, ...] = ()
    conditions_ref: str | None = None


class StageOutcome(Contract):
    stage: str
    state: Literal["complete", "failed", "unknown"]
    attempt_ref: str | None = None


class KGRun(LifecycleRecord):
    record_type: Literal["kg_run"] = "kg_run"
    strategy: str
    state: Literal["running", "complete", "partial", "failed", "cancelled"] = "running"
    input_ids: tuple[str, ...] = ()
    output_ids: tuple[str, ...] = ()
    context_ids: tuple[str, ...] = ()
    config_digest: str | None = None
    plan_ref: str | None = None
    stopping_reason: str | None = None
    calls: int = Field(default=0, ge=0)
    budgets: Mapping[str, int | float] = Field(default_factory=dict)
    usage: Mapping[str, int | float] = Field(default_factory=dict)
    stage_outcomes: tuple[StageOutcome, ...] = ()
    issue_refs: tuple[str, ...] = ()
    receipt_refs: tuple[str, ...] = ()


class KGDelta(LifecycleRecord):
    record_type: Literal["_kg_delta"] = "_kg_delta"
    graph_id: str
    baseline_revision: int = Field(ge=0)
    result_digest: str
    mutation_digest: str
    affected_ids: tuple[str, ...] = ()
    change_ref: str | None = None
    state: Literal["proposed", "applied", "failed", "unknown"] = "proposed"
    receipt_ref: str | None = None
    approval_refs: tuple[str, ...] = ()


class GraphNode(LifecycleRecord):
    record_type: Literal["graph_node"] = "graph_node"
    node_id: str
    node_kind: str = "entity"
    class_uris: tuple[str, ...] = ()
    source_ids: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    graph_revision: int | None = None
    state: Literal["candidate", "materialized"] = "candidate"


class GraphEdge(LifecycleRecord):
    record_type: Literal["graph_edge"] = "graph_edge"
    edge_id: str
    subject_id: str
    object_id: str | None = None
    predicate_uri: str
    assertion_ref: str
    qualifiers_digest: str | None = None
    evidence_refs: tuple[str, ...] = ()
    graph_revision: int | None = None
    state: Literal["candidate", "materialized"] = "candidate"


class MetricDefinition(LifecycleRecord):
    record_type: Literal["metric_definition"] = "metric_definition"
    name: str
    meaning: str
    scorer_revision: str
    unit: str = "ratio"
    aggregation: Literal["mean", "sum", "count", "micro", "macro"] = "mean"
    direction: Literal["higher", "lower", "neutral"] = "higher"
    threshold: float | None = None


class MetricResult(Contract):
    metric_id: str
    value: float
    denominator: int = Field(ge=0)
    failures: int = Field(default=0, ge=0)


class EvalRun(LifecycleRecord):
    record_type: Literal["eval_run"] = "eval_run"
    target_ref: str
    target_digest: str
    dataset_ref: str
    dataset_revision: str
    label_revision: str
    scorer_revision: str
    judge_ref: str | None = None
    results: tuple[MetricResult, ...] = ()
    state: Literal["complete", "partial", "failed"] = "complete"
    usage_ref: str | None = None


class ReviewItem(LifecycleRecord):
    record_type: Literal["review_item"] = "review_item"
    target_ref: str
    target_digest: str
    assessment_refs: tuple[str, ...] = ()
    issue_refs: tuple[str, ...] = ()
    assignee_ref: str | None = None
    state: Literal["open", "in_review", "resolved", "superseded"] = "open"
    decision_refs: tuple[str, ...] = ()


class RunIssue(LifecycleRecord):
    record_type: Literal["run_issue"] = "run_issue"
    code: str
    stage: str
    severity: Literal["info", "warning", "error"] = "error"
    affected_refs: tuple[str, ...] = ()
    retryable: bool = False
    state: Literal["open", "resolved", "superseded"] = "open"
    resolution_ref: str | None = None


class Approval(LifecycleRecord):
    record_type: Literal["approval"] = "approval"
    target_ref: str
    target_digest: str
    decision: Literal["approved", "rejected", "revoked"]
    authority_ref: str
    policy_revision: str
    approving_actor_ref: str
    method: Literal["human", "policy"]
    supersedes_ref: str | None = None


class StoreKeyMap(LifecycleRecord):
    record_type: Literal["store_key_map"] = "store_key_map"
    object_id: str
    object_version: str
    store_ref: str
    namespace: str
    key_ref: str
    storage_version: str
    store_durable: bool = False
    receipt_ref: str


class UserFeedback(LifecycleRecord):
    record_type: Literal["user_feedback"] = "user_feedback"
    target_ref: str
    target_version: str
    feedback_actor_ref: str
    category: Literal["correctness", "missing", "identity", "evidence", "other"]
    rating: float | None = Field(default=None, ge=0, le=5)
    correction_ref: str | None = None
    comment_ref: str | None = None


_CLASSES = (
    OntologyVersion,
    ReferenceData,
    EntitlementDefinition,
    RunItem,
    ExternalServiceCall,
    SourceRecord,
    DocumentSection,
    SectionFingerprint,
    SemanticRun,
    ChunkVector,
    KGRun,
    KGDelta,
    GraphNode,
    GraphEdge,
    MetricDefinition,
    EvalRun,
    ReviewItem,
    RunIssue,
    Approval,
    StoreKeyMap,
    UserFeedback,
)
METADATA_TYPES = {c.model_fields["record_type"].default: c for c in _CLASSES}
Record = Annotated[
    OntologyVersion
    | ReferenceData
    | EntitlementDefinition
    | RunItem
    | ExternalServiceCall
    | SourceRecord
    | DocumentSection
    | SectionFingerprint
    | SemanticRun
    | ChunkVector
    | KGRun
    | KGDelta
    | GraphNode
    | GraphEdge
    | MetricDefinition
    | EvalRun
    | ReviewItem
    | RunIssue
    | Approval
    | StoreKeyMap
    | UserFeedback,
    Field(discriminator="record_type"),
]


class MetadataBundle(Contract):
    schema_version: Literal["1.0"] = "1.0"
    records: tuple[Record, ...] = ()
    edges: tuple[ProvenanceEdge, ...] = ()

    def legacy_provenance_records(self):
        """Projection accepted by prior provenance readers, retaining original IDs."""
        return tuple(
            r
            for r in self.records
            if r.record_type
            in {
                "run_item",
                "external_service_call",
                "source_record",
                "document_section",
                "section_fingerprint",
            }
        )

    def authorized_dump(self, *, context, authorize):
        from .errors import SecurityPolicyError

        for record in self.records:
            if (
                record.tenant_id not in (None, context.tenant_id)
                or authorize("serialize", record) is not True
            ):
                raise SecurityPolicyError("Current metadata serialization denied")
        return self.model_dump(mode="json")

    @model_validator(mode="before")
    @classmethod
    def aliases(cls, value):
        if isinstance(value, dict):
            value = {
                **value,
                "records": [
                    {**r, "record_type": "chunk_vector"}
                    if isinstance(r, dict) and r.get("record_type") == "chunck_vector"
                    else r
                    for r in value.get("records", ())
                ],
            }
        return value

    @model_validator(mode="after")
    def unique(self):
        ids = [r.id for r in self.records]
        if len(ids) != len(set(ids)):
            raise ValueError("metadata snapshot IDs must be unique")
        return self
