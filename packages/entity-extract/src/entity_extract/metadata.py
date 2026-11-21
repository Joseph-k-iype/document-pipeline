"""Typed metadata snapshots, separate from semantic payloads and authorization."""

from collections.abc import Mapping
from typing import Annotated, Literal

from chunk_embed.contracts import Contract
from chunk_embed.metadata import ChunkVector, LifecycleRecord, SemanticRun
from chunk_embed.provenance import (
    DocumentSection,
    ExternalServiceCall,
    Interaction,
    LineageReference,
    ProvenanceEdge,
    RunIssue,
    RunItem,
    SectionFingerprint,
    SourceRecord,
    StoreKeyMap,
    UserFeedback,
)
from chunk_embed.related import references as related_references
from pydantic import Discriminator, Field, Tag, model_validator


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


class LegacyRunIssue(LifecycleRecord):
    """Historical extraction 1.0 issue projection."""

    schema_version: Literal["1.0"] = "1.0"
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


class LegacyStoreKeyMap(LifecycleRecord):
    """Historical extraction 1.0 materialization projection."""

    schema_version: Literal["1.0"] = "1.0"
    record_type: Literal["store_key_map"] = "store_key_map"
    object_id: str
    object_version: str
    store_ref: str
    namespace: str
    key_ref: str
    storage_version: str
    store_durable: bool = False
    receipt_ref: str


class LegacyUserFeedback(LifecycleRecord):
    """Historical extraction 1.0 feedback projection."""

    schema_version: Literal["1.0"] = "1.0"
    record_type: Literal["user_feedback"] = "user_feedback"
    target_ref: str
    target_version: str
    feedback_actor_ref: str
    category: Literal["correctness", "missing", "identity", "evidence", "other"]
    rating: float | None = Field(default=None, ge=0, le=5)
    correction_ref: str | None = None
    comment_ref: str | None = None


def metadata_references(record):
    """Typed protected neighbors, including immutable observation predecessors."""
    refs = related_references(record)
    previous = getattr(record, "supersedes_id", None)
    return (*refs, *((LineageReference(kind="record", identity=previous),) if previous else ()))


def legacy_projection(record):
    """Return an explicit 1.0 read projection; never rewrite a stored snapshot.

    Shared references and occurrence history remain authoritative on the original.
    Shapes that 1.0 cannot express fail rather than invent a value or receipt.
    """
    common = {
        name: getattr(record, name)
        for name in LifecycleRecord.model_fields
        if name not in {"schema_version", "logical_id", "revision", "previous_id"}
        and hasattr(record, name)
    }
    if isinstance(record, RunIssue):
        return LegacyRunIssue(
            **common,
            code=record.code,
            stage=record.stage,
            severity=record.severity,
            affected_refs=tuple(r.node_id for r in record.targets),
            state="open" if record.state == "open" else "resolved",
            resolution_ref=record.resolution_refs[0].node_id if record.resolution_refs else None,
        )
    if isinstance(record, UserFeedback):
        if (
            len(record.targets) != 1
            or record.targets[0].version is None
            or record.actor_ref is None
        ):
            raise ValueError("Legacy feedback requires one versioned target and an actor")
        if record.rating_label is not None or (
            record.rating_value is not None and not 0 <= record.rating_value <= 5
        ):
            raise ValueError("Legacy feedback cannot express this rating")
        return LegacyUserFeedback.model_validate(
            {
                **common,
                "target_ref": record.targets[0].identity,
                "target_version": record.targets[0].version,
                "feedback_actor_ref": record.actor_ref,
                "category": record.flag_code
                if record.flag_code in {"correctness", "missing", "identity", "evidence", "other"}
                else "other",
                "rating": record.rating_value,
                "correction_ref": record.correction_ref.node_id if record.correction_ref else None,
                "comment_ref": record.comment_ref.node_id if record.comment_ref else None,
            }
        )
    if isinstance(record, StoreKeyMap):
        if (
            record.target.version is None
            or record.storage_version is None
            or record.receipt_ref is None
        ):
            raise ValueError("Legacy mapping requires versions and an actual receipt")
        return LegacyStoreKeyMap(
            **common,
            object_id=record.target.identity,
            object_version=record.target.version,
            store_ref=record.store_ref,
            namespace=record.namespace,
            key_ref=record.key,
            storage_version=record.storage_version,
            receipt_ref=record.receipt_ref.node_id,
        )
    return record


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
    LegacyRunIssue,
    RunIssue,
    Interaction,
    Approval,
    StoreKeyMap,
    UserFeedback,
)
METADATA_TYPES = {c.model_fields["record_type"].default: c for c in _CLASSES}
LEGACY_METADATA_TYPES = {
    c.model_fields["record_type"].default: c
    for c in (LegacyRunIssue, LegacyStoreKeyMap, LegacyUserFeedback)
}


