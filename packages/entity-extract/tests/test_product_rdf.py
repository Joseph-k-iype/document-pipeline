"""The graph describes qualified claims rather than unconditional facts."""


def test_rdf_preserves_qualified_claims_domain_types_and_exact_evidence():
    from entity_extract import ExtractionClient
    from entity_extract.ontology import OntologyManager
    from entity_extract.ontology.product_rdf import project_product_rdf
    from entity_extract.ontology.product_schema import ProductSchema, resolve_product_schema
    from rdflib import RDF, Graph, Literal, Namespace, URIRef
    from test_structured_strategy import StructuredFixture

    result = ExtractionClient({"strategy": "structured"}, provider=StructuredFixture()).extract(
        "Alice works at Acme."
    )
    # Projection must preserve qualifiers supplied by its caller, without shortcuts.
    claim = result.assertions[0]
    claim = claim.model_copy(
        update={
            "qualifiers": claim.qualifiers.model_copy(
                update={
                    "polarity": "negative",
                    "modality": "conditional",
                    "conditions": ["If enabled"],
                }
            )
        }
    )
    result = result.model_copy(update={"assertions": (claim,)})
    schema = resolve_product_schema(
        ProductSchema(
            ontology="@prefix owl: <http://www.w3.org/2002/07/owl#> . <urn:domain:Human> a owl:Class .",
            class_bindings={"person": "urn:domain:Human"},
        )
    )
    text, mapping = project_product_rdf([result], schema)
    graph = Graph().parse(data=text, format="turtle")
    kp = Namespace("urn:knowledge-sdk:product:v1:")
    node = next(graph.subjects(RDF.type, kp.Claim))
    assert graph.value(node, kp.polarity) == Literal("negative")
    assert graph.value(node, kp.condition) == Literal("If enabled")
    subject = graph.value(node, RDF.subject)
    assert (subject, RDF.type, URIRef("urn:domain:Human")) in graph
    assert (subject, graph.value(node, RDF.predicate), graph.value(node, RDF.object)) not in graph
    evidence = next(graph.objects(node, kp.evidence))
    assert str(graph.value(evidence, kp.quote)) == result.evidence[0].spans[0].quote
    assert mapping["claims"][0]["assertion_id"] == claim.id
    mapped = next(row for row in mapping["entities"] if row["entity_id"] == claim.subject_id)
    assert mapped["canonical_kind"] == "urn:knowledge-docs:open:class:person"
    assert mapped["bound_kind"] == "urn:domain:Human"
    assert mapping["claims"][0]["canonical_predicate"] == claim.predicate_uri
    assert mapping["claims"][0]["bound_predicate"] == claim.predicate_uri
    assert OntologyManager().validate(text, schema.shapes).conforms


def test_base_shapes_independently_enforce_predicate_object_roles():
    from entity_extract import ExtractionClient
    from entity_extract.ontology import OntologyManager
    from entity_extract.ontology.product_rdf import project_product_rdf
    from entity_extract.ontology.product_schema import resolve_product_schema
    from test_structured_strategy import StructuredFixture

    result = ExtractionClient({"strategy": "structured"}, provider=StructuredFixture()).extract(
        "Alice works at Acme."
    )
    wrong = result.assertions[0].model_copy(update={"object_id": None, "literal": "Acme"})
    result = result.model_copy(update={"assertions": (wrong,)})
    schema = resolve_product_schema()
    graph, _ = project_product_rdf([result], schema)
    assert not OntologyManager().validate(graph, schema.shapes).conforms


def test_domain_bindings_never_match_a_foreign_iri_suffix():
    from entity_extract import ExtractionClient
    from entity_extract.ontology.product_rdf import project_product_rdf
    from entity_extract.ontology.product_schema import resolve_product_schema
    from rdflib import RDF, Graph, URIRef
    from test_client import Provider

    class Foreign(Provider):
        async def complete_json(self, *args, **kwargs):
            response = await super().complete_json(*args, **kwargs)
            for entity in response.content["entities"]:
                if entity["class_uri"].endswith(":person"):
                    entity["class_uri"] = "urn:unrelated:person"
            for claim in response.content["assertions"]:
                claim["predicate_uri"] = "urn:unrelated:works-at"
            return response

    schema = resolve_product_schema(
        {
            "ontology": """@prefix owl: <http://www.w3.org/2002/07/owl#> .
<urn:unrelated:person> a owl:Class . <urn:domain:Human> a owl:Class .
<urn:unrelated:works-at> a owl:ObjectProperty . <urn:domain:employer> a owl:ObjectProperty .""",
            "class_bindings": {"person": "urn:domain:Human"},
            "predicate_bindings": {"works-at": "urn:domain:employer"},
        }
    )
    result = ExtractionClient({"strategy": "llm_joint"}, provider=Foreign()).extract(
        "Alice works at Acme.", ontology=schema.bundle
    )
    text, _ = project_product_rdf([result], schema)
    graph = Graph().parse(data=text, format="turtle")
    assert not list(graph.subjects(RDF.type, URIRef("urn:domain:Human")))
    assert list(graph.subjects(RDF.predicate, URIRef("urn:unrelated:works-at")))
