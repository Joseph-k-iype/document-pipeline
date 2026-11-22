"""Database-neutral semantic and mutation contracts."""

import json
import math
from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator, model_serializer, model_validator

from .contracts import Contract

AssertionState = Literal[
    "candidate",
    "policy_approved",
    "needs_review",
    "human_verified",
    "rejected",
    "superseded",
    "retracted",
]


class EntityRecord(Contract):
    id: str = Field(min_length=1, max_length=256)
    label: str = Field(min_length=1, max_length=1000)
    kind: str = "urn:knowledge-docs:Entity"


class TemporalInterval(Contract):
    """An unknown endpoint remains open; valid time never implies recorded time."""

    start: datetime | None = None
    end: datetime | None = None

    @field_validator("start", "end", mode="before")
    @classmethod
    def explicit_time(cls, value):
        if value is not None and not isinstance(value, (str, datetime)):
            raise ValueError("Temporal endpoints require ISO text or datetime values")
        return value

    @model_validator(mode="after")
    def interval_contract(self):
        if any(value is not None and value.utcoffset() is None for value in (self.start, self.end)):
            raise ValueError("Temporal endpoints require explicit time zones")
        if self.start is not None and self.end is not None and self.start > self.end:
            raise ValueError("Temporal interval start must not follow its end")
        return self


class SourceTime(Contract):
    """Exact source wording and stated granularity, without inventing an instant."""

    value: str = Field(min_length=1, max_length=1000)
    precision: Literal["year", "month", "day", "minute", "second", "unspecified"] = "unspecified"
    role: Literal["valid_time", "recorded_time", "other"] = "valid_time"
    evidence_refs: tuple[str, ...] = ()


class AssertionValidity(Contract):
    valid_time: TemporalInterval | None = None
    recorded_time: TemporalInterval | None = None
    source_times: tuple[SourceTime, ...] | None = Field(default=None, max_length=20)

    @model_serializer(mode="wrap")
    def legacy_time_dump(self, handler):
        result = handler(self)
        if self.source_times is None:
            result.pop("source_times", None)
        return result


class QualifiedQuantity(Contract):
    value: str = Field(min_length=1, max_length=1000)
    unit: str | None = Field(default=None, max_length=256)
    supporting_refs: list[str] = Field(default_factory=list, max_length=200)


class ClaimContext(Contract):
    role: Literal[
        "system",
        "model",
        "dataset",
        "metric",
        "threshold",
        "experiment",
        "parameter",
        "value_role",
        "unit",
        "example",
        "theorem",
        "assumption",
        "scope",
        "task",
        "owner",
    ]
    value: str = Field(min_length=1, max_length=2000)
    entity_id: str | None = None


class FieldSupport(Contract):
    field: str = Field(
        pattern=r"^/(?:subject|object|literal|predicate|polarity|modality|conditions/\d+|context/\d+)$"
    )
    evidence_indices: tuple[int, ...] = Field(min_length=1, max_length=20)

    @field_validator("evidence_indices")
    @classmethod
    def valid_indices(cls, value):
        if min(value) < 0 or len(set(value)) != len(value):
            raise ValueError("Field evidence indices must be nonnegative and unique")
        return value


class AssertionQualifiers(Contract):
    polarity: Literal["positive", "negative", "unknown"] = "unknown"
    modality: Literal["asserted", "possible", "planned", "conditional", "unknown"] = "unknown"
    attribution: str | None = Field(default=None, max_length=2000)
    conditions: list[str] = Field(default_factory=list, max_length=200)
    quantities: list[QualifiedQuantity] = Field(default_factory=list, max_length=200)
    supporting_refs: list[str] = Field(default_factory=list, max_length=200)
    context: tuple[ClaimContext, ...] | None = Field(default=None, max_length=40)
    field_support: tuple[FieldSupport, ...] | None = Field(default=None, max_length=100)
    scope_id: str | None = None
    semantic_status: Literal["supported", "needs_review", "rejected"] | None = None

    @model_serializer(mode="wrap")
    def preserve_legacy_shape(self, handler):
        result = handler(self)
        for field in ("context", "field_support", "scope_id", "semantic_status"):
            if getattr(self, field) is None:
                result.pop(field, None)
        return result


