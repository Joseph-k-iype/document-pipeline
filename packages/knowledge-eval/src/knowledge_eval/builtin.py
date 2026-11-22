"""Deterministic, explainable metrics; no inference or remote calls."""

from __future__ import annotations

from .base import canonical
from .contracts import MetricDefinition, MetricObservation
from .metrics import FunctionMetric


def _metric(name, scorer, *, requirements=(), aggregation="ratio", direction="higher", config=None):
    return FunctionMetric(
        MetricDefinition(
            id="knowledge:" + name,
            revision="1",
            meaning=name.replace("_", " "),
            requirements=requirements,
            aggregation=aggregation,
            direction=direction,
            config=config or {},
            implementation="knowledge_eval.builtin",
            package_version="0.1.0",
        ),
        scorer,
    )


def _binary(ok, subject, reason=None, evidence=()):
    return MetricObservation(
        value=float(ok),
        numerator=float(ok),
        denominator=1,
        subject_refs=(subject,),
        evidence_refs=tuple(evidence),
        reason_code=None if ok else reason,
    )


def reference_integrity():
    async def score(case, context):
        snapshot = case.snapshot
        entity_ids = {e.id for e in snapshot.entities}
        evidence_ids = {e.id for e in snapshot.evidence}
        sources = {s.id: s for s in snapshot.sources}
        result: list[MetricObservation] = []
        for item in (*snapshot.entities, *snapshot.claims):
            for ref in item.evidence_ids:
                result.append(_binary(ref in evidence_ids, item.id, "dangling_evidence", (ref,)))
        for claim in snapshot.claims:
            result.append(
                _binary(
                    claim.subject_id in entity_ids
                    and (claim.object_id is None or claim.object_id in entity_ids),
                    claim.id,
                    "dangling_endpoint",
                )
            )
            result.append(_binary(bool(claim.evidence_ids), claim.id, "missing_evidence"))
        for evidence in snapshot.evidence:
            result.append(_binary(evidence.source_id in sources, evidence.id, "dangling_source"))
            text = await context.source(evidence.source_id)
            if text is None:
                result.append(
                    MetricObservation(
                        status="unassessed",
                        denominator=0,
                        subject_refs=(evidence.id,),
                        reason_code="unresolved_source",
                    )
                )
            else:
                result.append(
                    _binary(
                        0 <= evidence.start < evidence.end <= len(text), evidence.id, "invalid_span"
                    )
                )
        return result

    return _metric("reference_integrity", score)


def source_span_fidelity():
    async def score(case, context):
        result: list[MetricObservation] = []
        for evidence in case.snapshot.evidence:
            text = await context.source(evidence.source_id)
            if text is None or evidence.quote is None:
                result.append(
                    MetricObservation(
                        status="unassessed",
                        denominator=0,
                        subject_refs=(evidence.id,),
                        reason_code="unresolved_source" if text is None else "missing_quote",
                    )
                )
            else:
                valid = 0 <= evidence.start < evidence.end <= len(text)
                result.append(
                    _binary(
                        valid and text[evidence.start : evidence.end] == evidence.quote,
                        evidence.id,
                        "quote_mismatch" if valid else "invalid_span",
                        (evidence.id,),
                    )
                )
        return result

    return _metric("source_span_fidelity", score)


def duplicate_rate(*, kind="claim"):
    if kind not in {"entity", "claim"}:
        raise ValueError("Duplicate kind must be entity or claim")

    def score(case, context):
        items = case.snapshot.entities if kind == "entity" else case.snapshot.claims
        seen = set()
        result: list[MetricObservation] = []
        for item in items:
            # Names alone never establish real-world identity. Hosts may declare
            # a canonical identity; otherwise distinct entity IDs stay distinct.
            key = (
                canonical([item.attributes.get("canonical_id", item.id), sorted(item.types)])
                if kind == "entity"
                else canonical(
                    [
                        item.subject_id,
                        item.predicate,
                        item.object_id,
                        item.literal,
                        item.datatype,
                        item.language,
                        item.qualifiers,
                    ]
                )
            )
            duplicate = key in seen
            seen.add(key)
            result.append(_binary(duplicate, item.id))
        return result

    return _metric(kind + "_duplicate_rate", score, direction="lower")


