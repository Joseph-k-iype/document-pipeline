"""Portable contracts for evidence, governed context, wiki and explicit memory.

These contracts import no model, storage, graph, workflow or ontology clients.
An assessment is not an approval; relevance is never factual confidence.
"""

from datetime import datetime
from typing import Any, Literal

from pydantic import Field, model_validator

from .contracts import Contract

Verdict = Literal["supported", "contradicted", "insufficient", "unassessed"]
CHECKS = (
    "entailment",
    "endpoints",
    "direction",
    "polarity",
    "modality",
    "attribution",
    "conditions",
    "time",
    "quantities",
)


class SourceSpan(Contract):
    document_id: str
    generation_id: str
    block_id: str
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    quote: str = Field(min_length=1, max_length=48000)
    evidence_refs: list[str] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def exact_length(self):
        if self.end - self.start != len(self.quote):
            raise ValueError("Source span must retain exact original Unicode offsets")
        return self


class VerificationAssessment(Contract):
    id: str
    assertion_id: str
    document_generation_id: str
    candidate_digest: str
    status: Verdict = "unassessed"
    checks: dict[str, Verdict] = Field(default_factory=dict)
    evidence: list[SourceSpan] = Field(default_factory=list, max_length=20)
    model: str
    profile_revision: str = "source-assessment-v1"
    ontology_version_id: str | None = None
    scope_digest: str | None = None
    rationale: str = Field(default="", max_length=2000)
    calls: int = Field(default=0, ge=0, le=2)
    usage: dict[str, Any] = Field(default_factory=dict)
    complete: bool = True

    @model_validator(mode="after")
    def supported_is_complete(self):
        if set(self.checks) - set(CHECKS):
            raise ValueError("Unknown verification dimension")
        if self.status == "supported" and (
            not self.complete
            or not self.evidence
            or any(self.checks.get(key) != "supported" for key in CHECKS)
        ):
            raise ValueError("Supported requires all dimensions and original evidence")
        return self


class ResolutionDecision(Contract):
    id: str
    entity_ids: list[str] = Field(min_length=2, max_length=200)
    canonical_entity_id: str
    state: Literal["proposed", "accepted", "rejected", "superseded"] = "proposed"
    basis: Literal["manual", "authoritative_identifier", "evidence_similarity"] = "manual"
    rationale: str = Field(min_length=1, max_length=2000)
    document_ids: list[str] = Field(default_factory=list, max_length=200)
    evidence_refs: list[str] = Field(default_factory=list, max_length=200)
    actor_id: str | None = None
    supersedes: str | None = None

    @model_validator(mode="after")
    def preserve_identities(self):
        if len(set(self.entity_ids)) != len(self.entity_ids):
            raise ValueError("Resolution must preserve distinct original identities")
        if self.canonical_entity_id not in self.entity_ids:
            raise ValueError("Canonical display identity must be one of the preserved identities")
        return self


class ConflictSet(Contract):
    id: str
    assertion_ids: list[str] = Field(min_length=2, max_length=200)
    reason: str = Field(min_length=1, max_length=2000)
    state: Literal["open", "resolved"] = "open"
    document_ids: list[str] = Field(default_factory=list, max_length=200)
    resolution_id: str | None = None


class ContextRequest(Contract):
    query: str = Field(min_length=1, max_length=10000)
    corpus_id: str = "default"
    release_id: str | None = None
    task: Literal["retrieval", "extraction", "verification", "resolution"] = "retrieval"
    domain: str | None = None
    effective_at: datetime | None = None
    known_at: datetime | None = None
    ontology_version_id: str | None = None
    class_uris: list[str] | None = Field(default=None, max_length=2000)
    mode: Literal["lexical", "hybrid"] = "lexical"
    include_wiki: bool = True
    include_memory: bool = False
    agent_id: str | None = None
    session_id: str | None = None
    allow_external_processing: bool = False
    limit: int = Field(default=10, ge=1, le=50)
    max_hops: int = Field(default=1, ge=0, le=2)
    max_assertions: int = Field(default=100, ge=1, le=200)
    max_codepoints: int = Field(default=24000, ge=1, le=96000)
    max_utf8_bytes: int = Field(default=96000, ge=4, le=384000)

    @model_validator(mode="after")
    def scope_and_time(self):
        if self.class_uris is not None and self.ontology_version_id is None:
            raise ValueError("Class selection requires a pinned ontology version")
        for value in (self.effective_at, self.known_at):
            if value is not None and value.tzinfo is None:
                raise ValueError("Temporal filters require a timezone")
        return self


class ContextItem(Contract):
    id: str
    kind: Literal["definition", "assertion", "candidate", "wiki", "memory", "source"]
    text: str
    version: str
    document_ids: list[str] = Field(default_factory=list)
    assertion_ids: list[str] = Field(default_factory=list)
    evidence: list[SourceSpan] = Field(default_factory=list)
    state: str
    domain: str | None = None
    retrieval_score: float | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class ContextBundle(Contract):
    id: str
    release_id: str | None
    graph_name: str | None
    graph_revision: int | None
    index: str | None
    task: str
    items: list[ContextItem]
    omissions: list[str] = Field(default_factory=list)
    unresolved: list[str] = Field(default_factory=list)
    complete: bool = True
    retrieval_mode: str
    used_codepoints: int = Field(ge=0)
    used_utf8_bytes: int = Field(ge=0)
    authorization_epoch: int = Field(ge=0)
    memory_versions: dict[str, int] = Field(default_factory=dict)


