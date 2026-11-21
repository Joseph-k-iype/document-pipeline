"""Optional ontology integration tests, exercised against real Maplib."""

import json
import socket

import pytest

pytest.importorskip("maplib")
pytest.importorskip("pyoxigraph")

from knowledge_docs.errors import InputValidationError, ResourceLimitError, SecurityPolicyError
from knowledge_docs.ontology import OntologyBundle, OntologyManager

PREFIX = """@prefix ex: <https://example.org/> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
"""
SH = """@prefix sh: <http://www.w3.org/ns/shacl#> .
@prefix ex: <https://example.org/> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
"""


def test_import_query_profile_and_deterministic_context():
    manager = OntologyManager()
    bundle = manager.import_bundle(
        PREFIX
        + """
ex:Thing a owl:Class; rdfs:label "Thing"@en .
ex:Person a owl:Class; rdfs:subClassOf ex:Thing; rdfs:label "Person"@en, "Personne"@fr .
ex:age a owl:DatatypeProperty; rdfs:domain ex:Person; rdfs:range xsd:integer .
<https://other.example/Person> a owl:Class ."""
    )
    assert OntologyBundle.model_validate_json(bundle.model_dump_json()) == bundle
    assert len([t for t in bundle.terms if t.uri.endswith("Person")]) == 2
    assert manager.query(bundle, "ASK {<https://example.org/Person> ?p ?o}")
    profile = manager.compile_profile(bundle)
    assert "https://example.org/age" in profile.valid_uris
    assert profile.properties[0].required is False
    assert profile.properties[0].range == ["http://www.w3.org/2001/XMLSchema#integer"]
    context = manager.context(bundle, "person", limit=3)
    assert "https://example.org/Person" in {t.uri for t in context}
    assert "https://example.org/Thing" in {t.uri for t in context}
    assert context == manager.context(bundle, "person", limit=3)
    assert '"Personne"@fr' in bundle.nquads


def test_named_graphs_literals_and_blank_node_isolation():
    manager = OntologyManager()
    text = '<urn:g> { _:a <urn:p> "01"^^<http://www.w3.org/2001/XMLSchema#integer>; <urn:q> "été"@fr . }'
    first = manager.import_bundle(text, syntax="trig")
    other = manager.import_bundle(text + "\n<urn:g> { <urn:x> <urn:p> _:a . }", syntax="trig")
    assert first.content == text
    assert "<urn:g>" in first.nquads and '"été"@fr' in first.nquads
    assert manager.query(first, 'ASK {GRAPH <urn:g> {?s <urn:q> "été"@fr}}')
    assert first.blank_node_scope != other.blank_node_scope
    delta = manager.diff(first, other)
    assert len(delta.added) == 1 and delta.removed == []


@pytest.mark.parametrize(
    "syntax,text",
    [("turtle", "not valid RDF"), ("n3", "{ <urn:s> <urn:p> ?x } => { ?x <urn:p> <urn:o> } .")],
)
def test_invalid_syntax_and_n3_rules_fail(syntax, text):
    with pytest.raises(InputValidationError):
        OntologyManager().import_bundle(text, syntax=syntax)


def test_n3_turtle_subset_is_explicit():
    bundle = OntologyManager().import_bundle("<urn:s> <urn:p> <urn:o> .", syntax="n3")
    assert "n3_turtle_subset" in [d.code for d in bundle.diagnostics]


@pytest.mark.parametrize(
    "payload",
    [
        {"@context": "https://evil.example/context", "@id": "urn:s"},
        {"@context": {"x": {"@id": "urn:x", "@context": ["https://evil.example/context"]}}},
        {"@context": {"@import": "file:///etc/passwd"}},
        {"nested": [{"@context": "file:///etc/passwd"}]},
    ],
)
def test_nested_remote_jsonld_contexts_never_fetch(monkeypatch, payload):
    def fail(*args, **kwargs):
        pytest.fail("network was attempted")

    monkeypatch.setattr(socket, "create_connection", fail)
    with pytest.raises(SecurityPolicyError):
        OntologyManager().import_bundle(json.dumps(payload), syntax="json-ld")


