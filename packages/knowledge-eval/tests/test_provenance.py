import asyncio

import pytest
from knowledge_eval import (
    EvaluationCancelled,
    EvaluationContext,
    EvaluationDenied,
    EvaluationSuite,
    FunctionMetric,
    KnowledgeEvaluator,
    MetricDefinition,
)
from knowledge_eval_test_support import fixture_case


def suite(fn=lambda c, x: {"value": 1}):
    return EvaluationSuite(
        metrics=(FunctionMetric(MetricDefinition(id="m", revision="1", meaning="m"), fn),)
    )


def test_records_and_nested_configuration_are_immutable():
    metric = MetricDefinition(id="m", revision="1", meaning="m", config={"nested": {"values": [1]}})
    with pytest.raises(TypeError):
        metric.config["nested"]["values"].append(2)


def test_declared_execution_code_revision_is_retained():
    report = KnowledgeEvaluator(suite(), code_revision="host-release-17").evaluate([fixture_case()])
    assert report.provenance.execution.code_revision == "host-release-17"


def test_lineage_is_bounded_and_detects_missing_references():
    report = KnowledgeEvaluator(suite()).evaluate([fixture_case()])
    result = report.provenance.lineage(report.aggregates[0].id, max_depth=0)
    assert len(result.records) == 1 and result.truncated
    result = report.provenance.lineage("unavailable")
    assert result.missing_refs == ("unavailable",)
    assert report.provenance.lineage(report.aggregates[0].id, max_nodes=2).truncated


def test_composition_rejects_scope_and_identity_conflicts_atomically():
    evaluator = KnowledgeEvaluator(suite())
    a = evaluator.evaluate([fixture_case()], context=EvaluationContext(tenant_id="a"))
    b = evaluator.evaluate([fixture_case()], context=EvaluationContext(tenant_id="b"))
    original = a.provenance.model_dump_json()
    with pytest.raises(PermissionError):
        a.provenance.compose(b.provenance)
    assert a.provenance.model_dump_json() == original
    conflict = a.provenance.model_dump()
    conflict["records"][0]["config_digest"] = "conflict"
    with pytest.raises(ValueError, match="Conflicting"):
        a.provenance.compose(type(a.provenance).model_validate(conflict))


def test_authorization_denial_aborts_with_failed_run_provenance():
    with pytest.raises(EvaluationDenied) as caught:
        KnowledgeEvaluator(suite(), authorize=lambda *args: False).evaluate([fixture_case()])
    assert caught.value.report.status == "failed"
    assert caught.value.report.provenance.execution.stopping_reason == "authorization_denied"


@pytest.mark.asyncio
async def test_cancellation_retains_completed_findings_and_current_attempt():
    async def cancel(case, context):
        raise asyncio.CancelledError()

    metrics = (
        *suite().metrics,
        FunctionMetric(MetricDefinition(id="cancel", revision="1", meaning="cancel"), cancel),
    )
    with pytest.raises(EvaluationCancelled) as caught:
        await KnowledgeEvaluator(EvaluationSuite(metrics=metrics)).aevaluate([fixture_case()])
    report = caught.value.report
    assert report.status == "cancelled"
    assert report.observations[0].observation.value == 1
    assert report.provenance.execution.status == "cancelled"


@pytest.mark.asyncio
async def test_metric_deadline_records_failure_without_raw_exception_text():
    async def slow(case, context):
        await asyncio.sleep(2)

    metric = FunctionMetric(MetricDefinition(id="slow", revision="1", meaning="slow"), slow)
    report = await KnowledgeEvaluator(
        EvaluationSuite(metrics=(metric,), metric_timeout_seconds=0.01)
    ).aevaluate([fixture_case()])
    assert report.observations[0].observation.reason_code == "metric_timeout"
