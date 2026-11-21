import os

import pytest

pytestmark = pytest.mark.integration


def test_jena_full_core_adapter_handles_logical_constraints_and_named_graph_union():
    executable = os.getenv("KDOCS_JENA")
    if not executable:
        pytest.skip("Set KDOCS_JENA to the installed Apache Jena shacl executable")
    from knowledge_docs.ontology.validators import JenaValidator

    validator = JenaValidator(executable)
    shapes = """@prefix sh:<http://www.w3.org/ns/shacl#> . @prefix xsd:<http://www.w3.org/2001/XMLSchema#> . <urn:Shape> a sh:NodeShape; sh:targetNode <urn:a>; sh:property [sh:path <urn:p>; sh:or ([sh:datatype xsd:string] [sh:datatype xsd:integer]); sh:maxCount 1] ."""
    assert validator.validate('<urn:a> <urn:p> "one" .', shapes).conforms
    # Constraints span documents/named graphs and see the intended instance union.
    from knowledge_docs.ontology import OntologyManager

    shape_nq = OntologyManager().import_bundle(shapes).nquads
    report = validator.validate(
        '<urn:a> <urn:p> "one" <urn:doc1> .\n<urn:a> <urn:p> "two" <urn:doc2> .',
        shape_nq,
        syntax="nquads",
    )
    assert not report.conforms
    assert report.violations
    assert report.profile == "jena-shacl-core-v1"
