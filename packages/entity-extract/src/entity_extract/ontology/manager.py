"""Offline RDF import and extraction context using Maplib, never remote loaders."""

import json
import re
import time
from collections import defaultdict
from typing import Any

from ..errors import (
    CapabilityUnavailableError,
    DeadlineExceededError,
    InputValidationError,
    ResourceLimitError,
    SecurityPolicyError,
    UnsupportedFormatError,
)
from ..identity import digest, identifier
from .models import (
    DependencyArtifact,
    ExtractionProfile,
    ExtractionScope,
    OntologyBundle,
    OntologyDiagnostic,
    OntologyDiff,
    OntologyTerm,
    PropertyCandidate,
)

RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
RDFS = "http://www.w3.org/2000/01/rdf-schema#"
OWL = "http://www.w3.org/2002/07/owl#"
SKOS = "http://www.w3.org/2004/02/skos/core#"
SH = "http://www.w3.org/ns/shacl#"


def _backend():
    try:
        import pyoxigraph as ox
        from maplib import Model
    except ImportError as exc:
        raise CapabilityUnavailableError(
            "Install entity-extract[ontology] to use Maplib ontology support", stage="ontology"
        ) from exc
    return ox, Model


def _jsonld_preflight(value: Any, *, in_context: bool = False) -> None:
    if isinstance(value, list):
        for item in value:
            _jsonld_preflight(item, in_context=in_context)
    elif isinstance(value, dict):
        for key, item in value.items():
            if key == "@import":
                raise SecurityPolicyError("JSON-LD context imports are disabled", stage="ontology")
            _jsonld_preflight(item, in_context=(key == "@context"))
    elif in_context and isinstance(value, str):
        raise SecurityPolicyError("Remote JSON-LD contexts are disabled", stage="ontology")


