"""Pinned vocabulary retrieval with native prompt accounting and explicit omissions.

The full exact scope stays in operational identity, outside the serialized prompt.
A retrieved neighborhood is asserted RDF context, never inferred class eligibility.
"""

import json
import re
from typing import Protocol

from pydantic import AliasChoices, Field

from ..errors import InputValidationError, ResourceLimitError
from ..identity import digest
from .models import ExtractionScope, OntologyBundle, OntologyContract, OntologyTerm


class ContextBudget(OntologyContract):
    max_codepoints: int = Field(default=24000, gt=0)
    max_utf8_bytes: int = Field(default=96000, gt=0)
    max_terms: int = Field(default=40, ge=0, le=2000)
    max_candidates: int = Field(default=200, ge=1, le=2000)
    source: str = ""
    schema_text: str = Field(default="", validation_alias=AliasChoices("schema", "schema_text"))
    prefix: str = ""
    response_reserve_codepoints: int = Field(default=0, ge=0)
    response_reserve_utf8_bytes: int = Field(default=0, ge=0)


class TermCandidates(OntologyContract):
    ontology_version_id: str
    iris: list[str]
    complete: bool = True
    total: int | None = None
    guidance_iris: list[str] = Field(default_factory=list)


class ContextCandidate(OntologyContract):
    uri: str
    reason: str


class OntologyContextView(OntologyContract):
    ontology_version_id: str
    terms: list[OntologyTerm]
    retrieved_iris: list[str]
    guidance_iris: list[str] = Field(default_factory=list)
    neighborhood_iris: list[str]
    omitted_candidates: list[ContextCandidate]
    unresolved_candidates: list[ContextCandidate]
    scope_digest: str
    retrieval_revision: str
    representation_revision: str = "ontology-context-json-v1"
    representation: str
    used_codepoints: int
    used_utf8_bytes: int
    source_codepoints: int
    source_utf8_bytes: int
    complete: bool


class OntologyTermIndex(Protocol):
    revision: str

    def search(
        self, *, ontology_version_id: str, scope: ExtractionScope, query: str, limit: int
    ) -> TermCandidates: ...