def test_xml_entities_and_unsupplied_imports_fail_closed():
    with pytest.raises(SecurityPolicyError):
        OntologyManager().import_bundle(
            '<!DOCTYPE rdf:RDF [<!ENTITY x SYSTEM "file:///etc/passwd">]><rdf:RDF/>',
            syntax="rdf/xml",
        )
    with pytest.raises(SecurityPolicyError):
        OntologyManager().import_bundle(
            PREFIX + "ex:onto a owl:Ontology; owl:imports <https://evil.example/ontology> ."
        )


def test_imports_require_versioned_supplied_dependency_and_are_included():
    manager = OntologyManager()
    content = PREFIX + "ex:onto a owl:Ontology; owl:imports <https://example.org/base> ."
    dependency = (
        PREFIX
        + "ex:base a owl:Ontology; owl:versionIRI <https://example.org/base/1> . ex:Base a owl:Class ."
    )
    bundle = manager.import_bundle(content, dependencies={"https://example.org/base": dependency})
    assert bundle.imports["https://example.org/base"]
    assert "https://example.org/Base" in manager.compile_profile(bundle).valid_uris
    with pytest.raises(SecurityPolicyError):
        manager.import_bundle(
            content, dependencies={"https://example.org/base": PREFIX + "ex:Base a owl:Class ."}
        )


def test_validation_reports_min_count_datatype_and_complete_dataset():
    manager = OntologyManager()
    shapes = (
        SH
        + """ex:S a sh:NodeShape; sh:targetClass ex:Person;
      sh:property [ sh:path ex:age; sh:minCount 1; sh:datatype xsd:integer ] ."""
    )
    missing = manager.validate(PREFIX + "ex:alice a ex:Person .", shapes)
    assert not missing.conforms
    assert "MinCountConstraintComponent" in missing.violations[0].constraint
    wrong = manager.validate(PREFIX + 'ex:alice a ex:Person; ex:age "old" .', shapes)
    assert not wrong.conforms
    assert "DatatypeConstraintComponent" in wrong.violations[0].constraint
    assert manager.validate(PREFIX + "ex:alice a ex:Person; ex:age 42 .", shapes).conforms
    whole_shapes = (
        SH
        + "ex:S a sh:NodeShape; sh:targetNode ex:alice; sh:property [ sh:path ex:age; sh:maxCount 1 ] ."
    )
    data = PREFIX + "ex:alice ex:age 42 .\nex:alice ex:age 43 ."
    assert not manager.validate(data, whole_shapes).conforms
    assert missing.profile == "sdk-shacl-subset-v1"


def test_unsupported_shapes_and_complex_paths_cannot_conform():
    manager = OntologyManager()
    for body in [
        "sh:or ( [ sh:class ex:A ] [ sh:class ex:B ] )",
        "sh:property [ sh:path [ sh:inversePath ex:p ]; sh:minCount 1 ]",
    ]:
        report = manager.validate(
            "", SH + "ex:S a sh:NodeShape; sh:targetNode ex:x; " + body + " ."
        )
        assert not report.conforms and report.unsupported


def test_subset_class_in_nodekind_pattern_and_closed():
    manager = OntologyManager()
    shapes = (
        SH
        + """ex:S a sh:NodeShape; sh:targetNode ex:a; sh:closed true;
      sh:property [sh:path ex:name; sh:nodeKind sh:Literal; sh:pattern "^A"; sh:in ("Alice" "Ana")] ."""
    )
    assert manager.validate(PREFIX + 'ex:a ex:name "Alice" .', shapes).conforms
    assert not manager.validate(PREFIX + 'ex:a ex:name "Bob"; ex:extra "x" .', shapes).conforms