def processing_coverage():
    def score(case, context):
        coverage = case.snapshot.coverage
        if not coverage.expected:
            return MetricObservation(
                status="unassessed", denominator=0, reason_code="no_expected_units"
            )
        return MetricObservation(
            value=coverage.accepted / coverage.expected,
            numerator=coverage.accepted,
            denominator=coverage.expected,
            counts={
                "accepted": coverage.accepted,
                "failed": coverage.failed,
                "pending": coverage.pending,
            },
        )

    return _metric("processing_coverage", score, requirements=("coverage",))


def label_score(*, kind="claim", score="f1"):
    if kind not in {"entity", "claim"} or score not in {"precision", "recall", "f1"}:
        raise ValueError("Expected entity/claim and precision/recall/f1")

    def evaluate(case, context):
        reference = case.reference
        if score in {"precision", "f1"} and not reference.exhaustive:
            return MetricObservation(
                status="unassessed", denominator=0, reason_code="nonexhaustive_labels"
            )
        predicted = case.snapshot.entities if kind == "entity" else case.snapshot.claims
        labels = reference.entities if kind == "entity" else reference.claims
        scope = reference.scope_entity_ids if kind == "entity" else reference.scope_claim_ids
        if scope is not None:
            predicted = tuple(p for p in predicted if p.id in scope)
        alignment = reference.entity_alignment

        def key(item, mapping):
            if kind == "entity":
                return canonical([mapping.get(item.id, item.id), sorted(item.types)])
            return canonical(
                [
                    mapping.get(item.subject_id, item.subject_id),
                    item.predicate,
                    mapping.get(item.object_id, item.object_id),
                    item.literal,
                    item.datatype,
                    item.language,
                    item.qualifiers,
                ]
            )

        predicted_keys = {key(item, alignment) for item in predicted}
        label_keys = {key(item, {}) for item in labels}
        tp = len(predicted_keys & label_keys)
        fp = len(predicted_keys - label_keys) if reference.exhaustive else 0
        fn = len(label_keys - predicted_keys)
        bottom = (
            tp + fp if score == "precision" else tp + fn if score == "recall" else 2 * tp + fp + fn
        )
        if not bottom:
            return MetricObservation(
                status="unassessed", denominator=0, reason_code="zero_denominator"
            )
        return MetricObservation(
            value=(2 * tp if score == "f1" else tp) / bottom,
            denominator=bottom,
            counts={"tp": tp, "fp": fp, "fn": fn},
            subject_refs=tuple(p.id for p in predicted),
            matched_label_refs=tuple(p.id for p in labels if key(p, {}) in predicted_keys),
            unmatched_label_refs=tuple(p.id for p in labels if key(p, {}) not in predicted_keys),
        )

    metric = _metric(
        kind + "_" + score,
        evaluate,
        requirements=("labels",),
        aggregation=score,
        config={"kind": kind, "matching": "aligned-exact-qualifier-sensitive-v1"},
    )
    return metric


def ontology_conformance():
    def score(case, context):
        ontology = case.snapshot.ontology
        entities = {e.id: e for e in case.snapshot.entities}
        result: list[MetricObservation] = []
        for entity in entities.values():
            if ontology.entity_types:
                result.extend(
                    _binary(t in ontology.entity_types, entity.id, "unknown_type")
                    for t in entity.types
                )
        for claim in case.snapshot.claims:
            valid = not ontology.predicates or claim.predicate in ontology.predicates
            if claim.predicate in ontology.domains:
                subject = entities.get(claim.subject_id)
                valid &= subject is not None and bool(
                    set(subject.types) & set(ontology.domains[claim.predicate])
                )
            if claim.predicate in ontology.ranges:
                obj = entities.get(claim.object_id)
                valid &= obj is not None and bool(
                    set(obj.types) & set(ontology.ranges[claim.predicate])
                )
            result.append(_binary(valid, claim.id, "ontology_constraint_violation"))
        return result

    return _metric("ontology_conformance", score, requirements=("ontology",))
