"""Public product composition and verification, exercised through SDK imports."""

import json

import pytest


def test_product_api_is_importable_and_reads_only_explicit_environment(tmp_path, monkeypatch):
    from knowledge_orchestrator.products import KnowledgeProductConfig

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_MODEL", raising=False)
    monkeypatch.delenv("OPENROUTER_EMBEDDING_MODEL", raising=False)
    path = tmp_path / ".env"
    content = (
        'OPENROUTER_API_KEY="synthetic-private-key"\n'
        "OPENROUTER_MODEL=openai/example-completion\n"
        "OPENROUTER_EMBEDDING_MODEL=openai/example-embedding\n"
        "OPENROUTER_EMBEDDING_DIMENSIONS=3\n"
    )
    path.write_text(content)
    config = KnowledgeProductConfig.from_env(path)
    assert config.completion.model == "openai/example-completion"
    assert config.embedding["model"] == "openai/example-embedding"
    assert config.embedding["dimensions"] == 3
    assert "synthetic-private-key" not in config.model_dump_json()
    assert path.read_text() == content


def test_public_verifier_rejects_missing_manifest(tmp_path):
    from knowledge_orchestrator.products import verify_product

    with pytest.raises(ValueError, match="manifest"):
        verify_product(tmp_path)


def test_public_verifier_reloads_selected_outputs_and_detects_rehashed_capture_corruption(tmp_path):
    import hashlib

    from create_knowledge_product import run_product
    from knowledge_orchestrator.products import verify_product

    output = tmp_path / "product"
    manifest = run_product(output)
    report = verify_product(output)
    assert report["status"] == "verified"
    assert report["documents"][0]["entities"] == 2
    assert report["documents"][0]["claims"] == 1
    path = output / manifest["documents"][0]["path"] / "orchestration.json"
    data = json.loads(path.read_text())
    key = next(iter(data["payloads"]))
    data["payloads"][key] = {"tampered": True}
    path.write_text(json.dumps(data))
    for artifact in manifest["artifacts"]:
        if artifact["path"] == path.relative_to(output).as_posix():
            artifact["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    (output / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="Captured payload integrity mismatch"):
        verify_product(output)


def test_verifier_requires_every_original_input_and_rejects_escaping_manifest_paths(tmp_path):
    import shutil

    from create_knowledge_product import CORPUS, run_product
    from knowledge_orchestrator.products import verify_product

    output = tmp_path / "product"
    manifest = run_product(output)
    sources = tmp_path / "sources"
    shutil.copytree(CORPUS, sources)
    (sources / "omitted.txt").write_text("Must not be silently omitted")
    with pytest.raises(ValueError, match="complete original source"):
        verify_product(output, source_dir=sources)
    manifest["artifacts"][0]["path"] = "../outside.json"
    (output / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="inside the product"):
        verify_product(output)


def _change_product_file(output, manifest, path, value):
    import hashlib

    path.write_text(json.dumps(value))
    for artifact in manifest["artifacts"]:
        if artifact["path"] == path.relative_to(output).as_posix():
            artifact["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    (output / "manifest.json").write_text(json.dumps(manifest))


def test_verifier_rejects_stripped_captures_even_with_updated_outer_checksum(tmp_path):
    from create_knowledge_product import run_product
    from knowledge_orchestrator.products import verify_product

    output = tmp_path / "product"
    manifest = run_product(output)
    path = output / manifest["documents"][0]["path"] / "orchestration.json"
    run = json.loads(path.read_text())
    run["captures"] = []
    _change_product_file(output, manifest, path, run)
    with pytest.raises(ValueError):
        verify_product(output)


def test_verifier_rejects_forged_receipts_and_rebranding(tmp_path):
    from create_knowledge_product import run_product
    from knowledge_orchestrator.products import verify_product

    output = tmp_path / "product"
    manifest = run_product(output)
    receipt = manifest["documents"][0]["acknowledgement"]
    receipt.update(update_id="bad", evaluation_id="bad", bundle_path="bad")
    (output / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        verify_product(output)
    receipt.update(
        update_id=json.loads(
            (output / manifest["documents"][0]["path"] / "update.json").read_text()
        )["update_id"],
        evaluation_id=manifest["documents"][0]["evaluation_id"],
        bundle_path=manifest["documents"][0]["path"],
    )
    manifest["product_id"] = "forged-product"
    (output / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        verify_product(output)


def test_verifier_rejects_external_manifest_symlink(tmp_path):
    from create_knowledge_product import run_product
    from knowledge_orchestrator.products import verify_product

    output = tmp_path / "product"
    run_product(output)
    external = tmp_path / "external.json"
    (output / "manifest.json").rename(external)
    (output / "manifest.json").symlink_to(external)
    with pytest.raises(ValueError):
        verify_product(output)
