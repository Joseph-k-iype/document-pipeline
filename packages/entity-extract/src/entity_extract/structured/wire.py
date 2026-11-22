"""Small provider contracts; evidence IDs are resolved only by the SDK."""

from typing import Literal

from pydantic import Field

from ..contracts import Contract
from ..semantic import ClaimContext
from .vocabulary import KINDS, PREDICATES


class GroundedText(Contract):
    value: str | None = Field(default=None, min_length=1, max_length=2000)
    evidence_ids: tuple[str, ...] = Field(min_length=1, max_length=12)


class Term(Contract):
    label: str = Field(min_length=1, max_length=300)
    kind: str = Field(json_schema_extra={"enum": list(KINDS)})
    evidence_ids: tuple[str, ...] = Field(min_length=1, max_length=12)


class ContextField(ClaimContext):
    evidence_ids: tuple[str, ...] = Field(min_length=1, max_length=12)


class CandidateFields(Contract):
    id: str = Field(min_length=1, max_length=100)
    subject: Term
    predicate: str = Field(json_schema_extra={"enum": list(PREDICATES)})
    conditions: tuple[GroundedText, ...] = Field(default=(), max_length=12)
    context: tuple[ContextField, ...] = Field(default=(), max_length=16)
    evidence_ids: tuple[str, ...] = Field(min_length=1, max_length=12)
    polarity: Literal["positive", "negative"]
    modality: Literal["asserted", "conditional", "possible", "planned"]


class ResourceCandidate(CandidateFields):
    predicate: str = Field(
        json_schema_extra={"enum": [k for k, v in PREDICATES.items() if v in {None, "resource"}]}
    )
    object: Term
    literal: None = None


class LiteralCandidate(CandidateFields):
    predicate: str = Field(
        json_schema_extra={"enum": [k for k, v in PREDICATES.items() if v in {None, "literal"}]}
    )
    object: None = None
    literal: GroundedText


Candidate = ResourceCandidate | LiteralCandidate


class CandidateBatch(Contract):
    candidates: tuple[Candidate, ...] = Field(max_length=12)


class Judgment(Contract):
    id: str
    reason: str = Field(
        min_length=1,
        max_length=1500,
        description="Explain the exact source relationship and candidate agent/action/patient or parameter/value/conditions BEFORE deciding. Identify any wrong role, kind, unresolved identity, non-atomic literal, missing scope or hypothesis; quotation overlap is insufficient.",
    )
    outcome: Literal["supported", "repair_required", "insufficient", "source_conflict"]
    subject_correct: bool = Field(
        description="True iff subject label, entity kind and scoped identity are all correct; matching words alone is insufficient."
    )
    predicate_correct: bool = Field(
        description="True iff relation meaning, roles and direction match this exact source claim."
    )
    value_correct: bool = Field(
        description="True iff the resource object OR the literal value is correct, including kind/identity/value. A null object is expected for literal claims; assess the literal instead."
    )
    modality_correct: bool = Field(
        description="True iff asserted/conditional/possible/planned modality matches the source and qualifiers."
    )
    scope_complete: bool = Field(
        description="True iff essential system/model/dataset/metric/threshold/example/parameter scope is explicit and correct."
    )
    conditions_complete: bool = Field(
        description="True iff every essential hypothesis and applicable numbered assumption is retained, including conditions outside the primary window."
    )
    polarity_correct: bool

    @property
    def failed_checks(self):
        return tuple(
            name
            for name in (
                "subject_correct",
                "predicate_correct",
                "value_correct",
                "scope_complete",
                "conditions_complete",
                "polarity_correct",
                "modality_correct",
            )
            if not getattr(self, name)
        )

    @property
    def explanation(self):
        if self.failed_checks:
            return "Failed checks: " + ", ".join(self.failed_checks) + ". " + self.reason
        return self.reason

    @property
    def supported(self):
        return self.outcome == "supported" and all(
            (
                self.subject_correct,
                self.predicate_correct,
                self.value_correct,
                self.modality_correct,
                self.scope_complete,
                self.conditions_complete,
                self.polarity_correct,
            )
        )


class Judgments(Contract):
    decisions: tuple[Judgment, ...] = Field(max_length=12)
