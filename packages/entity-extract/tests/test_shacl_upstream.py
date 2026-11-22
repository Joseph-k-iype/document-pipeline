"""Pinned W3C expectations, exercised through OntologyManager.validate."""

import hashlib
import json
from collections import Counter
from pathlib import Path

import pytest
from entity_extract.ontology import OntologyManager

FIXTURES = Path(__file__).parent / "fixtures/shacl-core"


@pytest.mark.parametrize("name", sorted(p.name for p in FIXTURES.glob("*.ttl")))
def test_pinned_w3c_core_case(name):
    from rdflib import XSD, BNode, Graph, Literal, Namespace

    sources = json.loads((FIXTURES / "sources.json").read_text())
    record = next(r for r in sources["files"] if r["file"] == name)
    body = (FIXTURES / name).read_bytes()
    assert hashlib.sha256(body).hexdigest() == record["sha256"]
    graph = Graph().parse(data=body, format="turtle", publicID=record["source"])
    sh = Namespace("http://www.w3.org/ns/shacl#")
    mf = Namespace("http://www.w3.org/2001/sw/DataAccess/tests/test-manifest#")
    expected = next(graph.objects(None, mf.result))
    text = graph.serialize(format="nt")
    actual = OntologyManager().validate(text, text, syntax="nt")
    assert actual.conforms == bool(graph.value(expected, sh.conforms))

    def focus(value):
        # RDF 1.1 plain strings and explicit xsd:string are the same term.
        if isinstance(value, Literal) and value.datatype is None and value.language is None:
            value = Literal(str(value), datatype=XSD.string, normalize=False)
        return "blank" if isinstance(value, BNode) else value.n3()

    expected_results = Counter(
        (focus(graph.value(r, sh.focusNode)), graph.value(r, sh.sourceConstraintComponent).n3())
        for r in graph.objects(expected, sh.result)
    )
    # W3C mf:result describes top-level sh:result nodes. Full engine reports may
    # additionally retain nested sh:detail results; those are not extra root results.
    report_graph = Graph().parse(data=actual.report_graph, format="turtle")
    report_root = next(report_graph.subjects(sh.conforms, None))
    actual_results = Counter(
        (
            focus(report_graph.value(r, sh.focusNode)),
            report_graph.value(r, sh.sourceConstraintComponent).n3(),
        )
        for r in report_graph.objects(report_root, sh.result)
    )
    assert actual_results == expected_results
