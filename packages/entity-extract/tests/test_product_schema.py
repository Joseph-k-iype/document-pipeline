"""Domain schemas specialize a pinned SDK contract before processing."""

import pytest


def test_schema_resolves_bundled_contract_and_explicit_domain_bindings():
    from entity_extract.ontology.product_schema import ProductSchema, resolve_product_schema

    config = ProductSchema(
        ontology="@prefix owl: <http://www.w3.org/2002/07/owl#> . <urn:domain:Human> a owl:Class .",
        class_bindings={"person": "urn:domain:Human"},
    )
    resolved = resolve_product_schema(config)
    assert resolved.identity == resolve_product_schema(config).identity
    assert "Claim" in resolved.shapes and "Evidence" in resolved.ontology
    assert "urn:domain:Human" in resolved.ontology
    assert resolved.bundle.version_id and resolved.base_ontology_sha256


@pytest.mark.parametrize(
    "change",
    [
        {"class_bindings": {"person": "urn:domain:Missing"}},
        {"class_bindings": {"not-a-kind": "urn:domain:Human"}},
        {"class_bindings": {"person": "urn:domain:Human", "organization": "urn:domain:Human"}},
        {"predicate_bindings": {"works-at": "urn:domain:Human"}},
        {
            "shapes": "<urn:knowledge-sdk:product:v1:ClaimShape> <http://www.w3.org/ns/shacl#deactivated> true ."
        },
    ],
)
def test_invalid_or_weakening_domain_schema_is_rejected(change):
    from entity_extract.ontology.product_schema import ProductSchema, resolve_product_schema

    values = {
        "ontology": "@prefix owl: <http://www.w3.org/2002/07/owl#> . <urn:domain:Human> a owl:Class .",
        **change,
    }
    with pytest.raises(ValueError):
        resolve_product_schema(ProductSchema(**values))


def test_pinned_bindings_cannot_change_after_resolution():
    from entity_extract.ontology.product_schema import resolve_product_schema

    schema = resolve_product_schema(
        {
            "ontology": "@prefix owl: <http://www.w3.org/2002/07/owl#> . <urn:domain:Human> a owl:Class .",
            "class_bindings": {"person": "urn:domain:Human"},
        }
    )
    with pytest.raises(TypeError):
        schema.bundle.term_bindings["classes"]["person"] = "urn:domain:Changed"
    with pytest.raises(TypeError):
        schema.config.class_bindings["person"] = "urn:domain:Changed"


def test_resolved_public_contract_rejects_unknown_fields():
    from entity_extract.ontology.product_schema import ResolvedProductSchema, resolve_product_schema
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="extra"):
        ResolvedProductSchema.model_validate(
            {**resolve_product_schema().model_dump(), "schema_id_typo": "unnoticed"}
        )


def test_resolved_shapes_preserve_typed_literal_lexical_forms():
    from entity_extract.ontology import OntologyManager
    from entity_extract.ontology.product_schema import resolve_product_schema

    shapes = """@prefix sh: <http://www.w3.org/ns/shacl#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
<urn:domain:S> a sh:NodeShape ; sh:targetNode <urn:domain:A> ;
 sh:property [ sh:path <urn:domain:v> ; sh:hasValue "01"^^xsd:integer ] ."""
    data = '<urn:domain:A> <urn:domain:v> "01"^^<http://www.w3.org/2001/XMLSchema#integer> .'
    schema = resolve_product_schema({"shapes": shapes})
    assert OntologyManager().validate(data, shapes).conforms
    assert OntologyManager().validate(data, schema.shapes).conforms
