import json

import pytest
from knowledge_eval import (
    EvaluationContext,
    EvaluationSuite,
    FunctionMetric,
    KnowledgeEvaluator,
    MetricDefinition,
)
from knowledge_eval_test_support import fixture_case


def test_custom_reducer_runs_and_its_revision_is_part_of_comparability():
    from knowledge_eval import compare

    def run(revision):
        metric = FunctionMetric(
            MetricDefinition(
                id="custom",
                revision="1",
                meaning="custom",
                aggregation="custom",
                reducer_revision=revision,
                config={"weights": [1, 2]},
            ),
            lambda c, x: [{"value": 0.2}, {"value": 0.8}],
            reducer=lambda observations: max(o.value for o in observations),
        )
        return KnowledgeEvaluator(EvaluationSuite(metrics=(metric,))).evaluate([fixture_case()])

    assert run("1").aggregates[0].value == 0.8
    assert not compare(run("1"), run("2")).comparable


def test_partial_metric_findings_survive_a_later_judge_failure():
    from knowledge_eval.judges import JudgeResponse, source_support

    class Judge:
        identity = {"provider": "fixture", "model": "m", "remote": False}

        async def judge(self, request, *, context):
            if request["claim"]["id"] == "second":
                raise ValueError("private error body")
            return JudgeResponse(content={"verdict": "supported"})

    data = fixture_case().model_dump(mode="json")
    data["snapshot"]["claims"].append({**data["snapshot"]["claims"][0], "id": "second"})
    report = KnowledgeEvaluator(EvaluationSuite(metrics=(source_support(Judge()),))).evaluate(
        [type(fixture_case()).model_validate(data)]
    )
    assert [o.observation.status for o in report.observations] == ["assessed", "failed"]
    assert report.observations[0].observation.subject_refs == ("c",)
    assert report.aggregates[0].failed == 1


def test_labels_and_alignment_have_navigable_provenance_nodes():
    from knowledge_eval import ReferenceKnowledge
    from knowledge_eval.builtin import label_score

    case = fixture_case(
        reference=ReferenceKnowledge(
            id="r", revision="1", exhaustive=True, entities=({"id": "zoe", "label": "Zoë"},)
        )
    )
    report = KnowledgeEvaluator(EvaluationSuite(metrics=(label_score(kind="entity"),))).evaluate(
        [case]
    )
    lineage = report.provenance.lineage(report.aggregates[0].id, max_depth=15)
    assert any(
        r.record_type == "reference_entity" and r.original_id == "zoe" for r in lineage.records
    )


def test_monitoring_and_audit_receive_only_content_free_execution_facts():
    from monitoring_audit import AuditClient, MemoryAuditSink, Monitor

    events = []
    sink = MemoryAuditSink()
    metric = FunctionMetric(
        MetricDefinition(id="custom", revision="1", meaning="m"),
        lambda c, x: {"value": 1, "explanation": "PROTECTED_REASON"},
    )
    evaluator = KnowledgeEvaluator(
        EvaluationSuite(metrics=(metric,)),
        monitor=Monitor({"logs": True}, event_handler=events.append),
        audit=AuditClient(sink),
    )
    report = evaluator.evaluate([fixture_case()], context=EvaluationContext(tenant_id="tenant"))
    assert report.aggregates[0].value == 1
    assert sink.records and events
    emitted = json.dumps(events) + json.dumps([r.model_dump(mode="json") for r in sink.records])
    assert "PROTECTED_REASON" not in emitted and "Zoë" not in emitted
    assert sink.records[-1].context.run_id == report.run_id


@pytest.mark.asyncio
async def test_call_budget_preserves_prior_findings_and_records_no_unmade_call():
    from knowledge_eval.judges import JudgeResponse, source_support

    class Judge:
        identity = {"provider": "fixture", "model": "m", "remote": False}

        async def judge(self, request, *, context):
            return JudgeResponse(content={"verdict": "supported"})

    data = fixture_case().model_dump(mode="json")
    data["snapshot"]["claims"].append({**data["snapshot"]["claims"][0], "id": "second"})
    report = await KnowledgeEvaluator(
        EvaluationSuite(metrics=(source_support(Judge()),), max_judge_calls=1)
    ).aevaluate([type(fixture_case()).model_validate(data)])
    assert len([r for r in report.provenance.records if r.record_type == "judge_call"]) == 1
    assert report.aggregates[0].assessed == 1 and report.aggregates[0].failed == 1
