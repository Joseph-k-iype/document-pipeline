"""Evaluation reports, explicit threshold decisions and deterministic aggregation."""

from __future__ import annotations

import inspect
from collections import Counter
from typing import Literal

from pydantic import Field, JsonValue

from .base import Contract, new_id
from .contracts import EvaluationCase, MetricDefinition, Threshold
from .provenance import AggregateRecord, EvaluationProvenance, ObservationRecord


class ThresholdResult(Contract):
    threshold: Threshold
    measured: float | None = None
    passed: bool = False
    reason: str


class EvaluationReport(Contract):
    id: str = Field(default_factory=new_id)
    run_id: str
    status: Literal["complete", "partial", "failed", "cancelled"]
    input_digest: str
    comparison_digest: str
    metric_definitions: tuple[MetricDefinition, ...]
    cases: tuple[EvaluationCase, ...]
    observations: tuple[ObservationRecord, ...]
    aggregates: tuple[AggregateRecord, ...]
    threshold_results: tuple[ThresholdResult, ...] = ()
    provenance: EvaluationProvenance
    artifacts: dict[str, JsonValue] = Field(default_factory=dict)
    usage: dict[str, float] = Field(default_factory=dict)
    usage_complete: bool = False

    @property
    def passed(self):
        return (
            self.status not in {"failed", "cancelled"}
            and bool(self.threshold_results)
            and all(t.passed for t in self.threshold_results)
        )


def threshold_result(threshold, aggregate):
    if aggregate is None or aggregate.value is None or aggregate.denominator == 0:
        return ThresholdResult(threshold=threshold, reason="unassessed")
    if aggregate.failed or aggregate.unassessed:
        return ThresholdResult(
            threshold=threshold, measured=aggregate.value, reason="incomplete_evaluation"
        )
    if threshold.maximum_regression is not None:
        return ThresholdResult(
            threshold=threshold, measured=aggregate.value, reason="baseline_required"
        )
    passed = (threshold.minimum is None or aggregate.value >= threshold.minimum) and (
        threshold.maximum is None or aggregate.value <= threshold.maximum
    )
    return ThresholdResult(
        threshold=threshold,
        measured=aggregate.value,
        passed=passed,
        reason="passed" if passed else "outside_bounds",
    )


async def aggregate(metric, observations, *, context, slice_name=None):
    definition = metric.definition
    valid = [r.observation for r in observations if r.observation.status == "assessed"]
    states = Counter(r.observation.status for r in observations)
    denominator = sum(o.denominator for o in valid)
    counts: dict[str, float] = {}
    for observation in valid:
        for name, value in observation.counts.items():
            counts[name] = counts.get(name, 0) + value
    values = [o.value for o in valid if o.value is not None and o.denominator > 0]
    value = None
    if valid and denominator:
        kind = definition.aggregation
        if kind == "custom":
            value = metric.reducer(tuple(valid))
            if inspect.isawaitable(value):
                value = await value
        elif kind in {"precision", "recall", "f1"}:
            tp, fp, fn = (counts.get(k, 0) for k in ("tp", "fp", "fn"))
            bottom = (
                tp + fp
                if kind == "precision"
                else tp + fn
                if kind == "recall"
                else 2 * tp + fp + fn
            )
            value = (2 * tp if kind == "f1" else tp) / bottom if bottom else None
            denominator = int(bottom)
        elif kind == "ratio":
            value = (
                sum(
                    o.numerator if o.numerator is not None else (o.value or 0) * o.denominator
                    for o in valid
                )
                / denominator
            )
        elif values:
            value = sum(values) if kind == "sum" else sum(values) / len(values)
    return AggregateRecord(
        context=context,
        metric_id=definition.id,
        slice=slice_name,
        value=value,
        denominator=denominator,
        counts=counts,
        assessed=states["assessed"],
        unassessed=states["unassessed"],
        failed=states["failed"],
        contributing_refs=tuple(r.id for r in observations),
        reducer_ref=definition.reducer_revision or definition.aggregation,
    )
