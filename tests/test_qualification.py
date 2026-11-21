"""Qualification mechanics use synthetic fixtures; these are never capacity evidence."""

import importlib.util
import json
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from knowledge_docs import DocumentClient
from knowledge_docs.identity import digest

spec = importlib.util.spec_from_file_location(
    "qualification_benchmark", Path(__file__).parents[1] / "benchmarks" / "qualification.py"
)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
QualificationManifest = module.QualificationManifest
load_manifest, manifest_identity, run_qualification = (
    module.load_manifest,
    module.manifest_identity,
    module.run_qualification,
)


def manifest(tmp_path, *, purpose="smoke"):
    source = tmp_path / "source.txt"
    source.write_text("Providers retain evidence for seven years, except during a legal hold.")
    capability = next(
        c for c in DocumentClient().inspect_capabilities() if c.engine_id == "native_text"
    )
    value = {
        "schema_version": "qualification-manifest-v1",
        "purpose": purpose,
        "corpus_id": "synthetic-test-only",
        "configuration_sha256": digest({"test": True}),
        "hardware": {
            "label": "synthetic-test",
            "os": "test",
            "architecture": "test",
            "logical_cpus": 1,
            "ram_bytes": 1024,
            "cpu_model": "test",
            "gpu_models": [],
        },
        "parsers": [
            {
                "profile_id": "native-test",
                "engine_id": "native_text",
                "version": capability.version,
                "deployment_id": capability.deployment_id,
                "model_revision": "not-applicable",
                "configuration_sha256": digest({"test": True}),
            }
        ],
        "provider": {
            "name": "openrouter",
            "model": "test-model",
            "model_revision": "unavailable",
            "embedding_model": "openai/text-embedding-3-small",
            "embedding_revision": "unavailable",
            "embedding_dimensions": 1536,
        },
        "ontology": {
            "version_id": "test-ontology",
            "source_sha256": "a" * 64,
            "shapes_sha256": "b" * 64,
            "class_uris": None,
            "scope_sha256": digest(
                {"ontology_version_id": "test-ontology", "scope": {"class_uris": None}}
            ),
        },
        "documents": [
            {
                "id": "test-source",
                "path": source.name,
                "sha256": digest(source.read_bytes()),
                "classes": ["native"],
                "expected_quotes": ["seven years"],
                "exact_cells": [],
                "exceptions": ["legal hold"],
                "expected_relations": [],
            }
        ],
        "receipts": [],
    }
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(value))
    return path, value


def test_strict_manifest_requires_pins_and_rejects_unknown_fields(tmp_path):
    _, value = manifest(tmp_path)
    value["unreviewed_shortcut"] = True
    with pytest.raises(ValidationError):
        QualificationManifest.model_validate(value)
    value.pop("unreviewed_shortcut")
    value["parsers"][0].pop("model_revision")
    with pytest.raises(ValidationError):
        QualificationManifest.model_validate(value)


def test_source_checksums_and_scope_are_checked_before_execution(tmp_path):
    path, value = manifest(tmp_path)
    Path(tmp_path / "source.txt").write_text("changed")
    with pytest.raises(ValueError, match="checksum"):
        load_manifest(path)
    value["ontology"]["scope_sha256"] = "c" * 64
    with pytest.raises(ValidationError, match="scope"):
        QualificationManifest.model_validate(value)


def test_synthetic_smoke_never_becomes_representative_or_relation_qualification(tmp_path):
    path, value = manifest(tmp_path)

    def runner(cases, output):
        return {
            "scope": "supplied manifest",
            "models_used": False,
            "measurements": [
                {
                    "variant": variant,
                    "document": "source.txt",
                    "source_character_coverage": 1,
                    "expected_quote_matches": 1,
                    "expected_quotes": 1,
                    "exact_cell_matches": 0,
                    "expected_cells": 0,
                    "parser": "native_text",
                    "parser_version": value["parsers"][0]["version"],
                    "quality": "complete",
                }
                for variant in ["pypdf_character_baseline", "adaptive_structure"]
            ],
        }

    report = run_qualification(
        path,
        benchmark_runner=runner,
        configuration={"test": True},
        observed_hardware={"os": "test", "architecture": "test", "logical_cpus": 1},
    )
    assert report["scope"] == "synthetic smoke only"
    assert report["qualified"] is False
    assert report["relation_metrics"] is None
    assert "grounded_relation_precision" in report["missing_metrics"]
    assert "representative_document_count_150_300" in report["unmet_gates"]
    assert report["goldens"][0]["runs"][0]["exception_text_matches"] == 1
    assert report["goldens"][0]["status"] == "executed"


def test_unconfigured_engine_is_not_probed_or_declared_ready(tmp_path):
    path, value = manifest(tmp_path)
    value["parsers"][0].update(
        engine_id="docling", deployment_id="not-installed", model_revision="pinned-model"
    )
    path.write_text(json.dumps(value))
    report = run_qualification(
        path,
        benchmark_runner=lambda cases, output: {"measurements": []},
        configuration={"test": True},
    )
    assert report["goldens"][0]["status"] == "unconfigured"
    assert report["goldens"][0]["runs"] == []
    assert not report["qualified"]


