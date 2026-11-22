"""Review amendments must preserve immutable execution evidence and bind corrections."""

import hashlib
import json

import pytest


def _legacy_product(output):
    from chunk_embed import ChunkingClient, EmbeddingClient, GovernancePolicy
    from create_knowledge_product import CORPUS
    from document_parser import ParserClient
    from entity_extract import ExtractionClient
    from knowledge_orchestrator.products import ProductClients, create_product
    from knowledge_product_fixtures import FixtureCompletion, FixtureEmbeddings

    clients = ProductClients(
        ParserClient(),
        ChunkingClient(),
        EmbeddingClient(
            {
                "provider": "gateway",
                "base_url": "http://localhost/fixture",
                "model": "fixture-embedding-v1",
                "dimensions": 8,
            },
            provider=FixtureEmbeddings(),
            policy=GovernancePolicy(remote_processing_consent=True),
        ),
        ExtractionClient({"strategy": "llm_joint"}, provider=FixtureCompletion()),
    )
    return create_product(CORPUS, output, clients=clients)


def _review(output, manifest):
    base = output / manifest["documents"][0]["path"]
    result = json.loads((base / "extraction.json").read_text())
    block = result["document"]["blocks"][0]
    label = result["entities"][0]["label"]
    return {
        "id": "review-fixture-1",
        "reviewer": "automated-source-review",
        "reviewed_at": "2026-11-22T00:00:00Z",
        "method": "model_assisted_source_review",
        "model": "fixture-reviewer",
        "limitations": ["Synthetic review tests mechanics, not semantic quality."],
        "documents": [
            {
                "document_id": result["document"]["document_id"],
                "original_result_id": result["id"],
                "original_sha256": hashlib.sha256(
                    (base / "extraction.json").read_bytes()
                ).hexdigest(),
                "reviewed_pages": sorted(
                    {
                        b["page_number"]
                        for b in result["document"]["blocks"]
                        if b["page_number"] is not None
                    }
                ),
                "entities": [
                    {"id": e["id"], "action": "retain", "reason": "Fixture entity."}
                    for e in result["entities"]
                ],
                "claims": [
                    {"id": a["id"], "action": "exclude", "reason": "Fixture semantic defect."}
                    for a in result["assertions"]
                ],
                "additions": [
                    {
                        "subject": label,
                        "predicate": "urn:knowledge-docs:open:property:reviewed-statement",
                        "literal": block["text"],
                        "evidence": [
                            {
                                "block_id": block["block_id"],
                                "start": 0,
                                "end": len(block["text"]),
                                "quote": block["text"],
                                "evidence_refs": block["evidence_refs"],
                            }
                        ],
                        "reason": "Restore a complete source statement.",
                    }
                ],
                "source_issues": [],
            }
        ],
    }