class SupportGroup(Contract):
    id: str = Field(min_length=1, max_length=256)
    document_ids: list[str] = Field(min_length=1, max_length=200)
    evidence_refs: list[str] = Field(min_length=1, max_length=200)


class AssertionRecord(Contract):
    id: str = Field(min_length=1, max_length=256)
    subject_id: str = Field(min_length=1, max_length=256)
    predicate_uri: str = Field(min_length=1, max_length=2000)
    object_id: str | None = Field(default=None, min_length=1, max_length=256)
    literal: str | None = None
    datatype: str | None = None
    language: str | None = None
    state: AssertionState = "candidate"
    document_ids: list[str] = Field(min_length=1)
    evidence_refs: list[str] = Field(min_length=1)
    ontology_version: str = ""
    schema_version: Literal[2] | None = None
    qualifiers: AssertionQualifiers | None = None
    validity: AssertionValidity | None = None
    support_groups: list[SupportGroup] | None = Field(default=None, max_length=200)

    @model_serializer(mode="wrap")
    def legacy_compatible_dump(self, handler):
        result = handler(self)
        for name in ("schema_version", "qualifiers", "validity", "support_groups"):
            if getattr(self, name) is None:
                result.pop(name, None)
        return result

    @model_validator(mode="after")
    def object_contract(self):
        if (self.object_id is None) == (self.literal is None):
            raise ValueError("An assertion requires exactly one resource or literal object")
        if self.schema_version is None and any(
            value is not None for value in (self.qualifiers, self.validity, self.support_groups)
        ):
            raise ValueError("Qualified assertions require schema_version=2")
        return self


def permits_positive_shortcut(assertion: AssertionRecord) -> bool:
    """Legacy data keeps legacy behavior; v2 unknowns never assert positive facts."""
    if assertion.schema_version is None:
        return True
    qualifiers = assertion.qualifiers
    return bool(
        qualifiers is not None
        and qualifiers.polarity == "positive"
        and qualifiers.modality == "asserted"
        and qualifiers.attribution is None
        and not qualifiers.conditions
        and not qualifiers.context
        and qualifiers.scope_id is None
        and qualifiers.semantic_status not in {"needs_review", "rejected"}
    )


class AssertionDecision(Contract):
    id: str
    state: AssertionState
    rationale: str = Field(min_length=1)
    actor_id: str = Field(min_length=1)


class SemanticRecord(Contract):
    """Opaque immutable semantic payload, authoritative in the graph product."""

    id: str = Field(min_length=1, max_length=256)
    kind: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z][A-Za-z0-9_.:-]*$")
    payload_json: str = Field(min_length=2, max_length=1_000_000)
    document_ids: list[str] = Field(default_factory=list, max_length=200)
    evidence_refs: list[str] = Field(default_factory=list, max_length=200)

    @field_validator("payload_json")
    @classmethod
    def object_json(cls, value):
        def invalid_constant(_):
            raise ValueError("Semantic payload requires finite JSON values")

        def finite_float(text):
            number = float(text)
            if not math.isfinite(number):
                raise ValueError("Semantic payload requires finite JSON values")
            return number

        if len(value.encode("utf-8")) > 1_000_000:
            raise ValueError("Semantic payload exceeds its native byte budget")
        try:
            parsed = json.loads(value, parse_constant=invalid_constant, parse_float=finite_float)
        except (ValueError, TypeError, RecursionError) as exc:
            raise ValueError("Semantic payload requires a finite JSON object") from exc
        if not isinstance(parsed, dict):
            raise ValueError("Semantic payload requires a JSON object")
        return value


class GraphMutation(Contract):
    operation_id: str = Field(min_length=1, max_length=256)
    expected_revision: int = Field(ge=0)
    entities: list[EntityRecord] = Field(default_factory=list, max_length=200)
    assertions: list[AssertionRecord] = Field(default_factory=list, max_length=200)
    decisions: list[AssertionDecision] = Field(default_factory=list, max_length=200)
    approval_refs: list[str] = Field(default_factory=list)

    records: list[SemanticRecord] | None = Field(default=None, max_length=200)
    purge_record_ids: list[str] | None = Field(default=None, max_length=200)

    @model_serializer(mode="wrap")
    def legacy_compatible_dump(self, handler):
        result = handler(self)
        for name in ("records", "purge_record_ids"):
            if getattr(self, name) is None:
                result.pop(name, None)
        return result
