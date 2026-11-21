"""Semantic receipts measure errors without promoting synthetic or oracle evidence."""

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def module():
    spec = importlib.util.spec_from_file_location(
        "semantic_benchmark", ROOT / "benchmarks/semantic.py"
    )
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


def fixture():
    assertion = dict(
        id="a",
        subject_id="s",
        predicate_uri="urn:owns",
        object_id="o",
        document_ids=["d"],
        evidence_refs=["e"],
        schema_version=2,
        qualifiers={"polarity": "negative", "modality": "asserted"},
    )
    span = dict(
        assertion_id="a",
        document_id="d",
        generation_id="g",
        block_id="b",
        start=0,
        end=23,
        quote="Acme does not own Beta.",
        evidence_refs=["e"],
    )
    span["end"] = len(span["quote"])
    gold = dict(
        entities=[{"id": "s", "label": "Acme"}, {"id": "o", "label": "Beta"}],
        assertions=[assertion],
        grounding=[span],
        same_entity_pairs=[],
        abstain=False,
    )
    case = dict(
        id="case",
        family="negation",
        split="test",
        document_id="d",
        generation_id="g",
        blocks=[{"block_id": "b", "text": span["quote"], "evidence_refs": ["e"]}],
        gold=gold,
    )
    manifest = dict(
        schema_version="semantic-manifest-v1",
        corpus_id="smoke",
        origin="synthetic",
        label_status="proposed",
        cases=[case],
        acceptance_targets={},
    )
    predictions = json.loads(
        json.dumps(
            dict(
                run={"mode": "oracle_selftest", "model": "gold-copy"},
                cases=[{"id": "case", "outcome": "complete", **gold, "merges": []}],
            )
        )
    )
    predictions["cases"][0].pop("same_entity_pairs")
    return manifest, predictions


def test_correct_oracle_smoke_measures_exactness_but_cannot_qualify():
    manifest, predictions = fixture()
    receipt = module().score_manifest(manifest, predictions)
    assert receipt["outcome"] == "complete"
    assert receipt["metrics"]["relation_precision"] == 1
    assert receipt["metrics"]["exact_evidence_recall"] == 1
    assert receipt["semantic_qualified"] is False
    assert receipt["case_count"] == 1 and receipt["origin"] == "synthetic"
    assert "oracle" in " ".join(receipt["qualification_reasons"]).lower()


def test_wrong_direction_polarity_evidence_and_false_merge_are_measured():
    manifest, predictions = fixture()
    claim = predictions["cases"][0]["assertions"][0]
    claim["subject_id"], claim["object_id"] = "o", "s"
    claim["qualifiers"]["polarity"] = "positive"
    predictions["cases"][0]["grounding"][0]["quote"] = "x" * 22
    predictions["cases"][0]["merges"] = [["s", "o"]]
    receipt = module().score_manifest(manifest, predictions)
    assert receipt["metrics"]["relation_precision"] == 0
    assert receipt["metrics"]["direction_accuracy"] == 0
    assert receipt["metrics"]["polarity_accuracy"] == 0
    assert receipt["metrics"]["exact_evidence_precision"] == 0
    assert receipt["metrics"]["false_merge_count"] == 1


@pytest.mark.parametrize(
    "corruption", ["empty", "missing_gold", "missing_prediction", "leakage", "duplicate"]
)
def test_empty_incomplete_or_leaked_corpus_never_passes(corruption):
    manifest, predictions = fixture()
    if corruption == "empty":
        manifest["cases"] = []
    elif corruption == "missing_gold":
        manifest["cases"][0].pop("gold")
    elif corruption == "missing_prediction":
        predictions["cases"] = []
    elif corruption == "leakage":
        other = json.loads(json.dumps(manifest["cases"][0]))
        other.update(id="other", split="train")
        manifest["cases"].append(other)
    else:
        predictions["cases"] *= 2
    receipt = module().score_manifest(manifest, predictions)
    assert receipt["outcome"] in {"error", "review"}
    assert receipt["semantic_qualified"] is False


def test_partial_model_failure_is_not_an_abstention_or_a_complete_run():
    manifest, predictions = fixture()
    predictions["cases"][0]["outcome"] = "error"
    receipt = module().score_manifest(manifest, predictions)
    assert receipt["outcome"] == "error" and not receipt["semantic_qualified"]


def test_synthetic_corpus_cannot_be_relabelled_by_count_or_thresholds():
    manifest, predictions = fixture()
    manifest["cases"] = [
        {
            **json.loads(json.dumps(manifest["cases"][0])),
            "id": str(i),
            "family": str(i),
            "document_id": "d" + str(i),
        }
        for i in range(150)
    ]
    predictions["cases"] = [
        {**json.loads(json.dumps(predictions["cases"][0])), "id": str(i)} for i in range(150)
    ]
    receipt = module().score_manifest(manifest, predictions)
    assert receipt["semantic_qualified"] is False


def test_false_merge_rate_has_observed_negative_pair_denominator_even_if_model_abstains_from_merging():
    manifest, predictions = fixture()
    receipt = module().score_manifest(manifest, predictions)
    assert receipt["metrics"]["false_merge_rate"] == 0
    assert receipt["counts"]["negative_resolution_pairs"] == 1


