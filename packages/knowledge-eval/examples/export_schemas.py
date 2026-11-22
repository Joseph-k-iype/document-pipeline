"""Regenerate versioned structural schemas from public Pydantic contracts."""

from pathlib import Path

from knowledge_eval import (
    EvaluationCase,
    EvaluationProvenance,
    EvaluationReport,
    KnowledgeSnapshot,
    MetricDefinition,
    MetricObservation,
)
from knowledge_eval.base import canonical
from knowledge_eval.comparison import ComparisonResult


def main():
    destination = Path(__file__).resolve().parents[1] / "schemas"
    destination.mkdir(exist_ok=True)
    for contract in (
        KnowledgeSnapshot,
        EvaluationCase,
        MetricDefinition,
        MetricObservation,
        EvaluationReport,
        EvaluationProvenance,
        ComparisonResult,
    ):
        (destination / (contract.__name__ + ".1.0.json")).write_bytes(
            canonical(contract.model_json_schema()) + b"\n"
        )


if __name__ == "__main__":
    main()