def test_explicit_limits():
    with pytest.raises(ResourceLimitError):
        OntologyManager(max_input_bytes=2).import_bundle("<urn:s> <urn:p> <urn:o> .")
    with pytest.raises(ResourceLimitError):
        OntologyManager(max_triples=1).import_bundle("<urn:s> <urn:p> <urn:o>, <urn:q> .")


def test_repeated_blank_node_bundle_is_reproducible_and_diff_is_meaningful():
    manager = OntologyManager()
    text = PREFIX + "ex:A a owl:Class; rdfs:subClassOf [ a owl:Restriction; owl:onProperty ex:p ] ."
    a, b = manager.import_bundle(text), manager.import_bundle(text)
    assert a.nquads == b.nquads
    assert manager.diff(a, b).added == []
    assert manager.diff(a, b).removed == []


def test_bundle_collections_are_immutable():
    manager = OntologyManager()
    bundle = manager.import_bundle(PREFIX + "ex:A a owl:Class .")
    with pytest.raises((TypeError, AttributeError)):
        bundle.terms.append(bundle.terms[0])
    with pytest.raises((TypeError, AttributeError)):
        bundle.imports["urn:x"] = "changed"
    assert OntologyBundle.model_validate_json(bundle.model_dump_json()) == bundle


def test_unknown_datatype_and_nested_property_shapes_fail_closed():
    manager = OntologyManager()
    for body in [
        "sh:property [sh:path ex:p; sh:datatype ex:CustomType]",
        "sh:property [sh:path ex:p; sh:property [sh:path ex:q; sh:minCount 1]]",
    ]:
        report = manager.validate(
            "", SH + "ex:S a sh:NodeShape; sh:targetNode ex:x; " + body + " ."
        )
        assert not report.conforms and report.unsupported


def test_query_cannot_request_remote_service():
    manager = OntologyManager()
    bundle = manager.import_bundle("")
    with pytest.raises(SecurityPolicyError):
        manager.query(bundle, "SELECT * WHERE { SERVICE <https://evil.example/sparql> {?s ?p ?o} }")


def test_ontology_datatype_invalid_lexical_form_fails_validation():
    report = OntologyManager().validate(
        PREFIX + 'ex:a ex:p "oops"^^xsd:integer .',
        SH + "ex:S sh:targetNode ex:a; sh:property [sh:path ex:p; sh:datatype xsd:integer] .",
    )
    assert not report.conforms


def test_original_default_graph_is_preserved():
    manager = OntologyManager()
    bundle = manager.import_bundle("<urn:s> <urn:p> <urn:o> .")
    assert manager.query(bundle, "ASK { <urn:s> <urn:p> <urn:o> }")
    assert bundle.nquads == "<urn:s> <urn:p> <urn:o> ."


def test_validation_counts_values_across_named_documents():
    data = "<urn:doc1> { <urn:a> <urn:p> 1 . } <urn:doc2> { <urn:a> <urn:p> 2 . }"
    shapes = "<urn:shapes> { <urn:S> <http://www.w3.org/ns/shacl#targetNode> <urn:a>; <http://www.w3.org/ns/shacl#property> [ <http://www.w3.org/ns/shacl#path> <urn:p>; <http://www.w3.org/ns/shacl#maxCount> 1 ] . }"
    report = OntologyManager().validate(data, shapes, syntax="trig")
    assert not report.conforms
    assert report.violations[0].constraint.endswith("MaxCountConstraintComponent")


def test_extraction_scope_is_canonical_bounded_and_immutable():
    from pydantic import ValidationError

    from knowledge_docs.ontology.models import ExtractionScope

    assert ExtractionScope().class_uris is None
    scope = ExtractionScope(class_uris=["urn:B", "urn:A", "urn:B"])
    assert scope.class_uris == ["urn:A", "urn:B"]
    with pytest.raises(TypeError):
        scope.class_uris.append("urn:C")
    with pytest.raises(ValidationError):
        ExtractionScope(class_uris=[])
    with pytest.raises(ValidationError):
        ExtractionScope(class_uris=[f"urn:C{i}" for i in range(2001)])


