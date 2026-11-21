"""Local literal ontology mentions: lexical hints, never entities or assertions.

Matching scans original Unicode characters without tokenizers, normalization,
inference, external services, executable patterns, or cross-document resolution.
"""

import unicodedata
from collections import defaultdict
from typing import Literal

from pydantic import Field, ValidationError, model_validator

from ..contracts import Contract, DocumentArtifact
from ..errors import InputValidationError, ResourceLimitError, ValidationFailure
from ..identity import digest, identifier
from .manager import OWL, RDF, RDFS, SKOS, OntologyManager, _backend
from .models import ExtractionScope, OntologyBundle

MATCHER: Literal["ontology-char-trie-v1"] = "ontology-char-trie-v1"
MentionKind = Literal["class", "property", "instance", "skos_concept"]
_LABELS = {RDFS + "label", SKOS + "prefLabel", SKOS + "altLabel"}
_PROPERTY_TYPES = {
    RDF + "Property",
    OWL + "ObjectProperty",
    OWL + "DatatypeProperty",
    OWL + "AnnotationProperty",
}
_EXCLUDED_TYPES = {"header", "footer", "page_header", "page_footer", "code", "code_block"}


class OntologyMentionOptions(Contract):
    max_aliases: int = Field(default=20_000, ge=1, le=100_000)
    max_alias_codepoints: int = Field(default=512, ge=1, le=2048)
    max_lexicon_codepoints: int = Field(default=1_000_000, ge=1, le=4_000_000)
    max_lexicon_utf8_bytes: int = Field(default=4_000_000, ge=1, le=16_000_000)
    max_text_codepoints: int = Field(default=2_000_000, ge=1, le=8_000_000)
    max_text_utf8_bytes: int = Field(default=8_000_000, ge=1, le=32_000_000)
    max_matches: int = Field(default=10_000, ge=1, le=100_000)
    max_candidates_per_match: int = Field(default=32, ge=1, le=200)
    max_character_steps: int = Field(default=50_000_000, ge=1, le=100_000_000)
    include_skos_aliases: bool = True
    include_hidden_labels: bool = False
    include_skos_concepts: bool = False
    include_headers_footers: bool = False
    include_code: bool = False


class OntologyMentionCandidate(Contract):
    uri: str
    kind: MentionKind
    class_uris: list[str] = Field(default_factory=list)
    alias: str = Field(min_length=1)
    label_predicate: str
    language: str | None = None
    graph_name: str | None = None


class OntologyLexicalMention(Contract):
    id: str
    block_id: str
    start: int = Field(ge=0)
    end: int = Field(ge=1)
    quote: str = Field(min_length=1)
    surface: str = Field(min_length=1)
    evidence_refs: list[str] = Field(default_factory=list)
    candidates: list[OntologyMentionCandidate] = Field(min_length=1, max_length=200)
    ambiguous: bool
    resolution: Literal["unresolved"] = "unresolved"


class OntologyMentionDiagnostic(Contract):
    code: Literal[
        "alias_budget",
        "alias_length_budget",
        "lexicon_budget",
        "text_budget",
        "match_budget",
        "candidate_budget",
        "work_budget",
        "excluded_blocks",
    ]
    message: str = Field(max_length=200)
    count: int = Field(default=1, ge=1)


class OntologyMentionResult(Contract):
    id: str
    document_generation_id: str
    ontology_version_id: str
    extraction_scope: ExtractionScope
    matcher: Literal["ontology-char-trie-v1"] = MATCHER
    options_digest: str
    lexicon_digest: str
    unicode_version: str
    state: Literal["complete", "partial"]
    complete: bool
    mentions: list[OntologyLexicalMention]
    diagnostics: list[OntologyMentionDiagnostic]
    scanned_codepoints: int = Field(ge=0)
    scanned_utf8_bytes: int = Field(ge=0)

    @model_validator(mode="after")
    def coherent_completion(self):
        if self.complete != (self.state == "complete"):
            raise ValueError("Mention completion state is inconsistent")
        if self.complete and any(d.code != "excluded_blocks" for d in self.diagnostics):
            raise ValueError("Truncated mention recognition cannot claim completeness")
        if not self.complete and not any(d.code != "excluded_blocks" for d in self.diagnostics):
            raise ValueError("Partial mention recognition requires a resource diagnostic")
        return self


def _continues(char):
    return unicodedata.category(char)[0] in {"L", "N", "M"} or (
        unicodedata.category(char) == "Pc" or char in {"\u200c", "\u200d"}
    )


