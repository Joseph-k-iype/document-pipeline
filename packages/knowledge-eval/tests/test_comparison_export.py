import hashlib
import json

from knowledge_eval import (
    EvaluationSuite,
    FunctionMetric,
    KnowledgeEvaluator,
    MetricDefinition,
    Threshold,
)
from knowledge_eval_test_support import fixture_case


def evaluate(value=1, case=None, revision="1", direction="higher"):
    metric = FunctionMetric(
        MetricDefinition(id="score", revision=revision, meaning="score", direction=direction),
        lambda c, x: {"value": value, "denominator": 1},
    )
    return KnowledgeEvaluator(EvaluationSuite(metrics=(metric,))).evaluate([case or fixture_case()])


def test_comparison_accepts_changed_producer_but_rejects_changed_labels_or_metric():
    from knowledge_eval import compare

    base = evaluate(0.8)
    data = fixture_case().model_dump()
    data["snapshot"]["producer"] = {"name": "different-extractor"}
    candidate = evaluate(0.9, type(fixture_case()).model_validate(data))
    result = compare(
        candidate, base, thresholds=(Threshold(metric_id="score", maximum_regression=0.01),)
    )
    assert result.comparable and result.passed
    assert result.deltas[0].delta > 0
    assert result.provenance.record_type == "comparison"
    mismatch = compare(evaluate(revision="2"), base)
    assert not mismatch.comparable and not mismatch.passed


def test_changed_source_versions_are_incomparable_even_if_text_matches():
    from knowledge_eval import compare

    data = fixture_case().model_dump()
    data["snapshot"]["sources"][0]["version"] = "2"
    result = compare(evaluate(case=type(fixture_case()).model_validate(data)), evaluate())
    assert not result.comparable


def test_regression_direction_and_incomplete_candidate_do_not_pass():
    from knowledge_eval import compare

    result = compare(
        evaluate(0.4, direction="lower"),
        evaluate(0.2, direction="lower"),
        thresholds=(Threshold(metric_id="score", maximum_regression=0.1),),
    )
    assert not result.passed
    result = compare(
        evaluate(None), evaluate(), thresholds=(Threshold(metric_id="score", minimum=0),)
    )
    assert not result.passed


def test_export_receipt_hashes_final_bytes_outside_report(tmp_path):
    from knowledge_eval import export_report, load_report

    report = evaluate()
    path = tmp_path / "report.json"
    receipt = export_report(report, path)
    assert receipt.content_sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    assert receipt.size_bytes == len(path.read_bytes())
    assert receipt.outcome == "persisted" and receipt.receipt_ref
    assert receipt.id not in path.read_text()
    assert load_report(path) == report
    assert report.provenance.durability == "returned_only"
    line_path = tmp_path / "report.jsonl"
    export_report(report, line_path, format="jsonl")
    assert load_report(line_path) == report
    assert json.loads(line_path.read_text().splitlines()[0])["type"] == "report"


def test_comparison_is_independent_of_case_input_order():
    from knowledge_eval import compare

    a = fixture_case()
    data = a.model_dump()
    data["id"] = "second"
    b = type(a).model_validate(data)
    metric = FunctionMetric(
        MetricDefinition(id="m", revision="1", meaning="m"), lambda c, x: {"value": 1}
    )
    evaluator = KnowledgeEvaluator(EvaluationSuite(metrics=(metric,)))
    assert compare(evaluator.evaluate([a, b]), evaluator.evaluate([b, a])).comparable
