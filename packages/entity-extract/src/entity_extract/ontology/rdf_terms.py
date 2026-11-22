"""RDF 1.1 string identity without normalizing any literal lexical form."""


def rdf11_strings(graph):
    """Make implicit xsd:string explicit on this owned graph.

    RDF 1.1 §3.3 defines plain strings as syntax for xsd:string. Numeric and
    other datatype lexemes, including distinct '01' and '1', remain untouched.
    """
    from rdflib import XSD, Literal

    for subject, predicate, value in list(graph):
        if isinstance(value, Literal) and value.datatype is None and value.language is None:
            graph.remove((subject, predicate, value))
            graph.add(
                (subject, predicate, Literal(str(value), datatype=XSD.string, normalize=False))
            )
    return graph


def local_graph(text, syntax="turtle"):
    import hashlib
    import time

    import pyoxigraph as ox
    from rdflib import BNode, Graph, Literal, URIRef

    from .manager import OntologyManager

    # Native parsing preserves datatype lexemes; RDFLib's default reader would
    # rewrite e.g. "01"^^xsd:integer before the engine ever sees the shape.
    graph = Graph()
    blank_scope = hashlib.sha256((syntax + "\0" + text).encode()).hexdigest()

    def term(value):
        if isinstance(value, ox.NamedNode):
            return URIRef(value.value)
        if isinstance(value, ox.BlankNode):
            return BNode("source_" + blank_scope + "_" + value.value)
        return Literal(
            value.value,
            lang=value.language,
            datatype=None if value.language else URIRef(value.datatype.value),
            normalize=False,
        )

    for quad in OntologyManager()._parse(text, syntax, time.monotonic()):
        graph.add((term(quad.subject), term(quad.predicate), term(quad.object)))
    return graph
