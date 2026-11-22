"""The product exports real supported tuples and retains candidate diagnostics."""

import json

import pytest


def clients():
    from chunk_embed import ChunkingClient, EmbeddingClient, GovernancePolicy
    from document_parser import ParserClient
    from entity_extract import ExtractionClient
    from knowledge_orchestrator.products import ProductClients
    from knowledge_product_fixtures import FixtureEmbeddings
    from test_structured_strategy import StructuredFixture

    return ProductClients(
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
        ExtractionClient({"strategy": "structured"}, provider=StructuredFixture()),
    )


def test_structured_product_exports_and_reloads_supported_tuples(tmp_path):
    from create_knowledge_product import CORPUS
    from knowledge_orchestrator.products import (
        create_product,
        load_product_extractions,
        verify_product,
    )

    out = tmp_path / "product"
    manifest = create_product(CORPUS, out, clients=clients())
    assert manifest["structured_revision"] == "structured-v1"
    assert manifest["documents"][0]["knowledge_view"]["extraction"].endswith(
        "validated-extraction.json"
    )
    r = load_product_extractions(out)[0]
    assert r.assertions[0].object_id is not None
    assert r.assertions[0].qualifiers.semantic_status == "supported"
    assert not any(":reports-" in a.predicate_uri for a in r.assertions)
    assert verify_product(out)["semantic_quality"] == "structured_fixture_checks"
    assert (out / manifest["documents"][0]["path"] / "semantic-validation.json").is_file()
    assert not load_product_extractions(out, view="needs_review")[0].assertions
    assert load_product_extractions(out, view="candidates")[0].semantic_report


def test_structured_report_tampering_is_rejected_even_after_rehashing(tmp_path):
    import hashlib

    from create_knowledge_product import CORPUS
    from knowledge_orchestrator.products import create_product, verify_product

    out = tmp_path / "product"
    m = create_product(CORPUS, out, clients=clients())
    name = m["documents"][0]["path"] + "/semantic-validation.json"
    p = out / name
    value = json.loads(p.read_text())
    value["decisions"] = []
    p.write_text(json.dumps(value))
    for a in m["artifacts"]:
        if a["path"] == name:
            a["sha256"] = hashlib.sha256(p.read_bytes()).hexdigest()
    (out / "manifest.json").write_text(json.dumps(m))
    with pytest.raises(ValueError, match="[Ss]tructured|[Ss]emantic"):
        verify_product(out)


def test_supported_evaluation_scores_are_recomputed_after_rehashed_tampering(tmp_path):
    import hashlib

    from create_knowledge_product import CORPUS
    from knowledge_orchestrator.products import create_product, verify_product

    out = tmp_path / "product"
    m = create_product(CORPUS, out, clients=clients())
    name = m["documents"][0]["path"] + "/validated-evaluation.json"
    p = out / name
    value = json.loads(p.read_text())
    value["aggregates"][0]["value"] = 0.25
    p.write_text(json.dumps(value))
    for a in m["artifacts"]:
        if a["path"] == name:
            a["sha256"] = hashlib.sha256(p.read_bytes()).hexdigest()
    (out / "manifest.json").write_text(json.dumps(m))
    with pytest.raises(ValueError, match="evaluation"):
        verify_product(out)


def test_failed_required_semantic_reference_prevents_ack_and_manifest(tmp_path, monkeypatch):
    import hashlib

    from create_knowledge_product import CORPUS
    from knowledge_orchestrator.products import create_product
    from knowledge_sources import SyncClient

    acks = []
    monkeypatch.setattr(SyncClient, "acknowledge", lambda *args, **kwargs: acks.append(args))
    source = next(CORPUS.iterdir())
    sha = hashlib.sha256(source.read_bytes()).hexdigest()
    config = {
        "completion": {"model": "structured-fixture"},
        "embedding": {"model": "fixture-embedding-v1", "api_key_env": "UNUSED"},
        "semantic_reference": {
            "sources": {
                sha: {
                    "cases": [
                        {
                            "id": "wrong-employer",
                            "predicates": ["works-at"],
                            "subject": ["Alice"],
                            "object": ["Other"],
                            "expected": "supported",
                        }
                    ]
                }
            }
        },
    }
    out = tmp_path / "failed"
    with pytest.raises(ValueError, match="[Ss]emantic reference"):
        create_product(CORPUS, out, config=config, clients=clients())
    assert not acks and not (out / "manifest.json").exists()
    assert (next((out / "documents").iterdir()) / "semantic-reference-results.json").is_file()


@pytest.mark.parametrize("limit,complete", [(1, False), (8, True)])
def test_explicit_product_attempt_limit_is_enforced_by_outer_workflow(tmp_path, limit, complete):
    from create_knowledge_product import CORPUS
    from knowledge_orchestrator.products import create_product

    config = {
        "completion": {"model": "structured-fixture"},
        "embedding": {"model": "fixture-embedding-v1", "api_key_env": "UNUSED"},
        "max_provider_attempts": limit,
    }
    output = tmp_path / "budget"
    if complete:
        assert create_product(CORPUS, output, config=config, clients=clients())["documents"]
    else:
        with pytest.raises(ValueError, match="Processing failed"):
            create_product(CORPUS, output, config=config, clients=clients())
        assert not (output / "manifest.json").exists()
