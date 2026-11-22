"""Full Core behavior is observed through the public ontology API."""

import pytest
from entity_extract.ontology import OntologyManager

PREFIX = """
@prefix ex: <urn:example:> .
@prefix sh: <http://www.w3.org/ns/shacl#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
"""


def test_full_core_accepts_nested_logical_and_sequence_paths():
    data = PREFIX + 'ex:Alice ex:employer ex:Acme . ex:Acme ex:name "Acme" .'
    shapes = (
        PREFIX
        + """
ex:PersonShape a sh:NodeShape ; sh:targetNode ex:Alice ;
 sh:or ( [ sh:property [ sh:path (ex:employer ex:name) ; sh:hasValue "Acme" ] ]
         [ sh:class ex:Robot ] ) .
"""
    )
    report = OntologyManager().validate(data, shapes)
    assert report.conforms
    assert not report.unsupported
    assert report.profile == "pyshacl-core-v1"


def test_full_core_reports_numeric_range_and_preserves_rdf_report():
    report = OntologyManager().validate(
        PREFIX + "ex:Alice ex:age 17 .",
        PREFIX
        + """ex:S a sh:NodeShape ; sh:targetNode ex:Alice ;
sh:property [ sh:path ex:age ; sh:minInclusive 18 ] .""",
    )
    assert not report.conforms and not report.unsupported
    assert len(report.violations) == 1
    assert report.violations[0].constraint.endswith("MinInclusiveConstraintComponent>")
    assert "ValidationReport" in report.report_graph
    assert report.engine == "pyshacl" and report.engine_version


def test_full_core_preserves_complex_result_path_in_rdf():
    report = OntologyManager().validate(
        PREFIX + 'ex:Alice ex:employer ex:Acme . ex:Acme ex:name "wrong" .',
        PREFIX
        + """ex:S a sh:NodeShape ; sh:targetNode ex:Alice ;
sh:property [ sh:path (ex:employer ex:name) ; sh:hasValue "Acme" ] .""",
    )
    assert not report.conforms
    from rdflib import Graph, Namespace
    from rdflib.collection import Collection

    graph = Graph().parse(data=report.report_graph, format="turtle")
    sh = Namespace("http://www.w3.org/ns/shacl#")
    path = next(graph.objects(None, sh.resultPath))
    assert [str(term) for term in Collection(graph, path)] == [
        "urn:example:employer",
        "urn:example:name",
    ]


@pytest.mark.parametrize("feature", ['sh:sparql [ sh:select "SELECT * WHERE {}" ]', "sh:rule []"])
def test_core_profile_rejects_executable_extensions(feature):
    from entity_extract.errors import ValidationFailure

    with pytest.raises(ValidationFailure, match="Core|extension|SPARQL"):
        OntologyManager().validate(PREFIX + "ex:A a ex:Person .", PREFIX + "ex:S " + feature + " .")


def test_invalid_shape_is_an_execution_failure_not_a_conforming_report():
    from entity_extract.errors import ValidationFailure

    with pytest.raises(ValidationFailure, match="Core|shape"):
        OntologyManager().validate(
            PREFIX + "ex:A a ex:Person .",
            PREFIX
            + 'ex:S a sh:NodeShape ; sh:targetNode ex:A ; sh:property [ sh:path "not-an-IRI" ] .',
        )


def test_core_worker_has_a_hard_deadline():
    from entity_extract.errors import DeadlineExceededError

    with pytest.raises(DeadlineExceededError):
        OntologyManager(max_seconds=0.001).validate("", "")


def test_core_input_budget_is_enforced_before_execution():
    from entity_extract.errors import ResourceLimitError

    with pytest.raises(ResourceLimitError):
        OntologyManager(max_input_bytes=8).validate(PREFIX, PREFIX)


def test_core_uses_rdf11_identity_for_plain_and_typed_strings():
    report = OntologyManager().validate(
        PREFIX + 'ex:A ex:p "x" .',
        PREFIX
        + 'ex:S sh:targetNode ex:A ; sh:property [ sh:path ex:p ; sh:hasValue "x"^^xsd:string ] .',
    )
    assert report.conforms
