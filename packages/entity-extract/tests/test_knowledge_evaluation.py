import pytest

pytest.importorskip("knowledge_eval")


def fixture_case():
    from knowledge_eval import EvaluationCase, KnowledgeSnapshot

    return EvaluationCase(id="external", snapshot=KnowledgeSnapshot(id="s", revision="1"))


def evaluate():
    from knowledge_eval import EvaluationSuite, FunctionMetric, KnowledgeEvaluator, MetricDefinition

    metric = FunctionMetric(
        MetricDefinition(id="m", revision="1", meaning="m"), lambda c, x: {"value": 1}
    )
    return KnowledgeEvaluator(EvaluationSuite(metrics=(metric,))).evaluate([fixture_case()])


def extracted():
    from entity_extract import ExtractionClient
    from test_client import Provider

    return ExtractionClient({"strategy": "llm_joint"}, provider=Provider()).extract(
        "Alice works at Acme."
    )


def test_sdk_adapter_preserves_original_evidence_metadata_and_provenance():
    from entity_extract.knowledge_evaluation import from_extraction
    from knowledge_eval import (
        EvaluationCase,
        EvaluationContext,
        EvaluationSuite,
        KnowledgeEvaluator,
    )
    from knowledge_eval.builtin import reference_integrity, source_span_fidelity

    result = extracted()
    before = result.model_dump_json()
    snapshot = from_extraction(result)
    assert snapshot.id == result.id
    assert snapshot.claims[0].id == result.assertions[0].id
    assert snapshot.evidence[0].start == result.evidence[0].spans[0].start
    assert snapshot.producer_artifacts["provenance"] == result.provenance.model_dump(mode="json")
    scope = result.provenance.context
    report = KnowledgeEvaluator(
        EvaluationSuite(metrics=(reference_integrity(), source_span_fidelity()))
    ).evaluate(
        [EvaluationCase(id="sdk", snapshot=snapshot)],
        context=EvaluationContext(
            tenant_id=scope.tenant_id, workspace_id=scope.workspace_id, corpus_id=scope.corpus_id
        ),
    )
    assert all(a.value == 1 for a in report.aggregates)
    lineage = report.provenance.lineage(report.aggregates[0].id, max_depth=20)
    originals = {r.original_id for r in lineage.records if r.record_type == "upstream"}
    assert result.provenance.manifest_id in originals
    assert result.model_dump_json() == before


def test_legacy_projection_requires_report_artifact_and_explicit_current_authority():
    from entity_extract.knowledge_evaluation import project_legacy

    report = evaluate()
    with pytest.raises(PermissionError):
        project_legacy(report, artifact_ref="report-1", authorize=None)
    projected = project_legacy(report, artifact_ref="report-1", authorize=lambda *a: True)
    assert projected.losses
    assert projected.metadata.records[-1].record_type == "eval_run"
    assert projected.metadata.records[-1].results[0].value == 1
    assert projected.report_ref == "report-1"


def test_legacy_function_adapter_preserves_numeric_tuple_and_refuses_missing_gold():
    from entity_extract.knowledge_evaluation import adapt_legacy_metric
    from entity_extract.metadata import MetricDefinition
    from knowledge_eval import EvaluationSuite, KnowledgeEvaluator

    metric = adapt_legacy_metric(
        MetricDefinition(id="old", name="old", meaning="legacy", scorer_revision="v1"),
        lambda predicted, labeled: (0.5, 2, 0),
    )
    report = KnowledgeEvaluator(EvaluationSuite(metrics=(metric,))).evaluate([fixture_case()])
    assert report.aggregates[0].value is None
    assert report.observations[0].observation.reason_code == "missing_labels"


@pytest.mark.parametrize("field", ["tenant_id", "workspace_id", "corpus_id"])
def test_legacy_import_checks_empty_bundle_context_and_all_scopes(field):
    from chunk_embed.provenance import ExecutionContext, ProvenanceBundle
    from entity_extract.evaluation import ScoredObservation
    from entity_extract.knowledge_evaluation import adapt_legacy_metric
    from entity_extract.metadata import MetricDefinition
    from knowledge_eval import (
        EvaluationContext,
        EvaluationDenied,
        EvaluationSuite,
        KnowledgeEvaluator,
        ReferenceKnowledge,
    )

    foreign = ProvenanceBundle(context=ExecutionContext(**{field: "foreign"}))
    metric = adapt_legacy_metric(
        MetricDefinition(id="legacy", name="legacy", meaning="m", scorer_revision="1"),
        lambda p, g: ScoredObservation(value=1, denominator=1, provenance=foreign),
    )
    case = fixture_case().model_copy(update={"reference": ReferenceKnowledge(id="r", revision="1")})
    with pytest.raises(EvaluationDenied) as caught:
        KnowledgeEvaluator(EvaluationSuite(metrics=(metric,)), authorize=lambda *a: True).evaluate(
            [case], context=EvaluationContext(**{field: "current"})
        )
    assert not any(r.record_type == "artifact" for r in caught.value.report.provenance.records)