def test_external_receipt_wrong_manifest_identity_is_rejected(tmp_path):
    path, value = manifest(tmp_path)
    receipt = tmp_path / "load.json"
    receipt.write_text(
        json.dumps(
            {
                "schema_version": "qualification-receipt-v1",
                "kind": "load",
                "manifest_identity": "0" * 64,
                "passed": True,
                "measurements": {},
                "checks": [],
            }
        )
    )
    value["receipts"] = [
        {"kind": "load", "path": receipt.name, "sha256": digest(receipt.read_bytes())}
    ]
    path.write_text(json.dumps(value))
    with pytest.raises(ValueError, match="manifest identity"):
        run_qualification(
            path,
            benchmark_runner=lambda cases, output: {"measurements": []},
            configuration={"test": True},
        )


def test_receipt_hash_is_outside_manifest_identity_to_avoid_circular_hashes(tmp_path):
    _, value = manifest(tmp_path)
    first = manifest_identity(QualificationManifest.model_validate(value))
    value["receipts"] = [{"kind": "restore", "path": "restore.json", "sha256": "a" * 64}]
    assert manifest_identity(QualificationManifest.model_validate(value)) == first


def test_paired_prefix_duplicates_cannot_omit_another_document(tmp_path):
    path, value = manifest(tmp_path)
    other = tmp_path / "other.txt"
    other.write_text("A second independent document.")
    value["documents"].append(
        {
            **value["documents"][0],
            "id": "other",
            "path": other.name,
            "sha256": digest(other.read_bytes()),
            "expected_quotes": ["independent"],
            "exceptions": [],
        }
    )
    path.write_text(json.dumps(value))

    def incomplete(cases, output):
        return {
            "measurements": [
                {"document_id": "test-source", "variant": variant}
                for _ in range(2)
                for variant in ["pypdf_character_baseline", "adaptive_structure"]
            ]
        }

    report = run_qualification(path, benchmark_runner=incomplete, configuration={"test": True})
    assert "complete_paired_parser_chunk_measurements" in report["unmet_gates"]


def test_actual_native_smoke_runs_existing_paired_benchmark_without_model(tmp_path):
    path, _ = manifest(tmp_path)
    report = run_qualification(path, configuration={"test": True})
    assert report["scope"] == "synthetic smoke only" and not report["qualified"]
    assert len(report["paired"]["measurements"]) == 2
    assert {row["document_id"] for row in report["paired"]["measurements"]} == {"test-source"}
    assert report["paired"]["models_used"] is False


def test_python_sdk_corpus_is_reproducible_with_real_scan_rotation_and_tables(tmp_path):
    generator_spec = importlib.util.spec_from_file_location(
        "synthetic_corpus_generator",
        Path(__file__).parents[1] / "benchmarks" / "generate_corpus.py",
    )
    generator = importlib.util.module_from_spec(generator_spec)
    generator_spec.loader.exec_module(generator)
    first = generator.generate_corpus(tmp_path / "first", count=5, seed=1)
    second = generator.generate_corpus(tmp_path / "second", count=5, seed=1)
    a, b = load_manifest(first), load_manifest(second)
    assert [item.sha256 for item in a.documents] == [item.sha256 for item in b.documents]
    assert a.purpose == "smoke" and a.synthetic_provenance.representative is False
    assert {kind for case in a.documents for kind in case.classes} == module.REQUIRED_CLASSES
    from pypdf import PdfReader

    scan = next(case for case in a.documents if "scanned" in case.classes)
    scanned = PdfReader(first.parent / scan.path)
    assert not scanned.pages[0].extract_text()
    assert len(scanned.pages[0].images) == 1
    rotated = next(case for case in a.documents if "rotation" in case.classes)
    assert PdfReader(first.parent / rotated.path).pages[0].rotation == 90
    table = next(case for case in a.documents if "table" in case.classes)
    assert table.exact_cells and table.exceptions and table.expected_relations


def test_template_is_structurally_valid_and_has_no_bundled_source(tmp_path):
    path = Path(__file__).parents[1] / "benchmarks" / "representative-documents.example.json"
    template = QualificationManifest.model_validate_json(path.read_bytes())
    assert template.purpose == "template"
    with pytest.raises(FileNotFoundError):
        load_manifest(path)


def test_scanned_native_failure_is_explicit_without_aborting_other_pairs(tmp_path):
    generator_spec = importlib.util.spec_from_file_location(
        "corpus_for_partial_gate", Path(__file__).parents[1] / "benchmarks" / "generate_corpus.py"
    )
    generator = importlib.util.module_from_spec(generator_spec)
    generator_spec.loader.exec_module(generator)
    path = generator.generate_corpus(tmp_path / "corpus", count=5, seed=2)
    report = run_qualification(path)
    assert report["qualified"] is False
    assert len(report["paired"]["measurements"]) == 8
    assert len(report["paired"]["failures"]) == 1
    assert report["paired"]["failures"][0]["classes"] == "scanned"
    assert "complete_paired_parser_chunk_measurements" in report["unmet_gates"]