def include_bound_terms(bundle, view, scope, budget):
    """Keep explicit domain definitions as guidance without widening output scope."""
    from ..structured.vocabulary import CLASS

    bindings = bundle.term_bindings or {}
    selected = set(scope.class_uris) if scope.class_uris is not None else None
    required = {
        uri
        for name, uri in bindings.get("classes", {}).items()
        if selected is None or CLASS + name in selected
    }
    required.update(bindings.get("predicates", {}).values())
    if not required:
        return view
    lookup = {term.uri: term for term in bundle.terms}
    if not required.issubset(lookup):
        raise InputValidationError("A bound domain term is absent from the pinned ontology")
    candidates = [lookup[uri] for uri in sorted(required)] + [
        t for t in view.terms if t.uri not in required
    ]
    terms: list[OntologyTerm] = []
    omitted = {
        item.uri: item.reason for item in view.omitted_candidates if item.uri not in required
    }
    for term in candidates:
        representation = json.dumps(
            [t.model_dump(mode="json") for t in terms + [term]],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        if (
            len(terms) >= budget.max_terms
            or len(representation) > budget.max_codepoints
            or len(representation.encode()) > budget.max_utf8_bytes
        ):
            if term.uri in required:
                raise ResourceLimitError(
                    "Bound domain definitions exceed the native context budget"
                )
            omitted[term.uri] = "binding_context_budget"
        else:
            terms.append(term)
    representation = json.dumps(
        [t.model_dump(mode="json") for t in terms], ensure_ascii=False, separators=(",", ":")
    )
    return OntologyContextView.model_validate(
        {
            **view.model_dump(),
            "terms": [t.model_dump() for t in terms],
            "retrieved_iris": [t.uri for t in terms],
            "omitted_candidates": [
                {"uri": uri, "reason": reason} for uri, reason in sorted(omitted.items())
            ],
            "representation": representation,
            "used_codepoints": len(representation),
            "used_utf8_bytes": len(representation.encode()),
            "complete": not omitted and not view.unresolved_candidates,
            "representation_revision": "ontology-context-bound-terms-v1",
        }
    )


def term_scope_classes(term: OntologyTerm) -> list[str]:
    """Exact class terms and asserted property endpoints for pre-limit filtering."""
    return [term.uri] if term.kind == "class" else sorted(set(term.domain + term.range))


def term_search_text(term: OntologyTerm) -> str:
    return " ".join([term.uri, term.label, term.definition, *term.labels, *term.definitions])


class LocalOntologyTermIndex:
    """Offline baseline across every term; Unicode words, no tokenizer dependency."""

    revision = "local-unicode-overlap-v1"

    def __init__(self, bundle: OntologyBundle, *, include_unmatched=False):
        self.bundle = bundle
        self.include_unmatched = include_unmatched
        self.revision = "local-unicode-overlap-v2" + (
            "-vocabulary-fallback" if include_unmatched else ""
        )

    def search(self, *, ontology_version_id, scope, query, limit):
        if ontology_version_id != self.bundle.version_id:
            raise InputValidationError("Ontology retrieval version mismatch", stage="ontology")
        selected = set(scope.class_uris) if scope.class_uris is not None else None
        words = set(re.findall(r"\w+", query.casefold()))
        ranked = []
        for term in self.bundle.terms:
            if selected is not None and not selected.intersection(term_scope_classes(term)):
                continue
            score = len(words.intersection(re.findall(r"\w+", term_search_text(term).casefold())))
            # Deterministic bounded fallback keeps small vocabularies usable
            # when surface names do not literally match class labels. Zero
            # overlap is vocabulary guidance, never evidence of a class fact.
            if score or self.include_unmatched:
                ranked.append((-score, term.uri))
        ranked.sort()
        return TermCandidates(
            ontology_version_id=ontology_version_id,
            iris=[uri for _, uri in ranked[:limit]],
            guidance_iris=[uri for score, uri in ranked[:limit] if score == 0],
            total=len(ranked),
            complete=len(ranked) <= limit,
        )


class OntologyContextRetriever:
    def __init__(self, bundle: OntologyBundle, *, index: OntologyTermIndex | None = None):
        self.bundle = bundle
        self.index = index or LocalOntologyTermIndex(bundle)

    @property
    def revision(self):
        """Declare the complete built-in retrieval behavior and pinned index data."""
        revision = getattr(self.index, "revision", None)
        return (
            digest(
                {
                    "algorithm": "bounded-rdf-neighborhood-v1",
                    "index": revision,
                    "rdf": digest(self.bundle.nquads),
                }
            )
            if revision is not None
            else None
        )

    def retrieve(self, *, ontology_version_id, scope, query, budget) -> OntologyContextView:
        from .manager import OntologyManager

        if ontology_version_id != self.bundle.version_id:
            raise InputValidationError("Ontology retrieval version mismatch", stage="ontology")
        scope = OntologyManager().validate_scope(self.bundle, scope)
        budget = ContextBudget.model_validate(budget)
        selected = set(scope.class_uris) if scope.class_uris is not None else None
        lookup = {term.uri: term for term in self.bundle.terms}
        candidates = self.index.search(
            ontology_version_id=ontology_version_id,
            scope=scope,
            query=query,
            limit=budget.max_candidates,
        )
        if candidates.ontology_version_id != ontology_version_id:
            raise InputValidationError(
                "Ontology projection returned a stale version", stage="ontology"
            )
        if len(candidates.iris) > budget.max_candidates:
            raise ResourceLimitError(
                "Ontology retriever exceeded candidate budget", stage="ontology"
            )
        omitted: dict[str, str] = {}
        unresolved: dict[str, str] = {}
        seeds = []

        def eligible(uri, *, endpoint=False):
            term = lookup.get(uri)
            if term is None:
                unresolved[uri] = "unknown_endpoint" if endpoint else "unknown_candidate"
                return False
            if term.kind == "class" and selected is not None and uri not in selected:
                unresolved[uri] = "class_outside_scope"
                return False
            if (
                selected is not None
                and term.kind != "class"
                and not selected.intersection(term_scope_classes(term))
            ):
                unresolved[uri] = "property_outside_scope"
                return False
            return True

        for uri in candidates.iris:
            if eligible(uri) and uri not in seeds:
                seeds.append(uri)
        # A user's explicit selection remains represented or explicitly omitted,
        # even if lexical retrieval has no evidence for some selected classes.
        seeds += sorted((selected or set()) - set(seeds))
        neighbors = set()
        seed_classes = {uri for uri in seeds if lookup[uri].kind == "class"}
        for uri in seeds:
            term = lookup[uri]
            neighbors.update(term.parents + term.domain + term.range)
        for term in self.bundle.terms:
            if term.kind.endswith("property") and seed_classes.intersection(
                term.domain + term.range
            ):
                neighbors.add(term.uri)
                neighbors.update(term.domain + term.range)
        neighborhood = [
            uri
            for uri in sorted(
                neighbors - set(seeds),
                key=lambda value: (
                    lookup.get(value) is None or lookup[value].kind == "class",
                    value,
                ),
            )
            if eligible(uri, endpoint=True)
        ]
        base = budget.source + budget.schema_text + budget.prefix
        base_points = len(base) + budget.response_reserve_codepoints
        base_bytes = len(base.encode("utf-8")) + budget.response_reserve_utf8_bytes

        def representation(terms):
            return json.dumps(
                [t.model_dump(mode="json") for t in terms],
                ensure_ascii=False,
                separators=(",", ":"),
            )

        if base_points + 2 > budget.max_codepoints or base_bytes + 2 > budget.max_utf8_bytes:
            raise ResourceLimitError(
                "Source, schema, prefix and response exceed native prompt budget", stage="ontology"
            )
        terms: list[OntologyTerm] = []
        for uri in seeds + neighborhood:
            if len(terms) >= budget.max_terms:
                omitted[uri] = "term_budget"
                continue
            trial = representation(terms + [lookup[uri]])
            if (
                base_points + len(trial) > budget.max_codepoints
                or base_bytes + len(trial.encode("utf-8")) > budget.max_utf8_bytes
            ):
                omitted[uri] = "native_context_budget"
                continue
            terms.append(lookup[uri])
        guidance = [term.uri for term in terms if term.uri in candidates.guidance_iris]
        for uri in guidance:
            unresolved[uri] = "vocabulary_guidance_without_query_overlap"
        if not any(term.kind == "class" for term in terms):
            unresolved[""] = "no_class_retrieved"
        if not candidates.complete:
            unresolved["*"] = "retrieval_candidate_limit"
        rendered = representation(terms)
        return OntologyContextView(
            ontology_version_id=ontology_version_id,
            terms=terms,
            retrieved_iris=[term.uri for term in terms],
            guidance_iris=guidance,
            neighborhood_iris=[term.uri for term in terms if term.uri in neighborhood],
            omitted_candidates=[
                ContextCandidate(uri=uri, reason=why) for uri, why in sorted(omitted.items())
            ],
            unresolved_candidates=[
                ContextCandidate(uri=uri, reason=why) for uri, why in sorted(unresolved.items())
            ],
            scope_digest=digest(
                {"ontology_version_id": ontology_version_id, "scope": scope.model_dump(mode="json")}
            ),
            retrieval_revision=self.index.revision,
            representation=rendered,
            used_codepoints=base_points + len(rendered),
            used_utf8_bytes=base_bytes + len(rendered.encode("utf-8")),
            source_codepoints=len(budget.source),
            source_utf8_bytes=len(budget.source.encode("utf-8")),
            complete=not omitted and not unresolved,
        )
