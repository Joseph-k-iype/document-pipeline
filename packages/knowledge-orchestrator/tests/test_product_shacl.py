"""The actual seven-SDK product protocol gates success on full Core."""

import hashlib
import json

import pytest
from create_knowledge_product import CORPUS
from knowledge_orchestrator.products import create_product, verify_product


def clients():
    from chunk_embed import ChunkingClient, EmbeddingClient, GovernancePolicy
    from document_parser import ParserClient
    from entity_extract import ExtractionClient
    from knowledge_orchestrator.products import ProductClients
    from knowledge_product_fixtures import FixtureCompletion, FixtureEmbeddings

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
        ExtractionClient({"strategy": "structured"}, provider=FixtureCompletion()),
    )


def test_new_product_has_full_core_schema_receipt_and_offline_verification(tmp_path):
    out = tmp_path / "product"
    manifest = create_product(CORPUS, out, clients=clients())
    receipt = manifest["schema_validation"]
    assert receipt["profile"] == "pyshacl-core-v1" and receipt["conforms"]
    assert receipt["engine"] == "pyshacl" and receipt["engine_version"]
    assert (out / "schema/knowledge.ttl").is_file()
    assert (out / "schema/report.ttl").is_file()
    assert (
        manifest["documents"][0]["acknowledgement"]["schema_validation_id"]
        == receipt["validation_id"]
    )
    assert verify_product(out)["shacl"]["conforms"]


def test_nonconformance_exports_diagnostics_without_success_or_ack(tmp_path, monkeypatch):
    from knowledge_sources import SyncClient

    acks = []
    monkeypatch.setattr(SyncClient, "acknowledge", lambda *args, **kwargs: acks.append(args))
    shapes = """@prefix kp: <urn:knowledge-sdk:product:v1:> .
@prefix sh: <http://www.w3.org/ns/shacl#> .
<urn:domain:Reject> a sh:NodeShape ; sh:targetClass kp:Claim ;
 sh:property [ sh:path kp:canonicalId ; sh:hasValue "impossible" ] ."""
    out = tmp_path / "failed"
    with pytest.raises(ValueError, match="SHACL|conform"):
        create_product(CORPUS, out, clients=clients(), product_schema={"shapes": shapes})
    assert not acks and not (out / "manifest.json").exists()
    assert not json.loads((out / "schema/report.json").read_text())["conforms"]


@pytest.mark.parametrize("change", ["rdf", "marker"])
def test_schema_protocol_rejects_rehashed_graph_or_removed_marker(tmp_path, change):
    out = tmp_path / "product"
    manifest = create_product(CORPUS, out, clients=clients())
    if change == "marker":
        manifest.pop("schema_validation")
    else:
        p = out / "schema/knowledge.ttl"
        p.write_text(p.read_text().replace('"Alice"', '"Mallory"'))
        for artifact in manifest["artifacts"]:
            if artifact["path"] == "schema/knowledge.ttl":
                artifact["sha256"] = hashlib.sha256(p.read_bytes()).hexdigest()
    (out / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="[Ss]chema|SHACL|RDF"):
        verify_product(out)


def test_domain_binding_and_shapes_apply_to_the_actual_product(tmp_path):
    from rdflib import RDF, Graph, URIRef

    schema = {
        "ontology": "@prefix owl: <http://www.w3.org/2002/07/owl#> . <urn:domain:Human> a owl:Class .",
        "class_bindings": {"person": "urn:domain:Human"},
        "shapes": """@prefix sh: <http://www.w3.org/ns/shacl#> .
<urn:domain:HumanShape> a sh:NodeShape ; sh:targetClass <urn:domain:Human> ;
 sh:property [ sh:path <http://www.w3.org/2000/01/rdf-schema#label> ; sh:hasValue "Alice" ] .""",
    }
    out = tmp_path / "domain"
    manifest = create_product(CORPUS, out, clients=clients(), product_schema=schema)
    graph = Graph().parse(out / "schema/knowledge.ttl", format="turtle")
    assert list(graph.subjects(RDF.type, URIRef("urn:domain:Human")))
    assert manifest["schema_validation"]["conforms"]
    assert verify_product(out)["shacl"]["conforms"]


def test_invalid_domain_schema_fails_before_provider_calls(tmp_path):
    instance = clients()
    calls = []
    original = instance.extraction.provider.complete_json

    async def observed(*args, **kwargs):
        calls.append(args)
        return await original(*args, **kwargs)

    instance.extraction.provider.complete_json = observed
    with pytest.raises(ValueError, match="declared"):
        create_product(
            CORPUS,
            tmp_path / "invalid",
            clients=instance,
            product_schema={"class_bindings": {"person": "urn:domain:Missing"}},
        )
    assert not calls and not (tmp_path / "invalid/manifest.json").exists()


def test_historical_bundle_keeps_its_original_protocol():
    from pathlib import Path

    fixture = Path(__file__).parent / "fixtures/legacy-structured-product"
    assert verify_product(fixture)["shacl"]["status"] == "not_performed"


def test_equivalent_rdf_serialization_is_verified_by_graph_meaning(tmp_path):
    out = tmp_path / "product"
    manifest = create_product(CORPUS, out, clients=clients())
    path = out / "schema/knowledge.ttl"
    path.write_text("".join(reversed(path.read_text().splitlines(True))))
    for artifact in manifest["artifacts"]:
        if artifact["path"] == "schema/knowledge.ttl":
            artifact["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    (out / "manifest.json").write_text(json.dumps(manifest))
    assert verify_product(out)["shacl"]["conforms"]


def test_different_numeric_lexeme_is_not_an_equivalent_rdf_term(tmp_path):
    out = tmp_path / "product"
    manifest = create_product(CORPUS, out, clients=clients())
    path = out / "schema/knowledge.ttl"
    before = path.read_text()
    after = before.replace(
        '"0"^^<http://www.w3.org/2001/XMLSchema#integer>',
        '"00"^^<http://www.w3.org/2001/XMLSchema#integer>',
        1,
    )
    assert after != before
    path.write_text(after)
    for artifact in manifest["artifacts"]:
        if artifact["path"] == "schema/knowledge.ttl":
            artifact["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    (out / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="RDF"):
        verify_product(out)
