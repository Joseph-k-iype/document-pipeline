"""Neutral knowledge inputs. Readable defects remain available to integrity metrics."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, JsonValue, model_validator

from .base import Contract, digest


class Identified(Contract):
    id: str = Field(min_length=1)


class SourceBlock(Identified):
    id: str = Field(min_length=1)
    version: str = Field(min_length=1)
    text: str | None = None
    content_sha256: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    artifact_ref: str | None = None
    producer_refs: tuple[str, ...] = ()


class Entity(Identified):
    id: str = Field(min_length=1)
    label: str
    types: tuple[str, ...] = ()
    evidence_ids: tuple[str, ...] = ()
    attributes: dict[str, JsonValue] = Field(default_factory=dict)


class Claim(Identified):
    id: str = Field(min_length=1)
    subject_id: str = Field(min_length=1)
    predicate: str = Field(min_length=1)
    object_id: str | None = None
    literal: str | None = None
    datatype: str | None = None
    language: str | None = None
    qualifiers: dict[str, JsonValue] = Field(default_factory=dict)
    evidence_ids: tuple[str, ...] = ()

    @model_validator(mode="after")
    def object_kind(self):
        if (self.object_id is None) == (self.literal is None):
            raise ValueError("A claim requires exactly one object_id or literal")
        return self


class EvidenceSpan(Identified):
    id: str = Field(min_length=1)
    source_id: str = Field(min_length=1)
    start: int
    end: int
    quote: str | None = None
    producer_refs: tuple[str, ...] = ()


class ProcessingCoverage(Contract):
    expected: int = Field(ge=0)
    accepted: int = Field(ge=0)
    failed: int = Field(default=0, ge=0)
    pending: int = Field(default=0, ge=0)
    manifest_refs: tuple[str, ...] = ()

    @model_validator(mode="after")
    def counts(self):
        if self.accepted + self.failed + self.pending != self.expected:
            raise ValueError("Coverage counts must account for expected units")
        return self


class OntologyConstraints(Contract):
    id: str
    revision: str
    entity_types: tuple[str, ...] = ()
    predicates: tuple[str, ...] = ()
    domains: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    ranges: dict[str, tuple[str, ...]] = Field(default_factory=dict)


class ProducerRecord(Identified):
    id: str
    original_id: str
    namespace: str = "host"
    record_type: str
    revision: str | None = None
    content_digest: str | None = None
    origin: Literal["imported", "host_declared"] = "host_declared"


class ProducerLink(Contract):
    subject: str
    target: str


class KnowledgeSnapshot(Contract):
    id: str = Field(min_length=1)
    revision: str = Field(min_length=1)
    tenant_id: str | None = None
    workspace_id: str | None = None
    corpus_id: str | None = None
    producer: dict[str, JsonValue] = Field(default_factory=dict)
    sources: tuple[SourceBlock, ...] = ()
    entities: tuple[Entity, ...] = ()
    claims: tuple[Claim, ...] = ()
    evidence: tuple[EvidenceSpan, ...] = ()
    coverage: ProcessingCoverage | None = None
    ontology: OntologyConstraints | None = None
    upstream_manifest_refs: tuple[str, ...] = ()
    upstream_completeness: Literal["complete", "partial", "unknown"] = "unknown"
    upstream_missing_refs: tuple[str, ...] = ()
    producer_artifacts: dict[str, JsonValue] = Field(default_factory=dict)
    upstream_records: tuple[ProducerRecord, ...] = ()
    upstream_links: tuple[ProducerLink, ...] = ()

    @model_validator(mode="after")
    def identities(self):
        ids = [
            item.id
            for item in (
                *self.sources,
                *self.entities,
                *self.claims,
                *self.evidence,
                *self.upstream_records,
            )
        ]
        if len(set(ids)) != len(ids):
            raise ValueError("Snapshot item identities must be unique")
        if self.upstream_missing_refs and self.upstream_completeness == "complete":
            raise ValueError("Missing upstream references cannot be complete")
        return self

    @property
    def fingerprint(self):
        return digest(self)


class ReferenceKnowledge(Contract):
    id: str
    revision: str
    entities: tuple[Entity, ...] = ()
    claims: tuple[Claim, ...] = ()
    entity_alignment: dict[str, str] = Field(default_factory=dict)
    alignment_revision: str = "1"
    exhaustive: bool = False
    scope_entity_ids: tuple[str, ...] | None = None
    scope_claim_ids: tuple[str, ...] | None = None
    reviewed_scope_ref: str | None = None
    annotation_schema: str = "knowledge-eval:references:1.0"
    review_status: Literal["unreviewed", "reviewable", "adjudicated"] = "reviewable"
    review_refs: tuple[str, ...] = ()

    @model_validator(mode="after")
    def unique(self):
        ids = [item.id for item in (*self.entities, *self.claims)]
        if len(set(ids)) != len(ids):
            raise ValueError("Reference identities must be unique")
        if self.review_status == "adjudicated" and not self.review_refs:
            raise ValueError("Adjudicated labels require review references")
        return self


class EvaluationCase(Contract):
    id: str = Field(min_length=1)
    snapshot: KnowledgeSnapshot
    dataset_id: str = "inline"
    dataset_revision: str = "1"
    reference: ReferenceKnowledge | None = None
    slices: tuple[str, ...] = ()


class MetricDefinition(Contract):
    id: str = Field(min_length=1)
    revision: str = Field(min_length=1)
    meaning: str
    unit: str = "ratio"
    direction: Literal["higher", "lower", "neutral"] = "higher"
    aggregation: Literal["mean", "sum", "ratio", "precision", "recall", "f1", "custom"] = "mean"
    reducer_revision: str | None = None
    requirements: tuple[str, ...] = ()
    item_scope: str = "case"
    config: dict[str, JsonValue] = Field(default_factory=dict)
    implementation: str | None = None
    package_version: str | None = None
    code_revision: str | None = None
    matching_policy: str | None = None
    normalization_policy: str = "none"

    @model_validator(mode="after")
    def reducer(self):
        if self.aggregation == "custom" and not self.reducer_revision:
            raise ValueError("Custom aggregation requires reducer_revision")
        return self


class MetricObservation(Contract):
    status: Literal["assessed", "unassessed", "failed"] = "assessed"
    value: float | None = None
    denominator: int = Field(default=1, ge=0)
    numerator: float | None = None
    counts: dict[str, float] = Field(default_factory=dict)
    subject_refs: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    matched_label_refs: tuple[str, ...] = ()
    unmatched_label_refs: tuple[str, ...] = ()
    verdict: str | None = None
    reason_code: str | None = None
    explanation: str | None = Field(default=None, max_length=8000)
    explanation_artifact_ref: str | None = None
    issue_refs: tuple[str, ...] = ()

    @model_validator(mode="after")
    def score_state(self):
        if self.status != "assessed" and self.value is not None:
            raise ValueError("Unassessed/failed observations cannot have scores")
        return self


class Threshold(Contract):
    metric_id: str
    slice: str | None = None
    minimum: float | None = None
    maximum: float | None = None
    maximum_regression: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def bounds(self):
        if self.minimum is None and self.maximum is None and self.maximum_regression is None:
            raise ValueError("Threshold requires an explicit bound")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("Threshold bounds are reversed")
        return self
