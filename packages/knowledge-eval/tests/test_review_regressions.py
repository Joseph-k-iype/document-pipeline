import pytest
from knowledge_eval import (
    EvaluationContext,
    EvaluationSuite,
    FunctionMetric,
    KnowledgeEvaluator,
    MetricDefinition,
    Threshold,
    compare,
)
from knowledge_eval_test_support import fixture_case


def evaluator(fn=lambda c, x: {"value": 1}):
    return KnowledgeEvaluator(
        EvaluationSuite(
            metrics=(FunctionMetric(MetricDefinition(id="m", revision="1", meaning="m"), fn),),
            thresholds=(Threshold(metric_id="m", minimum=0.99),),
        )
    )


@pytest.mark.parametrize("missing", [{"value": None}, {"value": 1, "denominator": 0}])
def test_missing_or_zero_denominator_findings_do_not_disappear_from_gates(missing):
    report = evaluator(lambda c, x: [{"value": 1}, missing]).evaluate([fixture_case()])
    assert not report.passed
    assert report.aggregates[0].unassessed == 1
    assert report.status == "partial"


def test_producer_lineage_changes_do_not_change_source_comparison_identity():
    first = fixture_case().model_dump()
    second = fixture_case().model_dump()
    first["snapshot"]["sources"][0]["producer_refs"] = ("producer-a",)
    second["snapshot"]["sources"][0]["producer_refs"] = ("producer-b",)
    result = compare(
        evaluator().evaluate([type(fixture_case()).model_validate(first)]),
        evaluator().evaluate([type(fixture_case()).model_validate(second)]),
    )
    assert result.comparable


@pytest.mark.parametrize("field", ["workspace_id", "corpus_id"])
def test_comparison_checks_all_declared_scope_dimensions(field):
    first = evaluator().evaluate([fixture_case()], context=EvaluationContext(**{field: "a"}))
    second = evaluator().evaluate([fixture_case()], context=EvaluationContext(**{field: "b"}))
    with pytest.raises(PermissionError):
        compare(first, second)


def test_reserved_http_settings_cannot_override_authorized_model():
    from knowledge_eval.judges import HTTPJudgeProvider, JudgePolicy

    with pytest.raises(ValueError, match="reserved"):
        JudgePolicy(generation_settings={"model": "unauthorized-model"})
    provider = HTTPJudgeProvider(model="allowed", base_url="http://127.0.0.1:1")
    with pytest.raises(ValueError, match="reserved"):
        provider.render_request(
            {"generation_settings": {"model": "unauthorized-model"}, "metric": "source_support"}
        )


def test_model_alias_response_does_not_inherit_another_models_revision():
    from knowledge_eval.judges import JudgeResponse, source_support

    class Provider:
        identity = {
            "provider": "fixture",
            "model": "configured",
            "model_revision": "configured-revision",
            "revision_status": "pinned",
            "remote": False,
        }

        async def judge(self, request, *, context):
            return JudgeResponse(content={"verdict": "supported"}, model="different-model")

    report = KnowledgeEvaluator(EvaluationSuite(metrics=(source_support(Provider()),))).evaluate(
        [fixture_case()]
    )
    call = next(r for r in report.provenance.records if r.record_type == "judge_call")
    assert call.model == "different-model"
    assert call.model_revision is None and call.revision_status == "unavailable"


def test_conflicting_upstream_original_identities_are_rejected_before_scoring():
    first = fixture_case().model_dump()
    second = fixture_case().model_dump()
    second["id"] = "second"
    for data, checksum in ((first, "a" * 64), (second, "b" * 64)):
        data["snapshot"]["upstream_records"] = (
            {
                "id": "p",
                "original_id": "original",
                "record_type": "manifest",
                "content_digest": checksum,
                "origin": "imported",
            },
        )
    with pytest.raises(ValueError, match="Conflicting immutable producer"):
        evaluator().evaluate(
            [
                type(fixture_case()).model_validate(first),
                type(fixture_case()).model_validate(second),
            ]
        )


@pytest.mark.asyncio
async def test_custom_async_reducer_is_awaited():
    async def reduce(observations):
        return max(o.value for o in observations)

    metric = FunctionMetric(
        MetricDefinition(
            id="custom",
            revision="1",
            meaning="m",
            aggregation="custom",
            reducer_revision="async-max-1",
        ),
        lambda c, x: [{"value": 0.2}, {"value": 0.8}],
        reducer=reduce,
    )
    report = await KnowledgeEvaluator(EvaluationSuite(metrics=(metric,))).aevaluate(
        [fixture_case()]
    )
    assert report.aggregates[0].value == 0.8


@pytest.mark.asyncio
async def test_cancelled_async_reducer_retains_metric_findings():
    import asyncio

    from knowledge_eval import EvaluationCancelled

    async def reduce(observations):
        raise asyncio.CancelledError()

    metric = FunctionMetric(
        MetricDefinition(
            id="custom",
            revision="1",
            meaning="m",
            aggregation="custom",
            reducer_revision="cancel-1",
        ),
        lambda c, x: {"value": 1},
        reducer=reduce,
    )
    with pytest.raises(EvaluationCancelled) as caught:
        await KnowledgeEvaluator(EvaluationSuite(metrics=(metric,))).aevaluate([fixture_case()])
    assert caught.value.report.observations[0].observation.value == 1
    assert caught.value.report.status == "cancelled"
