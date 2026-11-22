"""Optional neutral metrics for explicitly bounded structured tuple references."""

import re
import unicodedata
from decimal import Decimal, InvalidOperation
from typing import Literal

from pydantic import Field

from ..contracts import Contract
from ..identity import digest


class ReferenceCase(Contract):
    id: str
    predicates: tuple[str, ...] = Field(min_length=1)
    inverse_predicates: tuple[str, ...] = ()
    subject: tuple[str, ...] = ()
    object: tuple[str, ...] = ()
    subject_match: Literal["exact", "contains"] = "exact"
    object_match: Literal["exact", "contains"] = "exact"
    literal: str | None = None
    literal_terms: tuple[str, ...] = ()
    context: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    conditions: tuple[str, ...] = ()
    parameter: tuple[str, ...] = ()
    subject_types: tuple[str, ...] = ()
    pages: tuple[int, ...] = ()
    expected: Literal["supported", "source_conflict"] = "supported"
    alternatives: tuple[str, ...] = ()
    polarity: Literal["positive", "negative"] = "positive"
    modality: Literal["asserted", "conditional", "possible", "planned"] | None = None


def _normal(value):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", value)).strip().casefold()


def _contains(value, term):
    return bool(re.search(r"(?<!\w)" + re.escape(_normal(term)) + r"(?!\w)", _normal(value)))


def _equal_value(left, right):
    if left is None:
        return False
    try:
        return Decimal(left) == Decimal(right)
    except InvalidOperation:
        return _normal(left) == _normal(right)


def _score(snapshot, cases):
    cases = [ReferenceCase.model_validate(c) for c in cases]
    if len({c.id for c in cases}) != len(cases):
        raise ValueError("Reference case IDs are duplicated")
    entities = {e.id: e for e in snapshot.entities}
    evidence = {e.id: e for e in snapshot.evidence}
    pages = snapshot.producer_artifacts.get("source_pages", {})
    results = []
    for ref in cases:
        matches = []
        supported_conflicts = []
        for claim in snapshot.claims:
            q = claim.qualifiers
            allowed_statuses = (
                {"needs_review", "supported"}
                if ref.expected == "source_conflict"
                else {"supported"}
            )
            if q.get("semantic_status") not in allowed_statuses:
                continue
            if q.get("polarity") != ref.polarity:
                continue
            if ref.modality is not None and q.get("modality") != ref.modality:
                continue
            predicate = claim.predicate.rsplit(":", 1)[-1]
            inverse = predicate in ref.inverse_predicates
            if predicate not in ref.predicates and not inverse:
                continue
            if inverse and claim.object_id is None:
                continue
            subject = entities[claim.object_id if inverse else claim.subject_id]
            object_id = claim.subject_id if inverse else claim.object_id
            if ref.subject and not any(
                (
                    _normal(subject.label) == _normal(v)
                    if ref.subject_match == "exact"
                    else _contains(subject.label, v)
                )
                for v in ref.subject
            ):
                continue
            if ref.subject_types and not any(
                t.rsplit(":", 1)[-1] in ref.subject_types for t in subject.types
            ):
                continue
            if ref.object and (
                not object_id
                or not any(
                    (
                        _normal(entities[object_id].label) == _normal(v)
                        if ref.object_match == "exact"
                        else _contains(entities[object_id].label, v)
                    )
                    for v in ref.object
                )
            ):
                continue
            if ref.literal is not None and not _equal_value(claim.literal, ref.literal):
                continue
            if ref.literal_terms and (
                claim.literal is None
                or not all(_contains(claim.literal, v) for v in ref.literal_terms)
            ):
                continue
            context = q.get("context") or []
            if ref.parameter:
                names = [c["value"] for c in context if c["role"] == "parameter"]
                if any(t.endswith(":parameter") for t in subject.types):
                    names.append(subject.label)
                if not any(_contains(n, v) for n in names for v in ref.parameter):
                    continue
            if any(
                not all(
                    any(c["role"] == role and _contains(c["value"], v) for c in context)
                    for v in values
                )
                for role, values in ref.context.items()
            ):
                continue
            if not all(_contains(" ".join(q.get("conditions") or []), v) for v in ref.conditions):
                continue
            if ref.pages and not any(
                pages.get(evidence[e].source_id) in ref.pages for e in claim.evidence_ids
            ):
                continue
            if ref.expected == "source_conflict" and q.get("semantic_status") == "supported":
                supported_conflicts.append(claim)
            else:
                matches.append(claim)
        passed = bool(matches)
        if ref.expected == "source_conflict":
            passed = (
                not supported_conflicts
                and bool(ref.alternatives)
                and all(any(_equal_value(c.literal, v) for c in matches) for v in ref.alternatives)
            )
        results.append(
            {
                "id": ref.id,
                "status": "matched" if passed else "missing",
                "claims": [c.id for c in matches],
                **(
                    {"supported_conflicts": [c.id for c in supported_conflicts]}
                    if supported_conflicts
                    else {}
                ),
            }
        )
    matched = sum(c["status"] == "matched" for c in results)
    return {
        "revision": "structured-reference-v1",
        "required": len(cases),
        "matched": matched,
        "passed": bool(cases) and matched == len(cases),
        "cases": results,
        "reference_digest": digest([c.model_dump(mode="json") for c in cases]),
        "scope": "explicit_reviewable_references_not_exhaustive_or_expert_adjudicated",
    }


def evaluate_reference_cases(result, cases):
    from ..knowledge_evaluation import from_extraction

    return _score(from_extraction(result), cases)


def structured_reference_metric(cases):
    from knowledge_eval import FunctionMetric, MetricDefinition, MetricObservation

    cases = [ReferenceCase.model_validate(c).model_dump(mode="json") for c in cases]

    def score(case, context):
        report = _score(case.snapshot, cases)
        artifact = context.artifact("structured-reference-results", report)
        if not report["required"]:
            return MetricObservation(status="unassessed", reason_code="no_reference_cases")
        return MetricObservation(
            value=report["matched"] / report["required"],
            numerator=report["matched"],
            denominator=report["required"],
            explanation_artifact_ref=artifact,
        )

    return FunctionMetric(
        MetricDefinition(
            id="structured-reference-coverage",
            revision="1",
            meaning="Required complete tuples and semantic fields matched within explicit reference scope",
            config={"reference_cases": cases, "reference_digest": digest(cases)},
        ),
        score,
    )