class OntologyMentionDetector:
    def __init__(self, ontology_manager: OntologyManager | None = None):
        self.ontologies = ontology_manager or OntologyManager()

    def _lexicon(self, ontology, scope, options, diagnose):
        if len(ontology.nquads.encode()) > self.ontologies.max_input_bytes:
            raise ResourceLimitError("Pinned ontology exceeds the local RDF byte budget")
        ox, _ = _backend()
        types, labels = defaultdict(set), []
        try:
            for count, quad in enumerate(
                ox.parse(input=ontology.nquads, format=ox.RdfFormat.N_QUADS), 1
            ):
                if count > self.ontologies.max_triples:
                    raise ResourceLimitError("Pinned ontology exceeds the local RDF triple budget")
                if not isinstance(quad.subject, ox.NamedNode):
                    continue
                if quad.predicate.value == RDF + "type" and isinstance(quad.object, ox.NamedNode):
                    types[quad.subject.value].add(quad.object.value)
                elif isinstance(quad.object, ox.Literal):
                    allowed = {RDFS + "label"}
                    if options.include_skos_aliases:
                        allowed |= _LABELS
                    if options.include_hidden_labels:
                        allowed.add(SKOS + "hiddenLabel")
                    if quad.predicate.value in allowed and quad.object.value:
                        labels.append(
                            (
                                quad.subject.value,
                                quad.predicate.value,
                                quad.object.value,
                                quad.object.language,
                                quad.graph_name.value
                                if isinstance(quad.graph_name, (ox.NamedNode, ox.BlankNode))
                                else None,
                            )
                        )
        except (SyntaxError, ValueError, OSError) as exc:
            raise InputValidationError("Pinned ontology has invalid RDF data") from exc
        declared = {
            uri for uri, values in types.items() if values & {OWL + "Class", RDFS + "Class"}
        }
        selected = set(scope.class_uris) if scope.class_uris is not None else declared
        if not selected <= declared:
            raise ValidationFailure("Pinned scope disagrees with asserted RDF class declarations")
        lexicon: dict[str, list[OntologyMentionCandidate]] = {}
        alias_count = points = size = 0
        # Sort by RDF lexical provenance, never parser iteration order.
        for uri, predicate, alias, language, graph in sorted(
            set(labels), key=lambda item: tuple(value or "" for value in item)
        ):
            kinds: list[tuple[MentionKind, list[str]]] = []
            if uri in selected:
                kinds.append(("class", []))
            if types[uri] & _PROPERTY_TYPES:
                kinds.append(("property", []))
            classes = sorted(types[uri] & selected)
            if classes:
                kinds.append(("instance", classes))
            if options.include_skos_concepts and SKOS + "Concept" in types[uri]:
                kinds.append(("skos_concept", []))
            for kind, class_uris in kinds:
                if len(alias) > options.max_alias_codepoints:
                    diagnose(
                        "alias_length_budget", "One or more labels exceed the alias length budget"
                    )
                    continue
                if alias_count >= options.max_aliases:
                    diagnose("alias_budget", "The lexical alias budget omitted further candidates")
                    # A prefix lexicon could turn an ambiguous surface into a
                    # false unique candidate; do not publish incomplete groups.
                    return {}
                if points + len(alias) > options.max_lexicon_codepoints or (
                    size + len(alias.encode()) > options.max_lexicon_utf8_bytes
                ):
                    diagnose(
                        "lexicon_budget",
                        "The lexical character or byte budget omitted further candidates",
                    )
                    return {}
                candidate = OntologyMentionCandidate(
                    uri=uri,
                    kind=kind,
                    class_uris=class_uris,
                    alias=alias,
                    label_predicate=predicate,
                    language=language,
                    graph_name=graph,
                )
                lexicon.setdefault(alias, []).append(candidate)
                alias_count += 1
                points += len(alias)
                size += len(alias.encode())
        return lexicon

    def detect(
        self,
        document: DocumentArtifact,
        ontology: OntologyBundle,
        *,
        scope: ExtractionScope | None = None,
        options: OntologyMentionOptions | None = None,
    ) -> OntologyMentionResult:
        scope = self.ontologies.validate_scope(ontology, scope)
        options = OntologyMentionOptions.model_validate(options or OntologyMentionOptions())
        if len({b.block_id for b in document.blocks}) != len(document.blocks):
            raise ValidationFailure("Mention recognition requires unique source block identities")
        diagnostics: dict[str, OntologyMentionDiagnostic] = {}

        def diagnose(code, message):
            previous = diagnostics.get(code)
            diagnostics[code] = OntologyMentionDiagnostic(
                code=code, message=message, count=(previous.count + 1) if previous else 1
            )

        lexicon = self._lexicon(ontology, scope, options, diagnose)
        trie: dict = {}
        for alias in sorted(lexicon):
            node = trie
            for char in alias:
                node = node.setdefault(char, {})
            node[None] = alias
        mentions: list[OntologyLexicalMention] = []
        points = size = steps = 0
        stopped = False
        for block in sorted(document.blocks, key=lambda item: (item.reading_order, item.block_id)):
            excluded = block.type in _EXCLUDED_TYPES
            if block.type in {"code", "code_block"} and options.include_code:
                excluded = False
            if (
                block.type in _EXCLUDED_TYPES - {"code", "code_block"}
                and options.include_headers_footers
            ):
                excluded = False
            if block.synthetic or excluded:
                diagnose(
                    "excluded_blocks", "Synthetic, header, footer, or code blocks were excluded"
                )
                continue
            text = block.text
            # Admit an entire original block before trie lookahead. Otherwise a
            # match starting inside the budget could read far beyond its end.
            if points + len(text) > options.max_text_codepoints or (
                size + len(text.encode()) > options.max_text_utf8_bytes
            ):
                diagnose(
                    "text_budget", "Source text exceeds the recognition character or byte budget"
                )
                break
            for start in range(len(text)):
                width = len(text[start].encode())
                if (
                    points >= options.max_text_codepoints
                    or size + width > options.max_text_utf8_bytes
                ):
                    diagnose(
                        "text_budget",
                        "Source text exceeds the recognition character or byte budget",
                    )
                    stopped = True
                    break
                points += 1
                size += width
                if start and _continues(text[start - 1]):
                    continue
                node = trie
                for end in range(start, min(len(text), start + options.max_alias_codepoints)):
                    if steps >= options.max_character_steps:
                        diagnose(
                            "work_budget", "Character matching reached its explicit work budget"
                        )
                        stopped = True
                        break
                    steps += 1
                    child = node.get(text[end])
                    if child is None:
                        break
                    node = child
                    alias = node.get(None)
                    if alias is None or (end + 1 < len(text) and _continues(text[end + 1])):
                        continue
                    candidates = lexicon[alias]
                    if len(candidates) > options.max_candidates_per_match:
                        diagnose(
                            "candidate_budget",
                            "An ambiguous lexical match exceeds its candidate budget",
                        )
                        continue
                    if len(mentions) >= options.max_matches:
                        diagnose(
                            "match_budget", "The lexical match budget omitted further mentions"
                        )
                        stopped = True
                        break
                    mentions.append(
                        OntologyLexicalMention(
                            id=identifier(
                                "ontology-mention",
                                document.generation_id,
                                ontology.version_id,
                                scope,
                                MATCHER,
                                digest(options),
                                block.block_id,
                                start,
                                end + 1,
                                candidates,
                            ),
                            block_id=block.block_id,
                            start=start,
                            end=end + 1,
                            quote=text[start : end + 1],
                            surface=text[start : end + 1],
                            evidence_refs=list(block.evidence_refs),
                            candidates=candidates,
                            ambiguous=len({(c.uri, c.kind) for c in candidates}) > 1,
                        )
                    )
                if stopped:
                    break
            if stopped:
                break
        complete = not any(code != "excluded_blocks" for code in diagnostics)
        payload = dict(
            document_generation_id=document.generation_id,
            ontology_version_id=ontology.version_id,
            extraction_scope=scope,
            options_digest=digest(options),
            lexicon_digest=digest(lexicon),
            unicode_version=unicodedata.unidata_version,
            state="complete" if complete else "partial",
            complete=complete,
            mentions=mentions,
            diagnostics=sorted(diagnostics.values(), key=lambda item: item.code),
            scanned_codepoints=points,
            scanned_utf8_bytes=size,
        )
        return OntologyMentionResult.model_validate(
            {"id": identifier("ontology-mentions", MATCHER, payload), **payload}
        )


def validate_ontology_mentions(
    result: OntologyMentionResult,
    document: DocumentArtifact,
    ontology: OntologyBundle,
    *,
    scope: ExtractionScope | None = None,
    options: OntologyMentionOptions | None = None,
) -> OntologyMentionResult:
    """Conformance check for injected detectors against the trusted literal profile.

    This profile is deterministic: a complete or bounded partial result must equal
    the canonical local result, including exact RDF alternatives and diagnostics.
    """
    try:
        value = OntologyMentionResult.model_validate(
            result.model_dump() if isinstance(result, OntologyMentionResult) else result
        )
    except ValidationError as exc:
        raise ValidationFailure("Mention detector output violates its typed contract") from exc
    trusted = OntologyMentionDetector().detect(document, ontology, scope=scope, options=options)
    if value != trusted:
        raise ValidationFailure(
            "Mention detector output disagrees with pinned lexical source evidence"
        )
    return value