def test_duplicate_text_cannot_leak_under_renamed_families_or_inflate_source_count():
    manifest, predictions = fixture()
    other = json.loads(json.dumps(manifest["cases"][0]))
    other.update(id="other", family="other-family", document_id="other-document", split="train")
    manifest["cases"].append(other)
    receipt = module().score_manifest(manifest, predictions)
    assert receipt["outcome"] == "error" and not receipt["semantic_qualified"]
    assert "leakage" in " ".join(receipt["qualification_reasons"])


def test_real_model_with_representative_adjudicated_test_sources_and_declared_thresholds_can_qualify():
    manifest, predictions = fixture()
    original = manifest["cases"][0]
    original_prediction = predictions["cases"][0]
    manifest.update(origin="representative", label_status="curator_adjudicated", cases=[])
    predictions["run"] = {"mode": "model", "model": "declared-test-model"}
    predictions["cases"] = []
    for i in range(150):
        case = json.loads(json.dumps(original))
        pred = json.loads(json.dumps(original_prediction))
        case.update(id=str(i), family=str(i), document_id="d" + str(i))
        text = "Acme does not own Beta. " + str(i)
        case["blocks"][0]["text"] = text
        for claim in (case["gold"]["assertions"][0], pred["assertions"][0]):
            claim["document_ids"] = [case["document_id"]]
        for span in (case["gold"]["grounding"][0], pred["grounding"][0]):
            span["document_id"] = case["document_id"]
        if i == 149:
            for side in (case["gold"], pred):
                side.update(assertions=[], grounding=[], abstain=True)
        pred["id"] = case["id"]
        manifest["cases"].append(case)
        predictions["cases"].append(pred)
    manifest["acceptance_targets"] = {
        name: {"max": 0} if name == "false_merge_rate" else {"min": 1}
        for name in module().REQUIRED_METRICS
    }
    receipt = module().score_manifest(manifest, predictions)
    assert receipt["outcome"] == "complete"
    assert receipt["semantic_qualified"] is True
    assert receipt["qualification_reasons"] == []


def test_qualifier_error_is_reported_when_relation_endpoints_match():
    manifest, predictions = fixture()
    predictions["cases"][0]["assertions"][0]["qualifiers"]["polarity"] = "positive"
    receipt = module().score_manifest(manifest, predictions)
    assert receipt["metrics"]["direction_accuracy"] == 1
    assert receipt["metrics"]["polarity_accuracy"] == 0
    assert receipt["metrics"]["qualifier_accuracy"] == 0


def test_duplicate_triples_with_conflicting_qualifiers_are_scored_without_order_dependence():
    manifest, predictions = fixture()
    second = json.loads(json.dumps(manifest["cases"][0]["gold"]["assertions"][0]))
    second.update(id="b", qualifiers={"polarity": "positive", "modality": "asserted"})
    manifest["cases"][0]["gold"]["assertions"].append(second)
    span = {**manifest["cases"][0]["gold"]["grounding"][0], "assertion_id": "b"}
    manifest["cases"][0]["gold"]["grounding"].append(span)
    predictions["cases"][0]["assertions"] = [
        json.loads(json.dumps(second)),
        predictions["cases"][0]["assertions"][0],
    ]
    predictions["cases"][0]["grounding"].append(json.loads(json.dumps(span)))
    receipt = module().score_manifest(manifest, predictions)
    assert receipt["metrics"]["polarity_accuracy"] == 1
    assert receipt["metrics"]["qualifier_accuracy"] == 1


def test_known_synthetic_provenance_cannot_be_overridden_by_top_level_declarations():
    manifest, predictions = fixture()
    manifest.update(
        origin="representative",
        label_status="curator_adjudicated",
        provenance={"representative": False},
    )
    receipt = module().score_manifest(manifest, predictions)
    assert not receipt["semantic_qualified"]
    assert any("provenance" in reason.lower() for reason in receipt["qualification_reasons"])


def test_cli_writes_bound_oracle_receipt(tmp_path):
    import os
    import subprocess
    import sys

    manifest, predictions = fixture()
    manifest_path = tmp_path / "manifest.json"
    prediction_path = tmp_path / "predictions.json"
    output = tmp_path / "receipt.json"
    manifest_path.write_text(json.dumps(manifest))
    prediction_path.write_text(json.dumps(predictions))
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "benchmarks/semantic.py"),
            "--manifest",
            str(manifest_path),
            "--predictions",
            str(prediction_path),
            "--output",
            str(output),
        ],
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    receipt = json.loads(output.read_text())
    assert receipt["outcome"] == "complete" and not receipt["semantic_qualified"]
    assert len(receipt["manifest_sha256"]) == 64 and len(receipt["predictions_sha256"]) == 64


def test_abstention_precision_and_recall_need_actual_abstention_decisions():
    manifest, predictions = fixture()
    receipt = module().score_manifest(manifest, predictions)
    assert receipt["metrics"]["abstention_precision"] is None
    assert receipt["metrics"]["abstention_recall"] is None
    for side in (manifest["cases"][0]["gold"], predictions["cases"][0]):
        side.update(assertions=[], grounding=[], abstain=True)
    receipt = module().score_manifest(manifest, predictions)
    assert receipt["metrics"]["abstention_precision"] == 1
    assert receipt["metrics"]["abstention_recall"] == 1
