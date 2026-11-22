"""Pinned baseline comparisons. Incomparable reports never receive passing gates."""

from __future__ import annotations

from pydantic import Field

from .base import Contract, digest, new_id
from .contracts import Threshold
from .provenance import ComparisonRecord
from .report import EvaluationReport, ThresholdResult, threshold_result


class MetricDelta(Contract):
    metric_id: str
    slice: str | None = None
    candidate: float | None = None
    baseline: float | None = None
    delta: float | None = None


class ComparisonResult(Contract):
    id: str = Field(default_factory=new_id)
    comparable: bool
    reasons: tuple[str, ...] = ()
    deltas: tuple[MetricDelta, ...] = ()
    threshold_results: tuple[ThresholdResult, ...] = ()
    provenance: ComparisonRecord

    @property
    def passed(self):
        return (
            self.comparable
            and bool(self.threshold_results)
            and all(t.passed for t in self.threshold_results)
        )


def compare(candidate: EvaluationReport, baseline: EvaluationReport, *, thresholds=()):
    candidate = EvaluationReport.model_validate(candidate.model_dump())
    baseline = EvaluationReport.model_validate(baseline.model_dump())
    thresholds = tuple(Threshold.model_validate(t.model_dump()) for t in thresholds)
    reasons = []
    if candidate.comparison_digest != baseline.comparison_digest:
        reasons.append("input_or_scoring_configuration_mismatch")
    for field in ("tenant_id", "workspace_id", "corpus_id"):
        if getattr(candidate.provenance.execution.context, field) != getattr(
            baseline.provenance.execution.context, field
        ):
            raise PermissionError("Comparison crosses declared scope")
    comparable = not reasons
    old = {(a.metric_id, a.slice): a for a in baseline.aggregates}
    new = {(a.metric_id, a.slice): a for a in candidate.aggregates}
    definitions = {d.id: d for d in candidate.metric_definitions}
    deltas = []
    if comparable:
        for key, aggregate in new.items():
            previous = old.get(key)
            prior = previous.value if previous else None
            value = aggregate.value
            deltas.append(
                MetricDelta(
                    metric_id=key[0],
                    slice=key[1],
                    candidate=value,
                    baseline=prior,
                    delta=value - prior if value is not None and prior is not None else None,
                )
            )
    results = []
    for threshold in thresholds:
        if not comparable:
            results.append(ThresholdResult(threshold=threshold, reason="incomparable"))
            continue
        current, previous = (
            new.get((threshold.metric_id, threshold.slice)),
            old.get((threshold.metric_id, threshold.slice)),
        )
        if current is None or previous is None:
            results.append(ThresholdResult(threshold=threshold, reason="unknown_metric_or_slice"))
            continue
        if candidate.status in {"failed", "cancelled"} or baseline.status in {
            "failed",
            "cancelled",
        }:
            results.append(ThresholdResult(threshold=threshold, reason="incomplete_evaluation"))
            continue
        if threshold.maximum_regression is not None:
            if (
                current.value is None
                or previous.value is None
                or not current.denominator
                or not previous.denominator
                or current.failed
                or current.unassessed
                or previous.failed
                or previous.unassessed
            ):
                result = ThresholdResult(
                    threshold=threshold, measured=current.value, reason="incomplete_evaluation"
                )
            else:
                direction = definitions[threshold.metric_id].direction
                if direction == "neutral":
                    raise ValueError("Regression thresholds require higher/lower metric direction")
                regression = (
                    previous.value - current.value
                    if direction == "higher"
                    else current.value - previous.value
                )
                passed = (
                    regression <= threshold.maximum_regression
                    and (threshold.minimum is None or current.value >= threshold.minimum)
                    and (threshold.maximum is None or current.value <= threshold.maximum)
                )
                result = ThresholdResult(
                    threshold=threshold,
                    measured=current.value,
                    passed=passed,
                    reason="passed" if passed else "regression_or_bound_exceeded",
                )
        else:
            result = threshold_result(threshold, current)
        results.append(result)
    provenance = ComparisonRecord(
        context=candidate.provenance.execution.context,
        candidate_ref=candidate.id,
        baseline_ref=baseline.id,
        configuration_digest=candidate.comparison_digest,
        comparable=comparable,
        reasons=tuple(reasons),
        threshold_digest=digest(thresholds),
        metric_deltas={f"{d.metric_id}:{d.slice or 'all'}": d.delta for d in deltas},
    )
    return ComparisonResult(
        comparable=comparable,
        reasons=tuple(reasons),
        deltas=tuple(deltas),
        threshold_results=tuple(results),
        provenance=provenance,
    )
