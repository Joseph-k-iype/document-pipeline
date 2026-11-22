"""Offline external knowledge, custom metric, provenance and a CI comparison."""

import argparse

from knowledge_eval import (
    EvaluationCase,
    EvaluationSuite,
    FunctionMetric,
    KnowledgeEvaluator,
    KnowledgeSnapshot,
    MetricDefinition,
    Threshold,
    compare,
    export_report,
)
from knowledge_eval.builtin import reference_integrity, source_span_fidelity


def currency_retained(case, context):
    return [
        {"value": float("€" in (claim.literal or "")), "subject_refs": (claim.id,)}
        for claim in case.snapshot.claims
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", help="Explicit authorized report destination")
    args = parser.parse_args()
    snapshot = KnowledgeSnapshot(
        id="invoice",
        revision="1",
        producer={"name": "external", "revision": "1"},
        sources=({"id": "s", "version": "1", "text": "Zoë paid €5."},),
        entities=({"id": "zoe", "label": "Zoë"},),
        claims=(
            {
                "id": "c",
                "subject_id": "zoe",
                "predicate": "paid",
                "literal": "€5",
                "evidence_ids": ("e",),
            },
        ),
        evidence=({"id": "e", "source_id": "s", "start": 0, "end": 12, "quote": "Zoë paid €5."},),
    )
    custom = FunctionMetric(
        MetricDefinition(
            id="finance:currency", revision="1", meaning="Payment preserves the euro currency"
        ),
        currency_retained,
    )
    evaluator = KnowledgeEvaluator(
        EvaluationSuite(metrics=(reference_integrity(), source_span_fidelity(), custom))
    )
    case = EvaluationCase(id="invoice", snapshot=snapshot)
    baseline, candidate = evaluator.evaluate([case]), evaluator.evaluate([case])
    comparison = compare(
        candidate, baseline, thresholds=(Threshold(metric_id="finance:currency", minimum=1),)
    )
    assert comparison.passed
    lineage = candidate.provenance.lineage(candidate.aggregates[0].id)
    print(
        f"status={candidate.status} metrics={len(candidate.aggregates)} lineage_records={len(lineage.records)} passed={comparison.passed}"
    )
    if args.output:
        receipt = export_report(candidate, args.output)
        print(f"export_sha256={receipt.content_sha256} size_bytes={receipt.size_bytes}")


if __name__ == "__main__":
    main()
