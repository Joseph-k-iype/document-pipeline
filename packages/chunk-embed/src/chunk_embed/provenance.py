"""Versioned provenance contracts. These records contain references, never source text.

An execution identity answers who/when; a fingerprint answers which exact content.
Neither substitutes for the other. DocumentScan describes document inspection only.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Annotated, Any, Literal
from uuid import uuid4

from monitoring_audit.legacy_metadata import _check_scalar, _safe_mapping, _thaw
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_serializer,
    field_validator,
    model_validator,
)


def new_id() -> str:
    return str(uuid4())


def utc_now() -> datetime:
    return datetime.now(UTC)


class FrozenContract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", validate_default=True)
    schema_version: Literal["1.0", "1.1", "1.2"] = "1.0"

    @field_validator("*")
    @classmethod
    def _aware_times(cls, value: Any, info: ValidationInfo) -> Any:
        _check_scalar(value)
        if (
            value is not None
            and (info.field_name or "").endswith("_sha256")
            and not re.fullmatch(r"[0-9a-f]{64}", value)
        ):
            raise ValueError(
                "sha256 evidence must contain exactly 64 lowercase hexadecimal characters"
            )
        if isinstance(value, datetime):
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError("timestamps must be timezone-aware")
            return value.astimezone(UTC)
        return value


class ExecutionContext(FrozenContract):
    ingestion_id: str = Field(default_factory=new_id, min_length=1, max_length=256)
    run_id: str = Field(default_factory=new_id, min_length=1, max_length=256)
    operation_id: str = Field(default_factory=new_id, min_length=1, max_length=256)
    attempt_id: str = Field(default_factory=new_id, min_length=1, max_length=256)
    parent_run_id: str | None = None
    parent_operation_id: str | None = None
    reprocess_of: str | None = None
    reprocess_of_run_id: str | None = None
    trace_id: str | None = None
    span_id: str | None = None
    tenant_id: str | None = None
    workspace_id: str | None = None
    corpus_id: str | None = None
    actor_id: str | None = None
    policy_id: str | None = None
    actor_ref: str | None = None
    policy_ref: str | None = None
    source_refs: tuple[str, ...] = ()
    created_at: datetime = Field(default_factory=utc_now)
    annotations: Mapping[str, Any] = Field(default_factory=dict)

    @field_validator("annotations")
    @classmethod
    def _annotations(cls, value: Mapping) -> Mapping:
        return _safe_mapping(value, annotations=True)

    @field_serializer("annotations")
    def _serialize_annotations(self, value: Mapping) -> dict:
        return _thaw(value)


class MetadataRecord(FrozenContract):
    id: str = Field(default_factory=new_id, min_length=1, max_length=512)
    created_at: datetime | None = Field(default_factory=utc_now)
    annotations: Mapping[str, Any] = Field(default_factory=dict)
    tenant_id: str | None = None
    workspace_id: str | None = None
    corpus_id: str | None = None
    actor_ref: str | None = None
    policy_refs: tuple[str, ...] = ()
    run_id: str | None = None
    operation_id: str | None = None
    attempt_id: str | None = None
    parent_id: str | None = None

    @field_validator("annotations")
    @classmethod
    def _annotations(cls, value: Mapping) -> Mapping:
        return _safe_mapping(value, annotations=True)

    @field_serializer("annotations")
    def _serialize_annotations(self, value: Mapping) -> dict:
        return _thaw(value)


class DataSource(MetadataRecord):
    record_type: Literal["data_source"] = "data_source"
    kind: str
    display_name: str | None = None
    location_ref: str | None = None
    tenant_id: str | None = None
    namespace: str | None = None
    owner_ref: str | None = None
    classification: str | None = None
    config_revision: str | None = None
    connector_ref: str | None = None


class SourceObject(MetadataRecord):
    record_type: Literal["source_object"] = "source_object"
    source_id: str
    logical_object_id: str
    version: str
    source_version_id: str | None = None
    source_object_version_id: str | None = None
    upstream_revision: str | None = None
    source_created_at: datetime | None = None
    source_modified_at: datetime | None = None
    observed_at: datetime | None = None
    content_sha256: str | None = None
    size_bytes: int | None = Field(default=None, ge=0)
    media_type: str | None = None
    location_ref: str | None = None

    @model_validator(mode="after")
    def _version_alias(self) -> SourceObject:
        if (
            self.source_version_id
            and self.source_object_version_id
            and self.source_version_id != self.source_object_version_id
        ):
            raise ValueError("source version identifier aliases differ")
        version_id = self.source_object_version_id or self.source_version_id or self.id
        object.__setattr__(self, "source_version_id", version_id)
        object.__setattr__(self, "source_object_version_id", version_id)
        return self


class IngestEvent(MetadataRecord):
    record_type: Literal["ingest_event"] = "ingest_event"
    source_object_id: str
    ingestion_id: str
    event_type: str = "observed"
    upstream_event_id: str | None = None
    source_id: str | None = None
    dedup_key: str | None = None
    checkpoint_ref: str | None = None
    source_at: datetime | None = None
    observed_at: datetime = Field(default_factory=utc_now)


class StagedObject(MetadataRecord):
    record_type: Literal["staged_object"] = "staged_object"
    source_object_id: str
    staging_ref: str | None = None
    expected_sha256: str | None = None
    actual_sha256: str | None = None
    verified: bool = False
    artifact_sha256: str | None = None
    size_bytes: int | None = Field(default=None, ge=0)
    media_type: str | None = None
    storage_version: str | None = None
    capture_operation_id: str | None = None
    captured_at: datetime | None = None
    verified_at: datetime | None = None
    verification_status: Literal["unverified", "verified", "mismatch"] = "unverified"

    @model_validator(mode="after")
    def _verified_digest(self) -> StagedObject:
        expected = self.expected_sha256 or self.artifact_sha256
        if (
            self.expected_sha256
            and self.artifact_sha256
            and self.expected_sha256 != self.artifact_sha256
        ):
            raise ValueError("artifact and expected digest aliases differ")
        object.__setattr__(self, "expected_sha256", expected)
        object.__setattr__(self, "artifact_sha256", expected)
        if expected and self.actual_sha256:
            matches = expected == self.actual_sha256
            object.__setattr__(self, "verification_status", "verified" if matches else "mismatch")
            object.__setattr__(self, "verified", matches)
        elif self.verified or self.verification_status == "verified":
            raise ValueError("verification requires expected and actual sha256")
        return self

    def verify(self, actual_sha256: str) -> StagedObject:
        return StagedObject.model_validate(
            {**self.model_dump(), "actual_sha256": actual_sha256, "verified_at": utc_now()}
        )

    def require_verified(self) -> None:
        if not self.verified or self.verification_status != "verified":
            raise ValueError("staged object must have matching verified artifact digest")


class Finding(FrozenContract):
    code: str
    severity: Literal["info", "warning", "error"] = "warning"
    subject_id: str | None = None
    policy_ref: str | None = None


class ProposedAction(FrozenContract):
    action: str
    subject_id: str | None = None
    reason_code: str | None = None


class DocumentScan(MetadataRecord):
    record_type: Literal["document_scan"] = "document_scan"
    source_object_id: str
    scan_kind: Literal["document_inspection"] = "document_inspection"
    status: Literal["pending", "inspected", "failed", "unsupported"] = "pending"
    inspector: str | None = None
    inspector_version: str | None = None
    media_type: str | None = None
    page_count: int | None = Field(default=None, ge=0)
    malware_verdict: None = None
    staged_object_id: str | None = None
    staged_sha256: str | None = None
    config_digest: str | None = None
    encrypted: bool | None = None
    readiness: Literal["unknown", "ready", "blocked", "unsupported"] = "unknown"
    completeness: Literal["unknown", "complete", "partial"] = "unknown"
    findings: tuple[Finding, ...] = ()
    started_at: datetime | None = None
    completed_at: datetime | None = None


class ReconciliationRun(MetadataRecord):
    record_type: Literal["reconciliation_run"] = "reconciliation_run"
    kind: Literal["source_inventory", "processing_state"]
    source_id: str | None = None
    run_id: str | None = None
    inventory_complete: bool = False
    observed_ids: tuple[str, ...] = ()
    missing_ids: tuple[str, ...] = ()
    deleted_ids: tuple[str, ...] = ()
    status: Literal["running", "complete", "failed", "partial"] = "running"
    scope_ref: str | None = None
    baseline_snapshot_ref: str | None = None
    current_snapshot_ref: str | None = None
    checkpoint_ref: str | None = None
    counts: Mapping[str, int] = Field(default_factory=dict)
    findings: tuple[Finding, ...] = ()
    proposed_actions: tuple[ProposedAction, ...] = ()
    started_at: datetime | None = None
    completed_at: datetime | None = None

    @field_validator("counts")
    @classmethod
    def _counts(cls, value: Mapping) -> Mapping:
        if any(item < 0 for item in value.values()):
            raise ValueError("reconciliation counts must be nonnegative")
        return _safe_mapping(value)

    @field_serializer("counts")
    def _serialize_counts(self, value: Mapping) -> dict:
        return _thaw(value)

    @model_validator(mode="after")
    def _deletions(self) -> ReconciliationRun:
        if self.deleted_ids and (self.kind != "source_inventory" or not self.inventory_complete):
            raise ValueError("only a complete source inventory may assert deletions")
        return self


class RunItem(MetadataRecord):
    record_type: Literal["run_item"] = "run_item"
    run_id: str
    item_id: str
    status: Literal["pending", "running", "complete", "failed", "skipped", "accepted"] = "pending"
    source_object_id: str | None = None
    output_ids: tuple[str, ...] = ()
    input_ids: tuple[str, ...] = ()
    parent_item_ids: tuple[str, ...] = ()
    source_record_ids: tuple[str, ...] = ()
    error_code: str | None = None
    ordinal: int | None = Field(default=None, ge=0)
    staged_object_id: str | None = None
    input_state: str | None = None
    output_state: str | None = None
    attempt_ids: tuple[str, ...] = ()
    started_at: datetime | None = None
    completed_at: datetime | None = None


class ExternalServiceCall(MetadataRecord):
    record_type: Literal["external_service_call"] = "external_service_call"
    operation_id: str
    service: str
    action: str
    status: Literal["intent", "accepted", "complete", "failed", "unknown"] = "intent"
    request_id: str | None = None
    receipt_id: str | None = None
    input_ids: tuple[str, ...] = ()
    output_ids: tuple[str, ...] = ()
    duration_ms: float | None = Field(default=None, ge=0)
    error_code: str | None = None
    endpoint_ref: str | None = None
    model: str | None = None
    run_item_ids: tuple[str, ...] = ()
    started_at: datetime | None = None
    completed_at: datetime | None = None
    input_digest: str | None = None
    output_digest: str | None = None
    request_bytes: int | None = Field(default=None, ge=0)
    response_bytes: int | None = Field(default=None, ge=0)
    usage: Mapping[str, int | float] = Field(default_factory=dict)
    routing_ref: str | None = None
    retry_of_call_id: str | None = None
    provider_request_id: str | None = None

    @field_validator("usage")
    @classmethod
    def _usage(cls, value: Mapping) -> Mapping:
        if len(value) > 32:
            raise ValueError("usage must contain at most 32 numeric measurements")
        result: dict[str, int | float] = {}
        for key, item in value.items():
            if (
                not isinstance(key, str)
                or len(key) > 64
                or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]*", key)
                or re.search(r"password|secret|credential|authorization|cookie|api.?key", key, re.I)
            ):
                raise ValueError("usage keys must name numeric measurements")
            if (
                isinstance(item, bool)
                or not isinstance(item, (int, float))
                or not math.isfinite(item)
                or item < 0
            ):
                raise ValueError("usage measurements must be finite and nonnegative")
            result[key] = item
        return MappingProxyType(result)

    @field_serializer("usage")
    def _serialize_usage(self, value: Mapping) -> dict:
        return _thaw(value)


class FingerprintSpan(FrozenContract):
    block_id: str | None = None
    start: int = Field(ge=0)
    end: int = Field(ge=0)

    @model_validator(mode="after")
    def _ordered(self) -> FingerprintSpan:
        if self.end < self.start:
            raise ValueError("span end must be at or after start")
        return self


class SectionFingerprint(MetadataRecord):
    record_type: Literal["section_fingerprint"] = "section_fingerprint"
    created_at: datetime | None = None  # Content identity must not vary by execution time.
    source_version_id: str
    algorithm: Literal["sha256-v1"] = "sha256-v1"
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_bound_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    spans: tuple[FingerprintSpan, ...] = ()


class SourceRecord(MetadataRecord):
    """A versioned upstream entry; captures and executions have separate identities."""

    schema_version: Literal["1.1"] = "1.1"
    record_type: Literal["source_record"] = "source_record"
    source_id: str = Field(min_length=1)
    logical_record_id: str = Field(min_length=1)
    record_version_id: str = Field(min_length=1)
    kind: Literal["file", "database_row", "api_record", "inline"] = "file"
    namespace: str | None = None
    source_object_ids: tuple[str, ...] = ()
    dataset_ref: str | None = None
    snapshot_ref: str | None = None
    checkpoint_ref: str | None = None
    upstream_revision: str | None = None
    observed_at: datetime | None = None
    source_at: datetime | None = None


class DocumentSection(MetadataRecord):
    schema_version: Literal["1.1"] = "1.1"
    record_type: Literal["document_section"] = "document_section"
    created_at: datetime | None = None
    document_id: str
    document_generation_id: str
    source_version_id: str
    block_ids: tuple[str, ...]
    spans: tuple[FingerprintSpan, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    path_refs: tuple[str, ...] = ()
    fingerprint_id: str
    structural_origin: Literal["source", "inferred", "document_root"] = "source"


class ArtifactVersion(MetadataRecord):
    schema_version: Literal["1.1"] = "1.1"
    record_type: Literal["artifact_version"] = "artifact_version"
    created_at: datetime | None = None
    logical_artifact_id: str
    artifact_kind: Literal["captured", "converted", "parsed", "chunked", "embedded"]
    content_sha256: str
    artifact_ref: str | None = None
    media_type: str | None = None
    artifact_schema_version: str | None = None
    source_version_id: str | None = None
    storage_version: str | None = None
    size_bytes: int | None = Field(default=None, ge=0)


class ProcessingDefinition(MetadataRecord):
    schema_version: Literal["1.1"] = "1.1"
    record_type: Literal["processing_definition"] = "processing_definition"
    created_at: datetime | None = None
    name: str
    implementation_version: str
    config_digest: str
    engine_version: str | None = None
    model_revision: str | None = None
    code_revision: str | None = None
    normalizer_version: str | None = None
    routing_version: str | None = None


class DerivationMapping(MetadataRecord):
    schema_version: Literal["1.1"] = "1.1"
    record_type: Literal["derivation_mapping"] = "derivation_mapping"
    input_ids: tuple[str, ...] = Field(min_length=1)
    output_ids: tuple[str, ...] = Field(min_length=1)
    transformation: str = Field(min_length=1)
    spans: tuple[FingerprintSpan, ...] = ()
    evidence_refs: tuple[str, ...] = ()


class OutputMaterialization(MetadataRecord):
    schema_version: Literal["1.1"] = "1.1"
    record_type: Literal["output_materialization"] = "output_materialization"
    artifact_ids: tuple[str, ...] = Field(min_length=1)
    destination_ref: str
    receipt_ref: str
    accepted_at: datetime | None = None


def _protected_locator(value):
    from urllib.parse import urlsplit

    if isinstance(value, str):
        parsed = urlsplit(value)
        if (
            parsed.username
            or parsed.password
            or (parsed.scheme and (parsed.query or parsed.fragment))
            or re.search(r"[?&](?:x-amz-|x-goog-|sig=|token=|signature=)", value, re.I)
        ):
            raise ValueError("Metadata cannot contain credentials or access URLs")
    elif isinstance(value, Mapping):
        for key, item in value.items():
            _protected_locator(key)
            _protected_locator(item)
    elif isinstance(value, Sequence) and not isinstance(value, bytes | bytearray):
        for item in value:
            _protected_locator(item)
    return value


class LineageReference(FrozenContract):
    """A resolvable SDK identity or explicitly declared host-owned identity."""

    schema_version: Literal["1.2"] = "1.2"
    scope: Literal["sdk", "host"] = "sdk"
    kind: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z][A-Za-z0-9_.-]*$")
    identity: str = Field(min_length=1, max_length=512)
    namespace: str | None = Field(default=None, min_length=1, max_length=256)
    version: str | None = Field(default=None, min_length=1, max_length=256)

    _protected = field_validator("*")(_protected_locator)

    @model_validator(mode="after")
    def _scope(self):
        if (self.scope == "host") != (self.namespace is not None):
            raise ValueError("Host references require a namespace; SDK references have none")
        return self

    @property
    def node_id(self) -> str:
        if self.scope == "sdk":
            return self.identity
        framed = json.dumps(
            [self.namespace, self.kind, self.identity, self.version], separators=(",", ":")
        )
        return "host-entity:" + hashlib.sha256(framed.encode()).hexdigest()


class RelatedMetadataRecord(MetadataRecord):
    schema_version: Literal["1.2"] = "1.2"
    created_at: datetime = Field(default_factory=utc_now)
    supersedes_id: str | None = Field(default=None, min_length=1, max_length=512)

    _protected = field_validator("*", check_fields=False)(_protected_locator)


class UserFeedback(RelatedMetadataRecord):
    record_type: Literal["user_feedback"] = "user_feedback"
    targets: tuple[LineageReference, ...] = Field(min_length=1, max_length=128)
    signal: Literal["rating", "flag", "correction"]
    interaction_ref: LineageReference | None = None
    rating_value: float | None = Field(default=None, allow_inf_nan=False, strict=True)
    rating_label: str | None = Field(default=None, min_length=1, max_length=128)
    rating_scheme_ref: str | None = Field(default=None, min_length=1, max_length=512)
    flag_code: str | None = Field(default=None, min_length=1, max_length=128)
    comment_ref: LineageReference | None = None
    correction_ref: LineageReference | None = None

    @model_validator(mode="after")
    def _signal(self):
        if self.signal == "rating":
            if (self.rating_value is None) == (self.rating_label is None):
                raise ValueError("A rating requires one numeric value or categorical label")
            if self.rating_value is not None and not self.rating_scheme_ref:
                raise ValueError("Numeric ratings require an explicit rating scheme")
        elif self.rating_value is not None or self.rating_label is not None:
            raise ValueError("Only rating feedback may carry a rating")
        if self.signal == "flag" and not self.flag_code:
            raise ValueError("Flag feedback requires a code")
        if self.signal == "correction" and self.correction_ref is None:
            raise ValueError("Correction feedback requires a protected reference")
        if self.interaction_ref is not None and self.interaction_ref.kind != "interaction":
            raise ValueError("Feedback interaction references must identify an interaction")
        if any(
            reference is not None and reference.kind != "artifact"
            for reference in (self.comment_ref, self.correction_ref)
        ):
            raise ValueError("Feedback text references must identify protected artifacts")
        return self


class Interaction(RelatedMetadataRecord):
    record_type: Literal["interaction"] = "interaction"
    session_ref: str = Field(min_length=1, max_length=512)
    conversation_ref: str | None = Field(default=None, min_length=1, max_length=512)
    turn_ref: str | None = Field(default=None, min_length=1, max_length=512)
    role: Literal["user", "assistant", "agent", "tool"]
    occurred_at: datetime
    reply_to: LineageReference | None = None
    consumed: tuple[LineageReference, ...] = Field(default=(), max_length=128)
    produced: tuple[LineageReference, ...] = Field(default=(), max_length=128)
    message_ref: LineageReference | None = None

    @model_validator(mode="after")
    def _reply(self):
        if self.reply_to is not None and self.reply_to.kind != "interaction":
            raise ValueError("Reply references must identify an interaction")
        return self


class RunIssue(RelatedMetadataRecord):
    record_type: Literal["_run_issue"] = "_run_issue"
    issue_id: str = Field(default_factory=new_id, min_length=1, max_length=512)
    stage: str = Field(min_length=1, max_length=128)
    code: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.-]+$")
    severity: Literal["info", "warning", "error"]
    state: Literal["open", "recovered", "resolved", "dismissed"] = "open"
    targets: tuple[LineageReference, ...] = Field(min_length=1, max_length=128)
    occurrence_refs: tuple[LineageReference, ...] = Field(min_length=1, max_length=128)
    resolution_refs: tuple[LineageReference, ...] = Field(default=(), max_length=128)

    @model_validator(mode="after")
    def _resolution(self):
        if self.state != "open" and (not self.supersedes_id or not self.resolution_refs):
            raise ValueError("Issue resolution requires a predecessor and resolution evidence")
        if self.state == "open" and self.resolution_refs:
            raise ValueError("An open issue cannot claim resolution evidence")
        return self


class StoreKeyMap(RelatedMetadataRecord):
    record_type: Literal["store_key_map"] = "store_key_map"
    target: LineageReference
    store_ref: str = Field(min_length=1, max_length=512)
    namespace: str = Field(min_length=1, max_length=512)
    key: str = Field(min_length=1, max_length=4096)
    storage_version: str | None = Field(default=None, min_length=1, max_length=512)
    receipt_ref: LineageReference | None = None


Record = Annotated[
    DataSource
    | SourceObject
    | IngestEvent
    | StagedObject
    | DocumentScan
    | ReconciliationRun
    | RunItem
    | ExternalServiceCall
    | SectionFingerprint
    | SourceRecord
    | DocumentSection
    | ArtifactVersion
    | ProcessingDefinition
    | DerivationMapping
    | OutputMaterialization
    | UserFeedback
    | Interaction
    | RunIssue
    | StoreKeyMap,
    Field(discriminator="record_type"),
]


class ProvenanceEdge(FrozenContract):
    parent_id: str
    child_id: str
    relation: str = "derived_from"


class AuditEvent(FrozenContract):
    id: str = Field(default_factory=new_id)
    event_type: str = Field(min_length=1, max_length=128)
    run_id: str
    operation_id: str | None = None
    attempt_id: str | None = None
    subject_id: str | None = None
    occurred_at: datetime = Field(default_factory=utc_now)
    details: Mapping[str, Any] = Field(default_factory=dict)

    @field_validator("details")
    @classmethod
    def _details(cls, value: Mapping) -> Mapping:
        return _safe_mapping(value)

    @field_serializer("details")
    def _serialize_details(self, value: Mapping) -> dict:
        return _thaw(value)


class ProvenanceBundle(FrozenContract):
    schema_version: Literal["1.0", "1.1", "1.2"] = "1.0"
    context: ExecutionContext = Field(default_factory=ExecutionContext)
    records: tuple[Record, ...] = ()
    edges: tuple[ProvenanceEdge, ...] = ()
    events: tuple[AuditEvent, ...] = ()
    status: Literal["running", "complete", "failed", "partial", "cancelled"] = "running"
    completeness: Literal["unknown", "complete", "partial"] = "unknown"
    missing_source_ids: tuple[str, ...] = ()
    durability: Literal["returned_only", "persisted", "partial"] = "returned_only"
    output_ids: tuple[str, ...] = ()
    manifest_id: str = Field(default_factory=new_id)
    parent_manifest_id: str | None = None
    config_digest: str | None = None

    @property
    def source_records(self) -> tuple[SourceRecord, ...]:
        return tuple(item for item in self.records if isinstance(item, SourceRecord))

    @property
    def document_sections(self) -> tuple[DocumentSection, ...]:
        return tuple(item for item in self.records if isinstance(item, DocumentSection))

    @property
    def section_fingerprints(self) -> tuple[SectionFingerprint, ...]:
        return tuple(item for item in self.records if isinstance(item, SectionFingerprint))

    @property
    def data_sources(self) -> tuple[DataSource, ...]:
        return tuple(item for item in self.records if isinstance(item, DataSource))

    @property
    def source_objects(self) -> tuple[SourceObject, ...]:
        return tuple(item for item in self.records if isinstance(item, SourceObject))

    @property
    def ingest_events(self) -> tuple[IngestEvent, ...]:
        return tuple(item for item in self.records if isinstance(item, IngestEvent))

    @property
    def staged_objects(self) -> tuple[StagedObject, ...]:
        return tuple(item for item in self.records if isinstance(item, StagedObject))

    @property
    def document_scans(self) -> tuple[DocumentScan, ...]:
        return tuple(item for item in self.records if isinstance(item, DocumentScan))

    @property
    def reconciliation_runs(self) -> tuple[ReconciliationRun, ...]:
        return tuple(item for item in self.records if isinstance(item, ReconciliationRun))

    @property
    def run_items(self) -> tuple[RunItem, ...]:
        return tuple(item for item in self.records if isinstance(item, RunItem))

    @property
    def external_service_calls(self) -> tuple[ExternalServiceCall, ...]:
        return tuple(item for item in self.records if isinstance(item, ExternalServiceCall))

    @property
    def user_feedback(self) -> tuple[UserFeedback, ...]:
        return tuple(item for item in self.records if isinstance(item, UserFeedback))

    @property
    def interactions(self) -> tuple[Interaction, ...]:
        return tuple(item for item in self.records if isinstance(item, Interaction))

    @property
    def run_issues(self) -> tuple[RunIssue, ...]:
        return tuple(item for item in self.records if isinstance(item, RunIssue))

    @property
    def store_key_maps(self) -> tuple[StoreKeyMap, ...]:
        return tuple(item for item in self.records if isinstance(item, StoreKeyMap))

    @model_validator(mode="after")
    def _completeness(self) -> ProvenanceBundle:
        version = max((self.schema_version, *(record.schema_version for record in self.records)))
        object.__setattr__(self, "schema_version", version)
        if self.missing_source_ids and self.completeness == "complete":
            raise ValueError("missing sources cannot be marked complete")
        return self


def section_fingerprint(
    source_version_id: str,
    spans: Sequence[Any],
    texts: Sequence[str] | None = None,
) -> SectionFingerprint:
    """Hash exact UTF-8 content with explicit, length-framed span boundaries.

    Accept ``(start, end, text)`` triples, mappings/objects with those fields,
    plain strings (ordinal spans), or separate spans and texts. No whitespace or
    Unicode normalization is performed. Neither text nor source URI is retained.
    """
    if not source_version_id:
        raise ValueError("source_version_id must be nonempty")
    if texts is not None and len(spans) != len(texts):
        raise ValueError("each span must have one exact source text")
    frames = []
    span_records = []
    for index, span in enumerate(spans):
        block_id = None
        if isinstance(span, str) and texts is None:
            start, end, exact = index, index + 1, span
        elif isinstance(span, (tuple, list)):
            if texts is None and len(span) == 4:
                block_id, start, end, exact = span
            elif texts is None and len(span) == 3:
                start, end, exact = span
            elif texts is not None and len(span) >= 2:
                start, end, exact = span[0], span[1], texts[index]
            else:
                raise ValueError("span requires start, end, and exact text")
        elif isinstance(span, Mapping):
            block_id = span.get("block_id")
            start, end = span["start"], span["end"]
            exact = texts[index] if texts is not None else span["text"]
        else:
            block_id = getattr(span, "block_id", None)
            start, end = span.start, span.end
            exact = texts[index] if texts is not None else span.text
        if not isinstance(exact, str):
            raise ValueError("fingerprint text must be a string")
        position = FingerprintSpan(block_id=block_id, start=start, end=end)
        encoded = exact.encode("utf-8")
        frames.append(str(len(encoded)).encode() + b":" + encoded)
        span_records.append(position)
    framed = b"chunk-embed:section:sha256-v1\x00" + b"".join(
        str(len(frame)).encode() + b":" + frame for frame in frames
    )
    content_digest = hashlib.sha256(framed).hexdigest()
    source_bytes = source_version_id.encode("utf-8")
    bound = hashlib.sha256(
        b"chunk-embed:source-section:sha256-v1\x00"
        + str(len(source_bytes)).encode()
        + b":"
        + source_bytes
        + bytes.fromhex(content_digest)
        + json.dumps(
            [span.model_dump() for span in span_records], sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()
    return SectionFingerprint(
        id="section-fingerprint:" + bound,
        source_version_id=source_version_id,
        content_sha256=content_digest,
        source_bound_sha256=bound,
        spans=tuple(span_records),
    )
