# ADR 0005: Native library boundaries and ontology mention previews

Date: 2026-11-20. Status: accepted for the scoped SDK implementation; optional packages require the recorded compatibility tests.

## Context

The user requested a DataHub comparison, chunking strategies from Chonkie, LangChain, LlamaIndex and Unstructured, and automatic entity recognition supported by uploaded ontologies. The existing prohibition on every tokenizer remains in force. Source evidence, policy boundaries and reproducible stage identities must survive any library integration.

The research and verified source links are in [the DataHub comparison](../research/2026-11-20-datahub-comparison.md), [the chunking assessment](../research/2026-11-20-chunking-adapters.md) and [the ontology recognition assessment](../research/2026-11-20-ontology-ner.md).

## Decision

1. Library splitters propose boundaries inside canonical source blocks. The SDK owns chunks, source spans, contextual prefixes, table rows, protected exceptions, policy/section parents, budgets and final conformance. A library is not allowed to replace source text with its normalized output. Invalid or incomplete offsets fail explicitly.
2. Optional adapters are explicitly registered per client and selected by strategy ID. Enterprise composition reads `KDOCS_CHUNKER_ADAPTERS` from `.env` and passes the same selection to spawned document workers. There is no global plugin discovery. Installing a library does not change the default strategy.
3. Use LangChain recursive character splitting with native `len` and exact separators. Use Chonkie's actual FastChunker only with its audited non-tokenizing configuration and forward delimiter fallback; SDK native safety cuts enforce hard character/UTF-8 budgets. Provider version and configuration participate in generation identity. Default native identities remain unchanged.
4. Do not enable LlamaIndex's default splitters, Chonkie's character-tokenizer splitters, token-sized Unstructured paths, spaCy or GLiNER in the reference runtime. Names such as “character tokenizer” do not exempt a tokenizer from the user's constraint. Unstructured's title/element approach informs existing native strategies; additional actual-library adapters require exact evidence and dependency qualification first.
5. Add a local, bounded, case-sensitive RDF-label mention detector. Class and property labels are **vocabulary hints**. Only explicitly typed, labeled named individuals are **instance candidates**; neither is a verified graph entity. Preserve full IRIs, RDF language and named-graph provenance. Ambiguity stays unresolved. No generated assertions, merges, type inference, graph writes or ontology edits follow from lexical matches.
6. Preview is an authoring operation over a pinned ontology version and document generation, with current source authorization before computation and result acceptance. The UI uses the existing exact class selection, defaulting to all classes. This local operation makes no model requests and cannot bypass external-processing consent.

## Consequences and limits

Optional libraries remain outside core initialization. Framework dependency upgrades require renewed no-tokenizer, no-network and Unicode tests. Library strategy names describe boundary selection, not a guarantee of semantic retrieval quality. SDK tables and exception associations remain in force even when a library prefers another boundary.

Lexical recognition has high precision only for literal matches in its registered vocabulary, not for real-world identity. It misses paraphrases, inflection, unseen people/organizations and implicit relations; even a literal match may be contextually wrong. Existing consented OpenRouter extraction remains the semantic discovery path. Future fuzzy/model mention proposals need a separate contract, evaluated evidence and explicit processing admission.

DataHub-inspired ownership, catalog discovery, quality contracts and review/health workflows are [planned separately](../plans/2026-11-20-knowledge-product-enhancements.md). This decision does not imply those features were implemented or that this project has DataHub feature parity.