def test_scoped_profile_context_and_validation_use_only_pinned_asserted_classes():
    from knowledge_docs.ontology.models import ExtractionScope

    manager = OntologyManager()
    bundle = manager.import_bundle(
        PREFIX
        + """
ex:Parent a owl:Class .
ex:Selected a owl:Class; rdfs:subClassOf ex:Parent .
ex:Child a owl:Class; rdfs:subClassOf ex:Selected .
ex:related a owl:ObjectProperty; rdfs:domain ex:Selected; rdfs:range ex:Parent .
ex:unrelated a owl:DatatypeProperty; rdfs:domain ex:Child .
"""
    )
    selected = ExtractionScope(class_uris=["https://example.org/Selected"])
    assert len(manager.compile_profile(bundle).classes) == 3
    profile = manager.compile_profile(bundle, scope=selected)
    assert [term.uri for term in profile.classes] == ["https://example.org/Selected"]
    assert {p.uri for p in profile.properties} == {
        "https://example.org/related",
        "https://example.org/unrelated",
    }
    terms = manager.context(bundle, "Parent Child unrelated", limit=2, scope=selected)
    assert {term.uri for term in terms} == {
        "https://example.org/Selected",
        "https://example.org/related",
    }
    assert len(manager.context(bundle, "", limit=0, scope=selected)) == 0
    for uri in ["urn:missing", "https://example.org/related"]:
        with pytest.raises(InputValidationError):
            manager.validate_scope(bundle, ExtractionScope(class_uris=[uri]))
    stale = manager.import_bundle(PREFIX + "ex:Other a owl:Class .")
    with pytest.raises(InputValidationError):
        manager.compile_profile(stale, scope=selected)


def test_large_selected_scope_keeps_relevant_property_in_bounded_context():
    from knowledge_docs.ontology.models import ExtractionScope

    manager = OntologyManager()
    bundle = manager.import_bundle(
        PREFIX
        + "\n".join(f"ex:C{i:03} a owl:Class ." for i in range(50))
        + "\nex:supply a owl:ObjectProperty; rdfs:domain ex:C000; rdfs:range ex:C001 ."
    )
    scope = ExtractionScope(class_uris=[f"https://example.org/C{i:03}" for i in range(50)])
    terms = manager.context(bundle, "supply", limit=40, scope=scope)
    assert len(terms) == 40
    assert "https://example.org/supply" in {term.uri for term in terms}
    assert any(term.kind == "class" for term in terms)


def test_cyclic_import_does_not_duplicate_root_blank_nodes():
    manager = OntologyManager()
    root = (
        PREFIX
        + 'ex:root a owl:Ontology; owl:versionInfo "1"; owl:imports ex:dep; rdfs:comment [ex:value "root"] .'
    )
    dependency = PREFIX + 'ex:dep a owl:Ontology; owl:versionInfo "1"; owl:imports ex:root .'
    bundle = manager.import_bundle(
        root, dependencies={"https://example.org/dep": dependency, "https://example.org/root": root}
    )
    assert bundle.nquads.count('<https://example.org/value> "root"') == 1
    assert set(bundle.imports) == {"https://example.org/dep"}


def test_imported_ontology_cannot_replace_primary_bundle_identity():
    from knowledge_docs.ontology import OntologyManager

    manager = OntologyManager()
    root = "<urn:z-root> a <http://www.w3.org/2002/07/owl#Ontology>; <http://www.w3.org/2002/07/owl#imports> <urn:a-dependency> ."
    dependency = '<urn:a-dependency> a <http://www.w3.org/2002/07/owl#Ontology>; <http://www.w3.org/2002/07/owl#versionInfo> "1" .'
    bundle = manager.import_bundle(root, dependencies={"urn:a-dependency": dependency})
    assert bundle.ontology_id == "urn:z-root"
