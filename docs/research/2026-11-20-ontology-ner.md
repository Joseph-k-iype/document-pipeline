# Ontology-supported mention recognition without tokenizers

Research date: 2026-11-20. The investigation below led to the local implementation described at the end of this note; the earlier proposal is retained to explain its choices and limitations. No external model ran. Local probes used the installed Maplib 0.23.1 and PyOxigraph 0.5.13 against synthetic RDF.

## Recommendation

Add an optional, local **ontology lexical recognizer** that matches literal labels and aliases against original document characters. Keep its output separate from the existing LLM extractor's `Mention`, entities, and assertions. It can identify terminology and propose named-resource matches; it cannot establish entity identity, classify arbitrary unseen names, or extract relationships from a dictionary alone.

Use a bounded character trie in the first implementation. Do not add spaCy, GLiNER, Transformers, `tokenizers`, SentencePiece, or `tiktoken`. Under the requirement here, “no tokenizer” means no local tokenizer dependencies or calls and no token-based input admission. The existing external LLM extraction path remains available; this does not claim that its upstream model operates without tokenization.

The proposal below is an engineering inference from the inspected interfaces and sources. It does not claim measured precision, recall, throughput, or production readiness.

## What the current code actually preserves

- `OntologyBundle` retains the local RDF dataset as `nquads`, immutable schema terms, dependency versions, and a version ID. Its `terms` projection is **not an instance gazetteer**. `_terms` recognizes declarations of OWL/RDFS classes and RDF/OWL properties; an ordinary `ex:Acme a ex:Company` resource and even an explicitly declared `owl:NamedIndividual` are absent from this projection. Their original triples remain in `nquads`. [Bundle and term contracts](../../src/knowledge_docs/ontology/models.py), [schema indexing](../../src/knowledge_docs/ontology/manager.py).
- `OntologyTerm.label` contains one lexical value, falling back to a URI tail when no label exists. `OntologyTerm.labels` contains RDF serializations such as `"Company"@en`, not uniformly ready-to-match surface strings. It also combines `rdfs:label`, SKOS preferred, alternative, and hidden labels without preserving which predicate supplied each entry. Do not match these strings directly, strip quotation marks heuristically, or treat URI-tail fallback names as curated aliases. [Label construction](../../src/knowledge_docs/ontology/manager.py).
- The existing `Mention` requires a non-null `class_uri` and a source entity surface label. Its current purpose is a grounded extraction proposal, not an ambiguous vocabulary hit. In particular, its field description explicitly distinguishes entity surface names from class labels. Reusing it for every dictionary hit would silently convert terminology into entity classifications. [Extraction contracts](../../src/knowledge_docs/intelligence/extraction.py).
- Scope selection is exact against declared classes. It does not authorize descendants, inferred domain/range classes, or an arbitrary resource's classes. The existing term retriever ranks vocabulary context; zero-overlap fallback is explicitly guidance, not a class fact. [Scope validation](../../src/knowledge_docs/ontology/manager.py), [retrieval implementation](../../src/knowledge_docs/ontology/retrieval.py).

Local reproduction: a bundle containing a labeled `Company` class, a labeled `Acme` named individual typed as `Company`, and a labeled SKOS concept produced only the class in `bundle.terms`. Its class aliases were `['"Company"@en', '"Organisation"@en']`. A local Maplib query over the retained RDF recovered the individual labels. `SELECT (STR(?s) AS ?uri) (STR(?label) AS ?surface) ...` returned ordinary strings `urn:Acme` and `Acme Corp` in this installed version.

## Candidate approaches

