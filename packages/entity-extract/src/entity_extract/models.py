"""Source-grounded public extraction and constrained model-output contracts."""

from typing import Literal

from chunk_embed.contracts import Contract
from chunk_embed.documents import ChunkDocument
from chunk_embed.provenance import ProvenanceBundle
from pydantic import Field, model_serializer, model_validator

from .metadata import MetadataBundle
from .semantic import AssertionQualifiers, AssertionRecord, AssertionValidity, EntityRecord
from .structured.contracts import SemanticReport


class EvidenceSpan(Contract):
    block_id: str
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    quote: str = Field(min_length=1, max_length=24000)
    evidence_refs: tuple[str, ...] = ()

    @model_validator(mode="after")
    def exact_length(self):
        if self.end - self.start != len(self.quote):
            raise ValueError("Evidence quote length differs from original range")
        return self


class EntityProposal(Contract):
    local_id: str
    label: str = Field(min_length=1)
    class_uri: str
    evidence: tuple[EvidenceSpan, ...] = Field(min_length=1, max_length=20)


class AssertionProposal(Contract):
    subject: str
    predicate_uri: str
    object: str | None = None
    literal: str | None = None
    datatype: str | None = None
    language: str | None = None
    evidence: tuple[EvidenceSpan, ...] = Field(min_length=1, max_length=20)
    qualifiers: AssertionQualifiers | None = None
    validity: AssertionValidity | None = None

    @model_validator(mode="after")
    def object_kind(self):
        if (self.object is None) == (self.literal is None):
            raise ValueError("Exactly one resource or literal is required")
        return self


class ModelOutput(Contract):
    entities: tuple[EntityProposal, ...] = Field(default=(), max_length=200)
    assertions: tuple[AssertionProposal, ...] = Field(default=(), max_length=200)


class Mention(EntityProposal):
    mention_id: str
    entity_id: str


class ClaimEvidence(Contract):
    assertion_id: str
    spans: tuple[EvidenceSpan, ...]


class Assessment(Contract):
    assertion_id: str
    verdict: Literal["supported", "contradicted", "insufficient", "unassessed"] = "unassessed"


class AssessmentOutput(Contract):
    assessments: tuple[Assessment, ...] = ()


class Action(Contract):
    action: Literal["inspect_neighbor", "retrieve_terms", "repair", "reconcile"]
    window_index: int = Field(ge=0)
    query: str = Field(default="", max_length=1000)


class ActionOutput(Contract):
    actions: tuple[Action, ...] = Field(default=(), max_length=4)


class Coverage(Contract):
    window_id: str
    index: int
    state: Literal["accepted", "failed", "pending"]
    error_code: str | None = None


class ExtractionResult(Contract):
    schema_version: str = "1.0"
    id: str
    fingerprint: str
    computation_fingerprint: str | None = None
    document: ChunkDocument
    entities: tuple[EntityRecord, ...]
    mentions: tuple[Mention, ...]
    assertions: tuple[AssertionRecord, ...]
    evidence: tuple[ClaimEvidence, ...]
    assessments: tuple[Assessment, ...] = ()
    resolution_proposals: tuple[dict, ...] = ()
    coverage: tuple[Coverage, ...]
    actions: tuple[dict, ...] = ()
    ontology_contexts: tuple[dict, ...] = ()
    unmapped_terms: tuple[str, ...] = ()
    out_of_vocabulary: tuple[dict, ...] = ()
    state: Literal["complete", "partial", "failed", "cancelled"] = "complete"
    stopping_reason: str
    usage: dict[str, int | float] = Field(default_factory=dict)
    provenance: ProvenanceBundle
    metadata: MetadataBundle
    resolved_config: dict
    model: str
    semantic_report: SemanticReport | None = None

    @model_serializer(mode="wrap")
    def legacy_shape(self, handler):
        result = handler(self)
        if self.computation_fingerprint is None:
            result.pop("computation_fingerprint", None)
        if self.semantic_report is None:
            result.pop("semantic_report", None)
        return result

    def as_candidate_set(self):
        from .intelligence.extraction import (
            AssertionGrounding,
            CandidateAssertionSet,
            MentionSupportSpan,
            RelationEvidenceAssessment,
            WindowFailure,
            WindowManifestEntry,
        )
        from .intelligence.extraction import (
            CandidateMention as LegacyMention,
        )
        from .ontology.models import ExtractionScope

        return CandidateAssertionSet(
            id=self.id,
            document_generation_id=self.document.generation_id,
            ontology_version_id=next(
                (
                    r.ontology_version_id
                    for r in self.metadata.records
                    if r.record_type == "ontology_version"
                ),
                "",
            ),
            extraction_mode="ontology_guided" if self.ontology_contexts else "open",
            entities=list(self.entities),
            assertions=list(self.assertions),
            mentions=[
                LegacyMention(
                    mention_id=m.mention_id,
                    label=m.label,
                    class_uri=m.class_uri,
                    entity_id=m.entity_id,
                    supporting_spans=[MentionSupportSpan(**s.model_dump()) for s in m.evidence],
                    **{k: getattr(m.evidence[0], k) for k in ("block_id", "start", "end", "quote")},
                )
                for m in self.mentions
            ],
            assertion_grounding=[
                AssertionGrounding(
                    assertion_id=e.assertion_id,
                    **s.model_dump(exclude={"evidence_refs"}),
                    evidence_refs=list(s.evidence_refs),
                )
                for e in self.evidence
                for s in e.spans
            ],
            ontology_contexts=list(self.ontology_contexts),
            relation_assessments=[
                RelationEvidenceAssessment(
                    assertion_id=a.assertion_id,
                    entailment=a.verdict,
                    method="sdk_support_assessment",
                )
                for a in self.assessments
            ],
            window_manifest=[
                WindowManifestEntry(
                    index=c.index,
                    window_id=c.window_id,
                    block_spans=[],
                    source_codepoints=0,
                    source_utf8_bytes=0,
                    source_ranges_known=False,
                    state="accepted" if c.state == "accepted" else "failed",
                    candidate_id=self.id if c.state == "accepted" else None,
                    error=WindowFailure(code=c.error_code or c.state)
                    if c.state != "accepted"
                    else None,
                )
                for c in self.coverage
            ],
            model=self.model,
            usage=self.usage,
            complete=self.state == "complete",
            state=self.state if self.state != "cancelled" else "failed",
            extraction_scope=ExtractionScope(class_uris=self.resolved_config.get("class_uris")),
        )


class BatchError(Contract):
    code: str
    retryable: bool = False


class BatchResult(Contract):
    index: int
    result: ExtractionResult | None = None
    error: BatchError | None = None