def _record_tag(value):
    kind = (
        value.get("record_type") if isinstance(value, dict) else getattr(value, "record_type", None)
    )
    version = (
        value.get("schema_version", "1.0")
        if isinstance(value, dict)
        else getattr(value, "schema_version", "1.0")
    )
    return f"{kind}@{version}" if kind in {"store_key_map", "user_feedback"} else kind


Record = Annotated[
    Annotated[OntologyVersion, Tag("ontology_version")]
    | Annotated[ReferenceData, Tag("reference_data")]
    | Annotated[EntitlementDefinition, Tag("entitlement_definition")]
    | Annotated[RunItem, Tag("run_item")]
    | Annotated[ExternalServiceCall, Tag("external_service_call")]
    | Annotated[SourceRecord, Tag("source_record")]
    | Annotated[DocumentSection, Tag("document_section")]
    | Annotated[SectionFingerprint, Tag("section_fingerprint")]
    | Annotated[SemanticRun, Tag("semantic_run")]
    | Annotated[ChunkVector, Tag("chunk_vector")]
    | Annotated[KGRun, Tag("kg_run")]
    | Annotated[KGDelta, Tag("_kg_delta")]
    | Annotated[GraphNode, Tag("graph_node")]
    | Annotated[GraphEdge, Tag("graph_edge")]
    | Annotated[MetricDefinition, Tag("metric_definition")]
    | Annotated[EvalRun, Tag("eval_run")]
    | Annotated[ReviewItem, Tag("review_item")]
    | Annotated[LegacyRunIssue, Tag("run_issue")]
    | Annotated[RunIssue, Tag("_run_issue")]
    | Annotated[Interaction, Tag("interaction")]
    | Annotated[Approval, Tag("approval")]
    | Annotated[LegacyStoreKeyMap, Tag("store_key_map@1.0")]
    | Annotated[StoreKeyMap, Tag("store_key_map@1.2")]
    | Annotated[LegacyUserFeedback, Tag("user_feedback@1.0")]
    | Annotated[UserFeedback, Tag("user_feedback@1.2")],
    Discriminator(_record_tag),
]


class MetadataBundle(Contract):
    schema_version: Literal["1.0", "1.1", "1.2"] = "1.0"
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
            for reference in metadata_references(record):
                if authorize("serialize_reference", reference) is not True:
                    raise SecurityPolicyError("Current metadata reference serialization denied")
        for identity in {
            identity for edge in self.edges for identity in (edge.parent_id, edge.child_id)
        }:
            reference = LineageReference(kind="record", identity=identity)
            if authorize("serialize_reference", reference) is not True:
                raise SecurityPolicyError("Current metadata lineage serialization denied")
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
        object.__setattr__(
            self,
            "schema_version",
            max((self.schema_version, *(r.schema_version for r in self.records))),
        )
        ids = [r.id for r in self.records]
        if len(ids) != len(set(ids)):
            raise ValueError("metadata snapshot IDs must be unique")
        return self