class VerificationRequest(Contract):
    candidate_id: str
    assertion_ids: list[str] | None = Field(default=None, max_length=200)
    allow_external_processing: bool = False
    max_calls: int = Field(default=20, ge=1, le=200)
    deadline_seconds: float = Field(default=120, gt=0, le=3600)
    max_input_codepoints: int = Field(default=24000, gt=0, le=48000)
    max_input_bytes: int = Field(default=96000, gt=0, le=192000)
    recover_context: bool = True


class WikiCompileRequest(Contract):
    corpus_id: str = "default"
    release_id: str | None = None
    page_type: Literal["entity", "source"]
    subject_id: str
    synthesize: bool = False
    allow_external_processing: bool = False
    max_assertions: int = Field(default=100, ge=1, le=200)


class WikiCompilationPlan(Contract):
    assertion_ids: list[str] = Field(min_length=1, max_length=200)
    revision: str = Field(min_length=1, max_length=128)


class MemorySelection(Contract):
    record_ids: list[str] = Field(max_length=100)


class WikiPageVersion(Contract):
    id: str
    page_type: Literal["entity", "source"]
    subject_id: str
    corpus_id: str
    release_id: str
    graph_name: str
    graph_revision: int
    title: str
    body: str
    document_ids: list[str]
    assertion_ids: list[str]
    evidence: list[SourceSpan] = Field(default_factory=list)
    compiler_revision: str = "cited-structured-wiki-v1"
    state: Literal["draft", "published"] = "draft"
    artifact: dict[str, Any] | None = None


class MemorySaveRequest(Contract):
    content: str = Field(min_length=1, max_length=12000)
    explicit_capture: Literal[True]
    idempotency_key: str = Field(min_length=1, max_length=128)
    origin: Literal["user_statement", "derived_answer", "tool_receipt", "agent_output"] = (
        "user_statement"
    )
    audience: list[str] = Field(default_factory=list, max_length=100)
    agent_id: str | None = None
    session_id: str | None = None
    document_ids: list[str] = Field(default_factory=list, max_length=200)
    assertion_ids: list[str] = Field(default_factory=list, max_length=200)
    release_id: str | None = None
    domain: str | None = None
    expires_at: None = None
    expected_version: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def derived_has_support(self):
        if self.origin == "derived_answer" and (
            not self.document_ids or not self.assertion_ids or not self.release_id
        ):
            raise ValueError("Saved answers require pinned original support dependencies")
        return self


class MemoryRecord(Contract):
    id: str
    record_id: str
    version: int = Field(ge=1)
    tenant_id: str
    workspace_id: str
    owner_id: str
    content: str
    origin: str
    audience: list[str] = Field(default_factory=list)
    agent_id: str | None = None
    session_id: str | None = None
    domain: str | None = None
    document_ids: list[str] = Field(default_factory=list)
    assertion_ids: list[str] = Field(default_factory=list)
    release_id: str | None = None
    retention: Literal["until_deleted"] = "until_deleted"
    state: Literal["active", "deleted"] = "active"
    created_at: datetime


class MemorySearchRequest(Contract):
    query: str = Field(default="", max_length=10000)
    agent_id: str | None = None
    session_id: str | None = None
    limit: int = Field(default=20, ge=1, le=100)


class MemoryResults(Contract):
    items: list[MemoryRecord]
    complete: bool
    retrieval_mode: str | None = None


class MemoryPreview(Contract):
    content: str
    owner_id: str
    audience: list[str]
    origin: str
    document_ids: list[str]
    retention: Literal["until_deleted"] = "until_deleted"
    enabled: bool


class MemoryDeletion(Contract):
    id: str
    owner_id: str
    state: Literal["deleted"]
    purge_state: Literal["pending", "complete"]
    retention: Literal["until_deleted"]
    workspace_id: str | None = None
    live_stores: Literal["pending", "complete"] = "pending"
    backups: Literal["unverified", "complete"] = "unverified"
    object_history: Literal["unverified", "complete"] = "unverified"


class VerificationBatch(Contract):
    items: list[VerificationAssessment]
    complete: bool
    remaining: list[str]
    mode: Literal["observation", "strict"]


class RuleProposal(Contract):
    id: str
    kind: Literal["extraction", "resolution", "context"]
    rationale: str = Field(min_length=1, max_length=2000)
    conditions: dict[str, str] = Field(max_length=20)
    action: Literal["require_review", "prefer_definition", "exclude_candidate"]
    regression_case_ids: list[str] = Field(min_length=1, max_length=200)
    state: Literal["proposed", "accepted", "rejected"] = "proposed"


class ManagedKnowledgeRecord(Contract):
    """Immutable management version; logical identity selects its CAS head."""

    id: str
    logical_id: str
    version: int = Field(ge=1)
    previous_id: str | None
    corpus_id: str
    record: dict[str, Any]
    document_ids: list[str]
    evidence_refs: list[str]
    source_manifest: list[dict[str, Any]]
    source_budget: dict[str, int]
    actor_id: str
    execution_enabled: Literal[False] | None = None
    regression_id: str | None = None
    source_graph: str | None = None
    source_graph_revision: int | None = None


class ManagedKnowledgeHistory(Contract):
    items: list[ManagedKnowledgeRecord]
    complete: bool


class ConflictDetectionResult(ManagedKnowledgeHistory):
    scanned: int = Field(ge=0, le=200)
    method: str
