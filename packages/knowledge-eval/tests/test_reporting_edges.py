import asyncio

import pytest
from knowledge_eval import (
    EvaluationCancelled,
    EvaluationSuite,
    FunctionMetric,
    KnowledgeEvaluator,
    MetricDefinition,
    Threshold,
    compare,
)
from knowledge_eval_test_support import fixture_case


@pytest.mark.asyncio
async def test_cancelled_report_cannot_pass_completed_metric_thresholds():
    async def cancel(c, x):
        raise asyncio.CancelledError()

    metrics = (
        FunctionMetric(
            MetricDefinition(id="ok", revision="1", meaning="ok"), lambda c, x: {"value": 1}
        ),
        FunctionMetric(MetricDefinition(id="cancel", revision="1", meaning="cancel"), cancel),
    )
    with pytest.raises(EvaluationCancelled) as caught:
        await KnowledgeEvaluator(
            EvaluationSuite(metrics=metrics, thresholds=(Threshold(metric_id="ok", minimum=0.5),))
        ).aevaluate([fixture_case()])
    assert caught.value.report.passed is False


def test_observed_judge_model_changes_make_baselines_incomparable():
    from knowledge_eval.judges import JudgeResponse, source_support

    class Judge:
        identity = {"provider": "fixture", "model": "alias", "remote": False}

        def __init__(self, observed):
            self.observed = observed

        async def judge(self, request, *, context):
            return JudgeResponse(content={"verdict": "supported"}, model=self.observed)

    def evaluate(model):
        return KnowledgeEvaluator(
            EvaluationSuite(metrics=(source_support(Judge(model)),))
        ).evaluate([fixture_case()])

    assert not compare(evaluate("actual-a"), evaluate("actual-b")).comparable


def test_complete_provenance_cannot_hide_unknown_declared_manifest():
    data = fixture_case().model_dump()
    data["snapshot"]["upstream_completeness"] = "complete"
    data["snapshot"]["upstream_manifest_refs"] = ["declared-but-unresolved"]
    report = KnowledgeEvaluator(EvaluationSuite(metrics=())).evaluate(
        [type(fixture_case()).model_validate(data)]
    )
    assert report.provenance.completeness == "unknown"