class OntologyManager:
    """Local RDF 1.1 with byte, triple, import-depth and cooperative time budgets.

    Every input is parsed as text. URLs are identifiers, never load instructions.
    Time limits are checked around native operations, not a hard process kill.
    """

    def __init__(
        self,
        *,
        max_input_bytes: int = 8 * 1024 * 1024,
        max_triples: int = 100_000,
        max_seconds: float = 30,
        max_import_depth: int = 8,
    ):
        if min(max_input_bytes, max_triples, max_seconds) <= 0 or max_import_depth < 0:
            raise ValueError("Ontology resource limits must be positive")
        self.max_input_bytes = max_input_bytes
        self.max_triples = max_triples
        self.max_seconds = max_seconds
        self.max_import_depth = max_import_depth

    def _deadline(self, start: float) -> None:
        if time.monotonic() - start > self.max_seconds:
            raise DeadlineExceededError("Ontology time budget exceeded", stage="ontology")

    def _parse(self, content: str, syntax: str, start: float):
        if not isinstance(content, str):
            raise InputValidationError("RDF input must be text", stage="ontology")
        if len(content.encode("utf-8")) > self.max_input_bytes:
            raise ResourceLimitError("Ontology input byte budget exceeded", stage="ontology")
        syntax = syntax.lower()
        aliases = {
            "ttl": "turtle",
            "nt": "ntriples",
            "nq": "nquads",
            "jsonld": "json-ld",
            "rdfxml": "rdf/xml",
            "xml": "rdf/xml",
        }
        syntax = aliases.get(syntax, syntax)
        if syntax == "n3":
            # Turtle parser is deliberately the only accepted N3 subset.
            syntax = "turtle"
        if syntax == "json-ld":
            try:
                _jsonld_preflight(json.loads(content))
            except (ValueError, RecursionError) as exc:
                raise InputValidationError(
                    "Invalid or over-nested JSON-LD", stage="ontology"
                ) from exc
        if syntax == "rdf/xml" and re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", content, re.I):
            raise SecurityPolicyError("XML DTDs and entities are disabled", stage="ontology")
        ox, _ = _backend()
        formats = {
            "turtle": ox.RdfFormat.TURTLE,
            "ntriples": ox.RdfFormat.N_TRIPLES,
            "nquads": ox.RdfFormat.N_QUADS,
            "trig": ox.RdfFormat.TRIG,
            "rdf/xml": ox.RdfFormat.RDF_XML,
            "json-ld": ox.RdfFormat.JSON_LD,
        }
        if syntax not in formats:
            raise UnsupportedFormatError("Unsupported RDF syntax", stage="ontology")
        quads = []
        blank_ids: dict[str, str] = {}

        def localize(term):
            if isinstance(term, ox.BlankNode):
                if term.value not in blank_ids:
                    blank_ids[term.value] = f"local{len(blank_ids)}"
                return ox.BlankNode(blank_ids[term.value])
            return term

        try:
            for quad in ox.parse(input=content, format=formats[syntax], rename_blank_nodes=False):
                quads.append(
                    ox.Quad(
                        localize(quad.subject),
                        quad.predicate,
                        localize(quad.object),
                        localize(quad.graph_name),
                    )
                )
                if len(quads) > self.max_triples:
                    raise ResourceLimitError("Ontology triple budget exceeded", stage="ontology")
                self._deadline(start)
        except (SyntaxError, ValueError, OSError) as exc:
            raise InputValidationError(
                "Invalid RDF syntax (N3 accepts Turtle only)", stage="ontology"
            ) from exc
        self._deadline(start)
        return quads

    def _load_model(self, nquads: str, start: float):
        _, Model = _backend()
        from maplib import MaplibException

        model = Model()
        try:
            if nquads.strip():
                model.reads(nquads, format="nquads", checked=True, strict=True, parallel=False)
        except MaplibException as exc:
            raise InputValidationError(
                "Maplib rejected RDF data or literal lexical form", stage="ontology"
            ) from exc
        self._deadline(start)
        return model

    def import_bundle(
        self,
        content: str,
        syntax: str = "turtle",
        name: str = "Ontology",
        dependencies: dict[str, str] | None = None,
    ) -> OntologyBundle:
        start = time.monotonic()
        ox, _ = _backend()
        supplied = dependencies or {}
        parsed = self._parse(content, syntax, start)
        imports: dict[str, str] = {}
        artifacts = []
        all_quads = [(digest(content), parsed)]
        # A cyclic import of the already registered root is not a second RDF
        # document: reparsing it would manufacture duplicate blank-node graphs.
        visited: set[str] = {
            quad.subject.value
            for quad in parsed
            if isinstance(quad.subject, ox.NamedNode)
            and quad.predicate.value == RDF + "type"
            and quad.object == ox.NamedNode(OWL + "Ontology")
        }
        pending = [(parsed, 0)]
        total_bytes = len(content.encode("utf-8"))
        total_triples = len(parsed)
        while pending:
            quads, depth = pending.pop()
            for quad in quads:
                if quad.predicate.value != OWL + "imports":
                    continue
                if not isinstance(quad.object, ox.NamedNode):
                    raise SecurityPolicyError(
                        "Ontology imports require full IRIs", stage="ontology"
                    )
                uri = quad.object.value
                if uri in visited:
                    continue
                if uri not in supplied:
                    raise SecurityPolicyError(
                        "Ontology import was not supplied locally", stage="ontology"
                    )
                if depth >= self.max_import_depth:
                    raise ResourceLimitError(
                        "Ontology import depth budget exceeded", stage="ontology"
                    )
                dependency = supplied[uri]
                total_bytes += len(dependency.encode("utf-8"))
                if total_bytes > self.max_input_bytes:
                    raise ResourceLimitError(
                        "Combined ontology byte budget exceeded", stage="ontology"
                    )
                dep_quads = self._parse(dependency, "turtle", start)
                total_triples += len(dep_quads)
                if total_triples > self.max_triples:
                    raise ResourceLimitError(
                        "Combined ontology triple budget exceeded", stage="ontology"
                    )
                if not any(
                    q.subject == ox.NamedNode(uri)
                    and q.predicate.value in {OWL + "versionIRI", OWL + "versionInfo"}
                    for q in dep_quads
                ):
                    raise SecurityPolicyError(
                        "Supplied dependency lacks explicit ontology version", stage="ontology"
                    )
                version = digest(dependency)
                visited.add(uri)
                imports[uri] = version
                artifacts.append(
                    DependencyArtifact(uri=uri, version_id=version, content=dependency)
                )
                all_quads.append((version, dep_quads))
                pending.append((dep_quads, depth + 1))
        version_id = identifier("ontology_version", syntax.lower(), content, imports)
        scope = digest(version_id)[:24]
        isolated = []
        for index, (source_hash, quads) in enumerate(all_quads):

            def isolate(term, index=index, source_hash=source_hash):
                if isinstance(term, ox.BlankNode):
                    return ox.BlankNode(f"b{scope}_{index}_{digest(source_hash + term.value)[:20]}")
                return term

            for quad in quads:
                graph = quad.graph_name
                isolated.append(
                    ox.Quad(
                        isolate(quad.subject), quad.predicate, isolate(quad.object), isolate(graph)
                    )
                )
        nquads = "\n".join(sorted({str(q) + " ." for q in isolated}))
        self._load_model(nquads, start)
        index = self._index(isolated)
        terms = self._terms(index, ox)
        # Bundle identity belongs to the uploaded root, never a lexicographically
        # earlier imported ontology shared by otherwise distinct FIBO modules.
        ontology_nodes = sorted(
            {
                quad.subject.value
                for quad in parsed
                if isinstance(quad.subject, ox.NamedNode)
                and quad.predicate.value == RDF + "type"
                and quad.object == ox.NamedNode(OWL + "Ontology")
            }
        )
        diagnostics = [
            OntologyDiagnostic(
                code="asserted_rdf_only",
                message="Only asserted class/property relations are compiled; no OWL inference.",
            )
        ]
        if syntax.lower() == "n3":
            diagnostics.append(
                OntologyDiagnostic(
                    code="n3_turtle_subset",
                    message="Only the Turtle-compatible N3 subset is accepted; no rules or formulas.",
                )
            )
        return OntologyBundle(
            ontology_id=ontology_nodes[0] if ontology_nodes else identifier("ontology", name),
            version_id=version_id,
            name=name,
            syntax=syntax.lower(),
            content=content,
            terms=terms,
            diagnostics=diagnostics,
            imports=imports,
            dependencies=sorted(artifacts, key=lambda a: a.uri),
            nquads=nquads,
            blank_node_scope=scope,
        )

    @staticmethod
    def _index(quads):
        index: dict[Any, dict[str, list[Any]]] = defaultdict(lambda: defaultdict(list))
        for quad in quads:
            values = index[quad.subject][quad.predicate.value]
            if quad.object not in values:
                values.append(quad.object)
        return index

    @staticmethod
    def _terms(index, ox):
        kinds = {
            OWL + "Class": "class",
            RDFS + "Class": "class",
            OWL + "ObjectProperty": "object_property",
            OWL + "DatatypeProperty": "datatype_property",
            OWL + "AnnotationProperty": "annotation_property",
            RDF + "Property": "property",
        }
        terms = []
        for subject, predicates in index.items():
            if not isinstance(subject, ox.NamedNode):
                continue
            typed = [
                kinds[t.value]
                for t in predicates.get(RDF + "type", [])
                if isinstance(t, ox.NamedNode) and t.value in kinds
            ]
            if not typed:
                continue
            labels = sorted(
                predicates.get(RDFS + "label", [])
                + predicates.get(SKOS + "prefLabel", [])
                + predicates.get(SKOS + "altLabel", [])
                + predicates.get(SKOS + "hiddenLabel", []),
                key=str,
            )
            definitions = sorted(
                predicates.get(SKOS + "definition", []) + predicates.get(RDFS + "comment", []),
                key=str,
            )

            def iris(predicate, predicates=predicates):
                return sorted(
                    {v.value for v in predicates.get(predicate, []) if isinstance(v, ox.NamedNode)}
                )

            terms.append(
                OntologyTerm(
                    uri=subject.value,
                    label=labels[0].value if labels else re.split(r"[/#:]", subject.value)[-1],
                    labels=[str(label) for label in labels],
                    kind=sorted(typed)[0],
                    definition=definitions[0].value if definitions else "",
                    definitions=[str(value) for value in definitions],
                    parents=iris(RDFS + "subClassOf") + iris(RDFS + "subPropertyOf"),
                    domain=iris(RDFS + "domain"),
                    range=iris(RDFS + "range"),
                )
            )
        return sorted(terms, key=lambda term: term.uri)

    def query(self, bundle: OntologyBundle, sparql: str):
        """Read-only local SELECT/ASK; SERVICE/FROM and updates are disabled."""
        if re.search(
            r"\b(?:SERVICE|FROM|LOAD|INSERT|DELETE|CLEAR|DROP|CREATE|MOVE|COPY|ADD)\b", sparql, re.I
        ):
            raise SecurityPolicyError("Only local read-only SPARQL is allowed", stage="ontology")
        if not re.match(
            r"\s*(?:(?:PREFIX\s+[^\s]+\s+<[^>]*>|BASE\s+<[^>]*>)\s*)*(SELECT|ASK)\b", sparql, re.I
        ):
            raise InputValidationError("Only SELECT and ASK are supported", stage="ontology")
        start = time.monotonic()
        model = self._load_model(bundle.nquads, start)
        result = model.query(sparql)
        self._deadline(start)
        return result

    def validate_scope(
        self, bundle: OntologyBundle, scope: ExtractionScope | None = None
    ) -> ExtractionScope:
        canonical = (
            ExtractionScope()
            if scope is None
            else ExtractionScope.model_validate(
                scope.model_dump() if isinstance(scope, ExtractionScope) else scope
            )
        )
        valid_classes = {term.uri for term in bundle.terms if term.kind == "class"}
        if canonical.class_uris is not None and not set(canonical.class_uris) <= valid_classes:
            raise InputValidationError(
                "Extraction scope contains unknown or non-class IRIs for the pinned ontology version",
                stage="ontology",
            )
        return canonical

    def compile_profile(
        self, bundle: OntologyBundle, *, scope: ExtractionScope | None = None
    ) -> ExtractionProfile:
        scope = self.validate_scope(bundle, scope)
        selected = set(scope.class_uris) if scope.class_uris is not None else None
        return ExtractionProfile(
            ontology_version_id=bundle.version_id,
            valid_uris=sorted(
                t.uri
                for t in bundle.terms
                if selected is None or t.kind != "class" or t.uri in selected
            ),
            classes=[
                t
                for t in bundle.terms
                if t.kind == "class" and (selected is None or t.uri in selected)
            ],
            properties=[
                PropertyCandidate(uri=t.uri, label=t.label, domain=t.domain, range=t.range)
                for t in bundle.terms
                if t.kind.endswith("property")
            ],
            diagnostics=bundle.diagnostics,
        )

    def context(
        self,
        bundle: OntologyBundle,
        query: str,
        limit: int = 12,
        *,
        scope: ExtractionScope | None = None,
    ) -> list[OntologyTerm]:
        scope = self.validate_scope(bundle, scope)
        if limit < 0:
            raise ValueError("Context limit cannot be negative")
        words = set(re.findall(r"\w+", query.casefold()))
        selected = set(scope.class_uris) if scope.class_uris is not None else None
        terms = [
            t for t in bundle.terms if selected is None or t.kind != "class" or t.uri in selected
        ]
        lookup = {t.uri: t for t in terms}

        def scope_rank(term):
            if selected is None:
                return 0
            if term.kind == "class":
                return 0
            if selected.intersection(term.domain + term.range):
                return 0
            return 1

        ranked = sorted(
            terms,
            key=lambda t: (
                scope_rank(t),
                -len(
                    words & set(re.findall(r"\w+", f"{t.label} {t.definition} {t.uri}".casefold()))
                ),
                t.uri,
            ),
        )
        result: list[OntologyTerm] = []
        seen = set()

        def add(term):
            if term.uri in seen or len(result) >= limit:
                return
            seen.add(term.uri)
            result.append(term)
            for parent in sorted(term.parents):
                if parent in lookup:
                    add(lookup[parent])

        for term in ranked:
            add(term)
        return result

    def diff(self, old: OntologyBundle, new: OntologyBundle) -> OntologyDiff:
        """RDF quad delta with blank IDs normalized by source-local encounter order.

        Blank node graph isomorphism is not inferred; unstable labels are reported.
        """

        def normalized(bundle):
            quads = self._parse(bundle.content, bundle.syntax, time.monotonic())
            values = {str(q) for q in quads}
            for dep in bundle.dependencies:
                values |= {str(q) for q in self._parse(dep.content, dep.syntax, time.monotonic())}
            return values

        left, right = normalized(old), normalized(new)
        return OntologyDiff(
            added=sorted(right - left),
            removed=sorted(left - right),
            diagnostics=[
                "Blank nodes use source-local encounter order; graph isomorphism is not inferred."
            ],
        )

    def validate(self, data: str, shapes: str, syntax: str = "turtle"):
        from .validation import validate_subset

        start = time.monotonic()
        if len(data.encode("utf-8")) + len(shapes.encode("utf-8")) > self.max_input_bytes:
            raise ResourceLimitError("Validation combined byte budget exceeded", stage="ontology")
        data_quads = self._parse(data, syntax, start)
        shape_quads = self._parse(shapes, syntax, start)
        if len(data_quads) + len(shape_quads) > self.max_triples:
            raise ResourceLimitError("Validation combined triple budget exceeded", stage="ontology")
        self._load_model("\n".join(str(q) + " ." for q in shape_quads), start)
        report = validate_subset(data_quads, shape_quads, self._deadline, start)
        if report.conforms:
            self._load_model("\n".join(str(q) + " ." for q in data_quads), start)
        self._deadline(start)
        return report