def test_review_preserves_raw_outputs_and_exports_reproducible_corrected_view(tmp_path):
    from knowledge_orchestrator.products import (
        apply_product_review,
        load_product_extractions,
        verify_product,
    )

    original = tmp_path / "original"
    manifest = _legacy_product(original)
    review = _review(original, manifest)
    output = tmp_path / "reviewed"
    amended = apply_product_review(original, output, review=review)
    entry = amended["documents"][0]
    assert (output / entry["path"] / "extraction.json").read_bytes() == (
        original / entry["path"] / "extraction.json"
    ).read_bytes()
    corrected = json.loads((output / entry["knowledge_view"]["extraction"]).read_text())
    assert corrected["id"] != review["documents"][0]["original_result_id"]
    assert corrected["provenance"]["context"]["run_id"] == review["id"]
    assert (
        corrected["assertions"][0]["literal"] == review["documents"][0]["additions"][0]["literal"]
    )
    assert load_product_extractions(output)[0].id == corrected["id"]
    report = verify_product(output)
    assert report["semantic_quality"] == "model_assisted_review_with_known_limits"
    assert report["review"]["documents"][0]["excluded_claims"] == 1
    assert report["review"]["documents"][0]["added_claims"] == 1
    assert entry["acknowledgement"] == manifest["documents"][0]["acknowledgement"]
    assert report["shacl"]["review"]["conforms"]
    assert verify_product(original)["semantic_quality"] == "unassessed"
    # Rehashed outer artifacts cannot substitute a different semantic view.
    path = output / entry["knowledge_view"]["extraction"]
    corrected["model"] = "forged-reviewer"
    path.write_text(json.dumps(corrected))
    for artifact in amended["artifacts"]:
        if artifact["path"] == path.relative_to(output).as_posix():
            artifact["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    (output / "manifest.json").write_text(json.dumps(amended))
    with pytest.raises(ValueError, match="review"):
        verify_product(output)


@pytest.mark.parametrize(
    "defect",
    ["missing_decision", "stale_input", "unbound_quote", "missing_page", "unsupported_literal"],
)
def test_review_rejects_incomplete_or_ungrounded_corrections(tmp_path, defect):
    from knowledge_orchestrator.products import apply_product_review

    original = tmp_path / "original"
    manifest = _legacy_product(original)
    review = _review(original, manifest)
    doc = review["documents"][0]
    if defect == "missing_decision":
        doc["entities"].pop()
    elif defect == "stale_input":
        doc["original_sha256"] = "0" * 64
    elif defect == "unbound_quote":
        doc["additions"][0]["evidence"][0]["quote"] = "invented"
    elif defect == "missing_page":
        doc["reviewed_pages"] = [999]
    else:
        doc["additions"][0]["literal"] = "Unsupported invented assertion"
    output = tmp_path / "invalid"
    with pytest.raises(ValueError):
        apply_product_review(original, output, review=review)
    assert not (output / "manifest.json").exists()


def test_review_verification_recomputes_evaluation_metrics(tmp_path):
    from knowledge_orchestrator.products import apply_product_review, verify_product

    original = tmp_path / "original"
    manifest = _legacy_product(original)
    output = tmp_path / "reviewed"
    amended = apply_product_review(original, output, review=_review(original, manifest))
    path = output / amended["documents"][0]["knowledge_view"]["evaluation"]
    evaluation = json.loads(path.read_text())
    evaluation["aggregates"][0]["value"] = 0.5
    path.write_text(json.dumps(evaluation))
    for artifact in amended["artifacts"]:
        if artifact["path"] == path.relative_to(output).as_posix():
            artifact["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    (output / "manifest.json").write_text(json.dumps(amended))
    with pytest.raises(ValueError, match="review evaluation"):
        verify_product(output)


def test_review_cannot_keep_claims_with_excluded_endpoints_or_overwrite_output(tmp_path):
    from knowledge_orchestrator.products import apply_product_review

    original = tmp_path / "original"
    manifest = _legacy_product(original)
    review = _review(original, manifest)
    review["documents"][0]["entities"][0]["action"] = "exclude"
    review["documents"][0]["claims"][0]["action"] = "retain"
    with pytest.raises(ValueError, match="excluded entity"):
        apply_product_review(original, tmp_path / "invalid", review=review)
    destination = tmp_path / "nonempty"
    destination.mkdir()
    (destination / "keep.txt").write_text("keep")
    with pytest.raises(ValueError, match="absent or empty"):
        apply_product_review(original, destination, review=_review(original, manifest))
    assert (destination / "keep.txt").read_text() == "keep"


def test_legacy_review_cannot_publish_an_ambiguous_structured_policy(tmp_path):
    from create_knowledge_product import run_product
    from knowledge_orchestrator.products import apply_product_review

    original = tmp_path / "structured"
    manifest = run_product(original)
    output = tmp_path / "ambiguous"
    with pytest.raises(ValueError, match="[Ss]tructured"):
        apply_product_review(original, output, review=_review(original, manifest))
    assert not output.exists()
