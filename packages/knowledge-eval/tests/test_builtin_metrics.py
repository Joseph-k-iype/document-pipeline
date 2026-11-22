import pytest
from knowledge_eval import (
    EvaluationSuite,
    KnowledgeEvaluator,
    ReferenceKnowledge,
)
from knowledge_eval_test_support import fixture_case


def measured(metric, case):
    return KnowledgeEvaluator(EvaluationSuite(metrics=(metric,))).evaluate([case])


def test_span_fidelity_uses_unicode_offsets_and_reports_mismatches():
    from knowledge_eval.builtin import source_span_fidelity

    good = fixture_case()
    assert measured(source_span_fidelity(), good).aggregates[0].value == 1
    bad = good.model_dump()
    bad["snapshot"]["evidence"][0]["quote"] = "Zoe paid €5."
    report = measured(source_span_fidelity(), type(good).model_validate(bad))
    assert report.aggregates[0].value == 0
    assert report.observations[0].observation.reason_code == "quote_mismatch"


def test_integrity_scores_dangling_endpoint_and_evidence_as_defects():
    from knowledge_eval.builtin import reference_integrity

    good = fixture_case()
    bad = good.model_dump()
    bad["snapshot"]["claims"][0]["subject_id"] = "not-there"
    bad["snapshot"]["evidence"][0]["end"] = 100
    report = measured(reference_integrity(), type(good).model_validate(bad))
    assert report.aggregates[0].value < 1
    assert {o.observation.reason_code for o in report.observations} >= {
        "dangling_endpoint",
        "invalid_span",
    }
    assert report.provenance.completeness == "partial"


@pytest.mark.parametrize("score,want", [("precision", 0.5), ("recall", 1), ("f1", 2 / 3)])
def test_label_metrics_align_ids_preserve_qualifiers_and_aggregate_counts(score, want):
    from knowledge_eval import Claim
    from knowledge_eval.builtin import label_score

    base = fixture_case()
    data = base.model_dump(mode="json")
    data["snapshot"]["claims"].append(
        {
            "id": "extra",
            "subject_id": "zoe",
            "predicate": "paid",
            "literal": "€5",
            "qualifiers": {"polarity": "negative"},
        }
    )
    data["reference"] = ReferenceKnowledge(
        id="gold",
        revision="1",
        exhaustive=True,
        entity_alignment={"zoe": "Z"},
        claims=(Claim(id="g", subject_id="Z", predicate="paid", literal="€5"),),
    ).model_dump()
    report = measured(label_score(kind="claim", score=score), type(base).model_validate(data))
    assert report.aggregates[0].value == pytest.approx(want)
    assert report.aggregates[0].counts == {"tp": 1, "fp": 1, "fn": 0}
    assert report.observations[0].observation.matched_label_refs == ("g",)


def test_positive_only_labels_cannot_produce_precision_or_f1():
    from knowledge_eval.builtin import label_score

    reference = ReferenceKnowledge(
        id="r",
        revision="1",
        exhaustive=False,
        entity_alignment={"zoe": "Z"},
        entities=({"id": "Z", "label": "Zoë"},),
    )
    case = fixture_case(reference=reference)
    for score in ("precision", "f1"):
        report = measured(label_score(kind="entity", score=score), case)
        assert report.aggregates[0].value is None
        assert report.observations[0].observation.reason_code == "nonexhaustive_labels"
    assert measured(label_score(kind="entity", score="recall"), case).aggregates[0].value == 1


def test_micro_f1_uses_counts_instead_of_averaging_case_f1():
    from knowledge_eval.builtin import label_score

    a = fixture_case(
        reference=ReferenceKnowledge(
            id="a", revision="1", exhaustive=True, entities=({"id": "zoe", "label": "Zoë"},)
        )
    )
    b = a.model_dump()
    b["id"] = "case-2"
    b["snapshot"]["entities"] = []
    b["reference"]["entities"] = [{"id": str(i), "label": str(i)} for i in range(9)]
    report = KnowledgeEvaluator(EvaluationSuite(metrics=(label_score(kind="entity", score="f1"),)))
    result = report.evaluate([a, type(a).model_validate(b)])
    assert result.aggregates[0].value == pytest.approx(2 / 11)


def test_coverage_requires_manifest_and_duplicate_names_do_not_merge_entities():
    from knowledge_eval.builtin import duplicate_rate, processing_coverage

    assert measured(processing_coverage(), fixture_case()).aggregates[0].value is None
    data = fixture_case().model_dump(mode="json")
    data["snapshot"]["entities"].append({"id": "other", "label": "Zoë"})
    data["snapshot"]["coverage"] = {"expected": 4, "accepted": 2, "failed": 1, "pending": 1}
    case = type(fixture_case()).model_validate(data)
    assert measured(duplicate_rate(kind="entity"), case).aggregates[0].value == 0
    assert measured(processing_coverage(), case).aggregates[0].value == 0.5


def test_ontology_constraints_check_predicate_domains_without_a_reasoner():
    from knowledge_eval.builtin import ontology_conformance

    data = fixture_case().model_dump(mode="json")
    data["snapshot"]["ontology"] = {
        "id": "o",
        "revision": "1",
        "predicates": ["paid"],
        "domains": {"paid": ["Person"]},
    }
    report = measured(ontology_conformance(), type(fixture_case()).model_validate(data))
    assert report.aggregates[0].value == 0
