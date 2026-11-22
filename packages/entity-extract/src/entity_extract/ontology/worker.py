"""Private full-Core worker. Receives bounded local graphs, never file/URL inputs."""

import json
import re
import sys
from importlib.metadata import version


def _deny_external(event, args):
    if event in {
        "socket.connect",
        "socket.connect_ex",
        "socket.getaddrinfo",
        "socket.bind",
        "subprocess.Popen",
        "os.system",
    }:
        raise PermissionError("External I/O is disabled in the SHACL Core worker")


def parse_local(text, syntax):
    from rdflib import Dataset, Graph

    from .manager import _jsonld_preflight

    formats = {
        "ttl": "turtle",
        "n3": "turtle",
        "ntriples": "nt",
        "nquads": "nquads",
        "nq": "nquads",
        "rdfxml": "xml",
        "rdf/xml": "xml",
        "jsonld": "json-ld",
    }
    syntax = formats.get(syntax.lower(), syntax.lower())
    if syntax not in {"turtle", "nt", "nquads", "trig", "xml", "json-ld"}:
        raise ValueError("Unsupported local RDF syntax")
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", text, re.I):
        raise ValueError("RDF XML DTDs and external entities are disabled")
    if syntax == "json-ld":
        _jsonld_preflight(json.loads(text))
    if syntax in {"nquads", "trig"}:
        dataset = Dataset(default_union=True)
        dataset.parse(data=text, format=syntax)
        graph = Graph()
        for triple in dataset.triples((None, None, None)):
            graph.add(triple)
        return graph
    return Graph().parse(data=text, format=syntax)


def run(request):
    import rdflib
    from pyshacl import validate
    from rdflib import RDF, Graph, Namespace

    from .engine import ENGINE_OPTIONS, POLICY, PROFILE
    from .rdf_terms import rdf11_strings

    rdflib.NORMALIZE_LITERALS = False

    data = rdf11_strings(parse_local(request["data"], request["syntax"]))
    shapes = rdf11_strings(parse_local(request["shapes"], request["syntax"]))
    ont = (
        rdf11_strings(parse_local(request["ontology"], request["syntax"]))
        if request["ontology"]
        else None
    )
    if sum(len(g) for g in (data, shapes, ont) if g is not None) > request["max_triples"]:
        raise ValueError("SHACL combined triple budget exceeded")
    sh = Namespace("http://www.w3.org/ns/shacl#")
    # This is an execution policy, not a partial constraint evaluator.
    forbidden = {
        sh.sparql,
        sh.select,
        sh.ask,
        sh.construct,
        sh.rule,
        sh.js,
        sh.jsFunctionName,
        sh.jsLibrary,
        sh.target,
        sh.validator,
        sh.nodeValidator,
        sh.propertyValidator,
    }
    if any(p in forbidden for _, p, _ in shapes):
        raise ValueError("Core profile excludes SPARQL, JS and executable extensions")
    if any(
        str(o).startswith(str(sh))
        and str(o).endswith(("SPARQLConstraint", "JSConstraint", "SPARQLTarget", "JSValidator"))
        for _, _, o in shapes
    ):
        raise ValueError("Core profile excludes executable extensions")
    conforms, graph, _ = validate(
        data, shacl_graph=shapes, ont_graph=ont, abort_on_first=False, **ENGINE_OPTIONS
    )
    if not isinstance(graph, Graph):
        raise ValueError("SHACL engine could not complete validation")
    violations = []
    for node in graph.subjects(RDF.type, sh.ValidationResult):

        def term(name, node=node):
            value = graph.value(node, sh[name])
            return value.n3() if value is not None else None

        messages = [str(v) for v in graph.objects(node, sh.resultMessage)]
        violations.append(
            {
                "focus_node": term("focusNode") or "",
                "path": term("resultPath"),
                "value": term("value"),
                "source_shape": term("sourceShape") or "",
                "constraint": term("sourceConstraintComponent") or "",
                "message": "\n".join(sorted(messages)),
                "severity": str(graph.value(node, sh.resultSeverity) or sh.Violation),
            }
        )
    return {
        "conforms": bool(conforms),
        "violations": violations,
        "unsupported": [],
        "profile": PROFILE,
        "engine": "pyshacl",
        "engine_version": version("pyshacl"),
        "report_graph": graph.serialize(format="turtle"),
        "policy": POLICY,
    }


if __name__ == "__main__":
    sys.addaudithook(_deny_external)
    try:
        result = run(json.load(sys.stdin))
        sys.stdout.write(json.dumps(result))
    except Exception as error:
        sys.stdout.write(
            json.dumps(
                {
                    "error": f"Full SHACL Core validation failed: {type(error).__name__}: {str(error)[:1000]}"
                }
            )
        )
        sys.exit(1)
