from knowledge_docs import DocumentClient
from knowledge_docs.contracts import ParserCapabilities
from knowledge_docs.runtime.parsers import configured_registry


def test_every_declared_parser_has_resource_and_honest_readiness_manifest():
    caps = DocumentClient().inspect_capabilities()
    by_id = {c.engine_id: c.model_dump() for c in caps}
    for manifest in by_id.values():
        assert manifest["resource_class"] in {"native", "layout"}
        assert "supported_requirements" in manifest
        assert manifest["qualification"] == "pending"
    assert by_id["native_text"]["readiness"] == "ready"
    for engine in ["docling", "mineru", "unstructured", "marker"]:
        assert by_id[engine]["resource_class"] == "layout"
        assert by_id[engine]["readiness"] == "unconfigured"
        assert by_id[engine]["deployment_id"] is None
        assert by_id[engine]["model_revision"] is None


def test_configured_bridge_is_not_reported_as_model_or_golden_qualified():
    registry = configured_registry(
        {
            "bridges": [
                {
                    "id": "mineru",
                    "endpoint": "http://localhost:8000/parse",
                    "version": "pinned-fixture",
                    "wire_format": "mineru-structured-v4",
                    "regions": True,
                }
            ],
            "native_layout": False,
        }
    )
    cap = registry.get("mineru").capabilities.model_dump()
    assert cap["readiness"] == "configured"
    assert cap["qualification"] == "pending"
    assert cap["deployment_id"]
    assert cap["model_revision"] is None
    assert "require_regions" in cap["supported_requirements"]


def test_public_native_option_contracts_include_backend_requirements():
    contracts = DocumentClient().inspect_option_contracts()
    assert {
        "require_regions",
        "require_tables",
        "allow_partial",
        "max_fallback_attempts",
    } <= contracts["parse"]["properties"].keys()
    assert "max_bytes" in contracts["chunk"]["properties"]


def test_substitute_manifest_resource_class_is_explicit_and_requirements_agree():
    caps = ParserCapabilities(
        engine_id="custom",
        version="1",
        formats=["application/pdf"],
        bounding_boxes=True,
        tables=False,
    )
    assert caps.resource_class == "layout"
    assert caps.supported_requirements == ["require_regions"]


def test_bridge_deployment_identity_binds_wire_and_feature_configuration():
    def manifest(regions):
        return (
            configured_registry(
                {
                    "bridges": [
                        {
                            "id": "mineru",
                            "endpoint": "http://localhost:8000/parse",
                            "version": "pinned-fixture",
                            "wire_format": "mineru-structured-v4",
                            "regions": regions,
                        }
                    ],
                    "native_layout": False,
                }
            )
            .get("mineru")
            .capabilities
        )

    assert manifest(True).deployment_id != manifest(False).deployment_id


def test_optional_native_layout_has_an_unconfigured_manifest_in_the_core_registry():
    capabilities = {cap.engine_id: cap for cap in DocumentClient().inspect_capabilities()}
    assert "pymupdf" in capabilities
    assert capabilities["pymupdf"].available is False
    assert capabilities["pymupdf"].ocr is False
    assert capabilities["pymupdf"].resource_class == "layout"


def test_local_qualification_is_bound_to_manifest_digest_and_bridge(tmp_path):
    import hashlib
    import json

    import pytest

    entry = {
        "id": "mineru",
        "endpoint": "http://127.0.0.1:8813/parse",
        "version": "pinned-profile",
        "wire_format": "mineru-structured-v4",
        "model_revision": "a" * 40,
        "ocr": True,
        "tables": True,
        "regions": False,
    }
    manifest = {
        "bridge": entry.copy(),
        "qualification": "passed_local_fixture_profile",
        "broader_qualification": "pending_representative_corpus_and_recovery",
        "fixtures": [
            {"id": name, "state": "passed"}
            for name in ["native", "scanned", "table", "rotated", "multilingual"]
        ],
        "audit": {"tokenizer_attempts": [], "network_attempts": []},
    }
    path = tmp_path / "qualification.json"
    path.write_text(json.dumps(manifest))
    entry.update(
        qualification_manifest=str(path),
        qualification_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
    )
    cap = (
        configured_registry({"bridges": [entry], "native_layout": False}).get("mineru").capabilities
    )
    assert cap.qualification == "local_fixture_passed"
    assert cap.qualification_manifest_sha256 == entry["qualification_sha256"]
    assert cap.readiness == "configured"
    changed = dict(entry, version="different-profile")
    with pytest.raises(ValueError, match="qualification"):
        configured_registry({"bridges": [changed], "native_layout": False})
    path.write_text("{}")
    with pytest.raises(ValueError, match="qualification"):
        configured_registry({"bridges": [entry], "native_layout": False})
