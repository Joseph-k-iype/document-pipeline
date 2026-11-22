"""Behavioral acceptance tests for the independent evaluator."""

import asyncio

import pytest
from knowledge_eval_test_support import fixture_case


def test_custom_metric_reruns_preserve_content_but_not_execution_identity():
    from knowledge_eval import EvaluationSuite, FunctionMetric, KnowledgeEvaluator, MetricDefinition

    metric = FunctionMetric(
        MetricDefinition(id="domain:currency", revision="1", meaning="Currency retained"),
        lambda case, context: {"value": 1, "denominator": 1, "subject_refs": ("c",)},
    )
    evaluator = KnowledgeEvaluator(EvaluationSuite(metrics=(metric,)))
    first, second = evaluator.evaluate([fixture_case()]), evaluator.evaluate([fixture_case()])
    assert first.aggregates[0].value == 1
    assert first.input_digest == second.input_digest
    assert first.run_id != second.run_id
    assert first.provenance.execution.status == "complete"
    assert first.provenance.completeness == "unknown"
    assert first.provenance.durability == "returned_only"
    assert first.model_validate_json(first.model_dump_json()) == first
    traversal = first.provenance.lineage(first.aggregates[0].id)
    assert {r.record_type for r in traversal.records} >= {
        "aggregate",
        "observation",
        "metric_execution",
        "input_manifest",
        "source",
        "claim",
    }


def test_sync_and_async_metric_failures_do_not_hide_valid_findings():
    from knowledge_eval import EvaluationSuite, FunctionMetric, KnowledgeEvaluator, MetricDefinition

    async def valid(case, context):
        await asyncio.sleep(0)
        return {"value": 0.75, "denominator": 1}

    def bad(case, context):
        return {"value": float("nan"), "denominator": 1}

    metrics = tuple(
        FunctionMetric(MetricDefinition(id=name, revision="1", meaning=name), fn)
        for name, fn in (("valid", valid), ("bad", bad))
    )
    report = KnowledgeEvaluator(EvaluationSuite(metrics=metrics)).evaluate([fixture_case()])
    assert report.status == "partial"
    assert report.aggregates[0].value == 0.75
    assert report.aggregates[1].failed == 1
    assert report.aggregates[1].value is None
    assert "NaN" not in report.model_dump_json()


def test_unlabeled_requirements_are_unassessed_and_cannot_pass_threshold():
    from knowledge_eval import (
        EvaluationSuite,
        FunctionMetric,
        KnowledgeEvaluator,
        MetricDefinition,
        Threshold,
    )

    def never(case, context):
        raise AssertionError("Must not invoke a labeled scorer without labels")

    metric = FunctionMetric(
        MetricDefinition(id="labeled", revision="1", meaning="Labeled", requirements=("labels",)),
        never,
    )
    report = KnowledgeEvaluator(
        EvaluationSuite(metrics=(metric,), thresholds=(Threshold(metric_id="labeled", minimum=0),))
    ).evaluate([fixture_case()])
    assert report.aggregates[0].unassessed == 1
    assert report.threshold_results[0].passed is False


@pytest.mark.asyncio
async def test_sync_entrypoint_in_event_loop_guides_to_async_api():
    from knowledge_eval import EvaluationSuite, KnowledgeEvaluator

    evaluator = KnowledgeEvaluator(EvaluationSuite(metrics=()))
    with pytest.raises(RuntimeError, match="aevaluate"):
        evaluator.evaluate([fixture_case()])


def test_invalid_references_survive_input_for_integrity_evaluation():
    from knowledge_eval import KnowledgeSnapshot

    snapshot = KnowledgeSnapshot(
        id="x",
        revision="1",
        claims=({"id": "c", "subject_id": "missing", "predicate": "p", "literal": "v"},),
        evidence=({"id": "e", "source_id": "missing", "start": -1, "end": -5},),
    )
    assert snapshot.claims[0].subject_id == "missing"
    with pytest.raises(ValueError, match="unique"):
        KnowledgeSnapshot(
            id="x",
            revision="1",
            entities=(
                {"id": "a", "label": "A"},
                {"id": "a", "label": "B"},
            ),
        )
