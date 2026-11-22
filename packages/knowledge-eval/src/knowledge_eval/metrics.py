"""Trusted metric extensions. Serialized configuration never loads Python code."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from .contracts import EvaluationCase, MetricDefinition, MetricObservation, Threshold


class Metric(Protocol):
    definition: MetricDefinition

    def evaluate(self, case: EvaluationCase, context: Any) -> Any: ...


@dataclass(frozen=True)
class FunctionMetric:
    definition: MetricDefinition
    scorer: Callable
    reducer: (
        Callable[[Sequence[MetricObservation]], float | None | Awaitable[float | None]] | None
    ) = None

    def evaluate(self, case, context):
        return self.scorer(case, context)


@dataclass(frozen=True)
class EvaluationSuite:
    metrics: tuple[Metric, ...]
    thresholds: tuple[Threshold, ...] = ()
    metric_timeout_seconds: float = 60
    judge_timeout_seconds: float = 30
    max_judge_calls: int = 100
    judge_retries: int = 0

    def __post_init__(self):
        import math

        object.__setattr__(self, "metrics", tuple(self.metrics))
        object.__setattr__(
            self,
            "thresholds",
            tuple(Threshold.model_validate(t.model_dump()) for t in self.thresholds),
        )
        if not all(
            math.isfinite(v) and v > 0
            for v in (self.metric_timeout_seconds, self.judge_timeout_seconds)
        ):
            raise ValueError("Timeouts must be finite and positive")
        if self.max_judge_calls < 0 or self.judge_retries < 0:
            raise ValueError("Judge budgets must be nonnegative")
        definitions = [
            MetricDefinition.model_validate(m.definition.model_dump()) for m in self.metrics
        ]
        if len({d.id for d in definitions}) != len(definitions):
            raise ValueError("Metric identities must be unique")
        for metric, definition in zip(self.metrics, definitions, strict=True):
            if definition.aggregation == "custom" and not callable(
                getattr(metric, "reducer", None)
            ):
                raise ValueError("Custom metrics require an explicit reducer")
        ids = {d.id for d in definitions}
        if any(t.metric_id not in ids for t in self.thresholds):
            raise ValueError("Threshold references an unknown metric")

    @property
    def configuration(self):
        return {
            "metrics": [m.definition.model_dump(mode="json") for m in self.metrics],
            "thresholds": [t.model_dump(mode="json") for t in self.thresholds],
            "budgets": {
                "metric_timeout_seconds": self.metric_timeout_seconds,
                "judge_timeout_seconds": self.judge_timeout_seconds,
                "max_judge_calls": self.max_judge_calls,
                "judge_retries": self.judge_retries,
            },
        }