| Approach | Strict tokenizer requirement | Assessment |
|---|---|---|
| Literal dictionary with `str.find` | Compatible | Simple reference implementation; scanning every alias over every block scales poorly. Preserve overlapping occurrences explicitly. |
| Literal character trie | Compatible | Recommended first implementation: shared prefixes, exact source offsets, deterministic overlapping hits, and explicit character/work budgets. A restart-at-each-position trie has worst-case work proportional to document characters times maximum alias length, plus reported hits. Do not describe it as a linear-time Aho–Corasick implementation. |
| Character automaton with failure links | Compatible | A later implementation option if profiling justifies it. It must produce the same lexical contract, overlap behavior, and deterministic ordering. This does not require word or subword segmentation. |
| Escaped stdlib regex | Compatible when patterns are literal | Feasible for small fixed lists, but one large alternation complicates overlapping matches and precedence. Never execute ontology-provided regexes. Escaping literal text prevents its metacharacters from becoming matching instructions. [Python `re`](https://docs.python.org/3.12/library/re.html#re.escape). |
| spaCy `PhraseMatcher` | Incompatible | It matches token sequences represented by `Doc` objects; returned start/end values index tokens. [Official API](https://spacy.io/api/phrasematcher). |
| spaCy `EntityRuler` | Incompatible | Its token rules and phrase matching operate on tokenized documents, even without a statistical NER model. Its entity output also requires non-overlapping spans, which would hide useful lexical alternatives if adopted uncritically. [Official API](https://spacy.io/api/entityruler). |
| spaCy `SpanRuler` | Incompatible | It can retain overlapping spans in `Doc.spans`, but still uses token patterns or the internal phrase matcher. [Official API](https://spacy.io/api/spanruler). |
| GLiNER / ordinary Transformer NER | Incompatible | GLiNER's documented raw-text path performs word splitting and transformer subword tokenization. Its implementation imports `AutoTokenizer`. Label-driven recognition is attractive, but does not satisfy this constraint. [GLiNER usage](https://github.com/urchade/GLiNER/blob/main/docs/usage.md), [GLiNER implementation](https://github.com/urchade/GLiNER/blob/main/gliner/model.py), [Transformers tokenizer API](https://huggingface.co/docs/transformers/main_classes/tokenizer). |

Removing spaCy's trained components does not remove its tokenizer: calling a pipeline first produces a tokenized `Doc`. Supplying a custom whitespace or character token sequence would still introduce tokenization, so it is not an exception to the constraint. [spaCy pipeline architecture](https://spacy.io/usage/processing-pipelines).

## Compile a versioned lexicon from asserted RDF

Use the pinned bundle as data. Maplib already supplies local RDF loading and SPARQL querying; the SDK restricts its query seam to local read-only SELECT/ASK and rejects remote service/loading operations. Do not call inference, custom functions, arbitrary rules, or network endpoints to compile the lexicon. Maplib's broader available features do not authorize using them here. [SDK query restrictions](../../src/knowledge_docs/ontology/manager.py), [Maplib 0.23.1 API](https://datatreehouse.github.io/maplib/api/maplib/index.html).

Compile two distinct roles:

1. **Class terminology:** explicit labels on declared, permitted classes. Matching `Company` proposes a mention of the vocabulary term `ex:Company`; it never creates an entity named `Company` classified as `ex:Company`.
2. **Named-resource candidates:** labels on named IRI resources with explicit `rdf:type` membership in a permitted declared class. The domain class assertion, rather than merely `owl:NamedIndividual`, supplies candidate types. Preserve all permitted asserted types. A named individual without an eligible class remains unresolved and is excluded from a selected-class recognition run with an explicit diagnostic.

OWL distinguishes classes and individuals, permits multiple class memberships, and has punning cases where the same IRI can occupy different roles. Preserve role distinctions rather than inferring one role from another. SKOS labels describe lexical forms; they are not declarations that every matching document span denotes an instance of the labeled class. [OWL classes and instances](https://www.w3.org/TR/owl2-primer/#Classes_and_Instances), [SKOS lexical labels](https://www.w3.org/TR/skos-reference/#labels).

In version one, accept actual RDF literal values from `rdfs:label`, `skos:prefLabel`, and `skos:altLabel`. Retain predicate, language tag, resource IRI, asserted class IRIs, and bundle version as lexicon provenance. Make `skos:hiddenLabel` an explicit option, default false: it may contain search-oriented variants that should not silently become preferred names. Do not synthesize aliases from definitions, comments, URI local names, property domain/range, `owl:sameAs`, or transitive class hierarchies. Standalone SKOS concept recognition can be added as a separate role later; version one should not silently treat concepts as domain individuals.

Extract literal values through typed RDF terms (`Literal.value` and `.language`) when reading the immutable N-Quads, or through a fixed, tested Maplib SELECT using `STR`, `LANG`, and explicit graph coverage. Python's `str(Literal)` serializes the RDF term. Preserve raw RDF provenance separately from source-document quotes. [PyOxigraph literal contract](https://pyoxigraph.readthedocs.io/en/stable/model.html#pyoxigraph.Literal), [SPARQL `STR`](https://www.w3.org/TR/sparql11-query/#func-str).

Named graphs and supplied local imports need deliberate coverage. The existing bundle retains named graphs; a SELECT over only the default graph can miss their labels. Prefer one bounded pass over all retained N-Quads for the first implementation, or explicitly query both default and named graphs and deduplicate by RDF provenance. Existing ontology import budgets still apply; do not rebuild or silently truncate the dataset per block.

## Match original characters and preserve uncertainty

Default to case-sensitive, literal matching against non-synthetic original blocks. Do not normalize document whitespace, dehyphenate, lowercase, or Unicode-normalize before calculating offsets. Every accepted span must satisfy `block.text[start:end] == quote == surface`, using half-open Python Unicode indices. UTF-8 byte counts are separate budgets. Python strings index Unicode code points; transformations such as `casefold` can change length (`Straße` becomes `strasse`). Normalization can also change the number of code points. [Python string operations](https://docs.python.org/3.12/library/stdtypes.html#text-sequence-type-str), [Unicode normalization](https://docs.python.org/3.12/library/unicodedata.html#unicodedata.normalize).

Define the default boundary profile explicitly: outside a match, a neighboring Unicode letter, number, combining mark, connector punctuation, ZWJ, or ZWNJ counts as continuation and blocks the match. Start/end of block are boundaries. This is a conservative character predicate, not a word segmenter. Implement it with `unicodedata.category` and fixed character checks. Python `\b` is based on `\w`/`\W`, not language-specific word segmentation, so do not present it as universal linguistic correctness. [Unicode categories](https://docs.python.org/3.12/library/unicodedata.html#unicodedata.category), [Python regex boundary semantics](https://docs.python.org/3.12/library/re.html#regular-expression-syntax).

The profile prevents `US` inside `RUSSIA` and avoids accepting a prefix of a decomposed accented word. It can miss Japanese/Chinese names embedded in continuous script and Thai/Khmer names without separators. A separately versioned `substring` option may help particular curated gazetteers but should report its weaker boundary policy. No automatic language detection or segmentation is implied.

Retain nested and overlapping hits. For example, dictionaries containing `New York` and `York` should return both spans. One span with several candidate resources becomes one lexical mention with sorted alternatives and `match_status="ambiguous"`. Multiple eligible classes on one resource remain candidate types, not evidence that one is correct. Even a unique dictionary target retains `resolution="unresolved"` and `semantic_status="unassessed"`; homonyms, quotations, examples, negation, and coincidental spellings remain possible.

Keep recognition local to a document generation. IDs should include document generation, ontology version, matcher profile, block ID, offsets, and sorted alternatives. The ontology IRI is a candidate reference, never an automatically adopted graph entity ID. Repeated mentions and mentions in other documents must not trigger identity merges. Existing ontology relationships must not be copied into document assertions merely because two labels appear nearby.

## Proposed SDK contract

Introduce a separate synchronous seam; it has no provider dependency:

```python
recognizer.recognize(
    document: DocumentArtifact,
    ontology: OntologyBundle | None = None,
    *,
    scope: ExtractionScope | None = None,
    options: LexicalRecognitionOptions | None = None,
) -> LexicalRecognitionResult
```

Recommended contracts, not additions to the existing `Mention`:

```python
class LexicalTarget:
    resource_uri: str
    role: Literal["class_term", "named_individual"]
    asserted_class_uris: list[str]
    label_predicate: str
    alias: str
    language: str | None

class LexicalMention:
    id: str
    block_id: str
    start: int
    end: int
    quote: str
    surface: str                 # the original document substring
    evidence_refs: list[str]     # original block evidence only
    targets: list[LexicalTarget]
    match_status: Literal["unique_lexical_target", "ambiguous"]
    resolution: Literal["unresolved"]
    semantic_status: Literal["unassessed"]

class LexicalRecognitionResult:
    id: str
    document_generation_id: str
    ontology_version_id: str | None
    engine: Literal["ontology-literal-trie-v1"]
    lexicon_digest: str
    options_digest: str
    unicode_version: str
    state: Literal["complete", "not_configured"]
    mentions: list[LexicalMention]
    diagnostics: list[LexicalDiagnostic]
```

`LexicalDiagnostic` should be a typed, content-safe `{code, count}` record. `targets` retains alias provenance; determine ambiguity by distinct `(resource_uri, role)` candidates, not by duplicate synonymous label predicates. Target types are asserted ontology metadata, not document facts. No `EntityRecord` or `AssertionRecord` is returned, and no probability-like confidence score is invented.

With `ontology=None`, return `state="not_configured"`, no mentions, and an explicit no-ontology diagnostic. With an explicit class selection and no ontology, reject the request before scanning. With a bundle, validate and canonicalize scope through the existing ontology manager. `scope=None` permits all declared classes; selected scope filters class-term targets and the asserted types of individual targets before matching. Do not widen scope through inheritance.

Use options with immutable, validated native budgets. Suggested initial defaults for qualification: `max_aliases=20_000`, `max_alias_codepoints=512`, `max_lexicon_codepoints=1_000_000`, `max_lexicon_utf8_bytes=4_000_000`, `max_document_codepoints=2_000_000`, `max_document_utf8_bytes=8_000_000`, `max_mentions=10_000`, `max_targets_per_mention=32`, and `max_character_steps=50_000_000`. These are proposed limits, not performance guarantees. Also pin `case_sensitive=True`, `normalization="none"`, `boundary_profile="unicode-continuation-v1"`, `include_hidden_labels=False`, and an optional literal language allow-list. Count limits during compilation and matching; raise `ResourceLimitError` on overflow, rather than return a falsely complete truncated result. Cache compiled lexicons by ontology version, exact scope, options, matcher revision, and Unicode database version.

Optional later integration: expose these spans as **bounded lexical hints** to the existing LLM extractor or as review annotations. Cap hints independently within the existing native prompt budgets, treat them as untrusted data, preserve all ambiguity, and distinguish hints omitted by budget from no matches. The existing extractor must still ground and validate every accepted entity and relationship. Do not automatically translate lexical results into existing `Mention` records or graph mutation batches.

## Tests to agree before implementation

Test the public `recognize` seam with real imported local RDF fixtures and original document blocks:

1. A class labeled `Company` matches as `class_term`; it produces no entity, document type assertion, or relationship.
2. A named resource `Acme` typed explicitly as `Company` is found by label and alias from retained RDF even though it is absent from `bundle.terms`. No graph identity is automatically resolved.
3. RDF escaped quotes, backslashes, non-ASCII labels, language tags, and explicitly enabled hidden labels preserve literal values and label-predicate provenance. Serialized `"Acme"@en` is never the match string.
4. Default-graph, named-graph, and supplied-import labels have the same coverage and deterministic deduplication. Remote imports, query text, regex-looking labels, and rule-shaped literals remain inert data.
5. Emoji prefixes, decomposed accents, supplementary characters, combining marks, and CJK boundary fixtures retain exact Python offsets and byte-budget accounting. The documented strict profile's CJK false negatives are explicit.
6. Case-sensitive `Straße` matches exactly; `STRASSE` does not match under the default. Normalization/casefold expansion never corrupts offsets.
7. `US` does not match within `RUSSIA`; punctuation, hyphens, underscores, ZWJ/ZWNJ, and start/end boundaries follow the versioned profile.
8. Two resources sharing an alias yield one ambiguous span with both candidates. Multiple classes and class/individual punning preserve alternatives. Nested `New York`/`York` hits remain visible.
9. Selected class scope excludes unselected classes and their individuals without ancestor/descendant expansion. Unknown/non-class selections fail; untyped or out-of-scope individuals remain unresolved or explicitly diagnosed.
10. Repeated runs are deterministic; ontology versions and option changes separate cache identities. Same label in two documents never shares a generated document mention ID.
11. No facts, no matching labels, synthetic-only blocks, and `ontology=None` yield explicit empty results, with configured versus unconfigured state distinguished.
12. Every resource limit fails explicitly before falsely complete output. Include repetitive adversarial strings and alias-prefix families to exercise worst-case character steps and match counts.
13. A subprocess import guard rejects loading spaCy, Transformers, GLiNER, `tokenizers`, SentencePiece, and `tiktoken`; recognition still succeeds offline with Maplib/PyOxigraph available. No provider, network, model download, or executable ontology rule is invoked.

The small local RDF and Unicode probes above support the contract investigation; they are not an evaluation of recognition quality. Follow-up implementation tests are described below.

## Implemented local profile and current SDK contract

The follow-up implementation is [ontology/mentions.py](../../src/knowledge_docs/ontology/mentions.py), exercised through [test_ontology_mentions.py](../../tests/test_ontology_mentions.py). These implemented names and behaviors supersede the tentative contract above:

```python
detector = OntologyMentionDetector(ontology_manager=None)
result = detector.detect(document, ontology, scope=None, options=None)
validated = validate_ontology_mentions(result, document, ontology, scope=None, options=None)
```

`document` is `DocumentArtifact`, `ontology` is a required pinned `OntologyBundle`, `scope` is optional `ExtractionScope`, and `options` is optional `OntologyMentionOptions`. The detector is synchronous and read-only. Callers without an ontology continue using the existing optional-ontology extraction path; this explicit lexical-preview seam requires a bundle rather than returning an invented lexicon.

`OntologyMentionResult` has `id`, `document_generation_id`, `ontology_version_id`, `extraction_scope`, `matcher="ontology-char-trie-v1"`, `options_digest`, `lexicon_digest`, `unicode_version`, `state`, `complete`, `mentions`, `diagnostics`, `scanned_codepoints`, and `scanned_utf8_bytes`. Each `OntologyLexicalMention` contains `id`, `block_id`, half-open `start`/`end`, exact `quote`/`surface`, original block `evidence_refs`, all admitted `candidates`, `ambiguous`, and `resolution="unresolved"`. Each `OntologyMentionCandidate` contains `uri`, `kind`, `class_uris`, `alias`, `label_predicate`, `language`, and `graph_name` (`None` for the default RDF graph). `kind` is `class`, `property`, `instance`, or `skos_concept`; class/property candidates are vocabulary hints, while instance candidates require direct asserted membership in an eligible declared class.

Class selection restricts class and instance candidates exactly. Property labels remain vocabulary hints regardless of selected class domain/range; no relationship or inferred class permission follows. SKOS concepts are opt-in and retain their separate kind. `include_skos_aliases` controls preferred/alternative SKOS labels; `rdfs:label` remains enabled. Hidden labels, concepts, headers/footers, and code are excluded unless their respective options enable them. Synthetic blocks are always excluded. Blocks are scanned in `(reading_order, block_id)` order; RDF aliases are sorted by lexical provenance. Neither input document nor ontology is mutated.

Budget names in the actual options are `max_aliases`, `max_alias_codepoints`, `max_lexicon_codepoints`, `max_lexicon_utf8_bytes`, `max_text_codepoints`, `max_text_utf8_bytes`, `max_matches`, `max_candidates_per_match`, and `max_character_steps`. Default numeric limits match the proposal above. Text budgets admit whole original blocks; an oversized next block produces an explicit partial result rather than matching past its budget. Candidate overflow omits the entire ambiguous hit rather than selecting a subset. Overall alias or lexicon overflow returns no lexicon-backed matches, because a partially compiled dictionary could make a shared alias appear uniquely resolved. Oversized individual aliases are skipped with a diagnostic. Import byte/triple excess raises typed `ResourceLimitError`; invalid RDF/scope raises typed input or validation errors.

`OntologyMentionDiagnostic` is typed `{code, message, count}`. Resource codes are `alias_budget`, `alias_length_budget`, `lexicon_budget`, `text_budget`, `match_budget`, `candidate_budget`, and `work_budget`; each makes `state="partial"` and `complete=False`. `excluded_blocks` reports intentional configured exclusions and permits a complete result. Messages are fixed content-safe descriptions, not raw source or adapter errors.

The injection conformance function reconstructs the trusted deterministic result at the same scope/options and requires equality, including exact aliases, all candidate RDF provenance, source quotes/evidence, IDs, generations, completeness, diagnostics, and accounting. This deliberately accepts only the stated literal profile; an adapter cannot relabel a span, omit ambiguity, substitute a resource, silently drop matches, or claim an invented complete output. It recomputes with default ontology-manager limits; a detector configured with different manager limits may fail with a typed resource error. There is no inferred class, entity, assertion, identity merge, or graph mutation.

The public-seam suite covers repeated and nested matches, ambiguity, scope, named graphs and supplied dependencies, Unicode/combining marks/casefold expansion, decoded RDF literals, class/instance punning, optional SKOS roles, exclusions, stable output, exact grounding, budget diagnostics, reading-order admission, and forged injected output. A subprocess imports Maplib/PyOxigraph, then blocks all network connections and imports of spaCy, Transformers, GLiNER, `tokenizers`, SentencePiece, `tiktoken`, and RDFLib before importing/calling the SDK detector and validator. A regex-shaped RDF label remains a literal match. These are correctness and safety checks, not corpus-level precision/recall or throughput qualification.
