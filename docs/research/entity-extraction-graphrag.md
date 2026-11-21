# Evidence-grounded extraction and GraphRAG

Researched 2026-11-21. Primary documentation and original papers were used. Framework capabilities below describe the sources at that date; they are not package API compatibility promises. Implementation decisions are our conclusions, distinguished from source findings.

## Framework comparison

| Framework | Relevant source findings | Decision for this SDK |
|---|---|---|
| Microsoft GraphRAG | Local search combines extracted graph data and raw chunks; global search operates over generated community reports. DRIFT adds community-informed exploration. [Query overview](https://microsoft.github.io/graphrag/query/overview/) | Export stable entity/assertion IDs and original evidence. Community reports remain derived retrieval artifacts. Do not treat report prose as primary claim evidence. |
| Neo4j GraphRAG Python | KG Builder separates loading, splitting, optional embeddings, schema building, lexical graph, extraction, pruning, writing and resolution. Its builder is documented as experimental. [Builder guide](https://neo4j.com/docs/neo4j-graphrag-python/current/user_guide_kg_builder.html) | Keep independent parser, semantic and extraction packages with injectable boundaries. Our Neo4j adapter uses fixed parameterized statements rather than coupling to an experimental builder. |
| LlamaIndex property graph | Supports configurable extraction paths including schema-constrained extraction and combinations of graph and vector retrieval. [Property graph guide](https://developers.llamaindex.ai/python/framework/module_guides/indexing/lpg_index_guide/) | Offer joint/staged/deep modes and separate guidance from strict vocabulary enforcement. Avoid making one framework's document object the public input contract. |
| FalkorDB GraphRAG | Exposes replaceable loading, chunking, extraction, resolution, retrieval, reranking and deduplication strategies; distinguishes exact matching from optional LLM verification. [Strategies](https://docs.falkordb.com/graphrag/strategies) | Default graph selection is FalkorDB. Strategies and resolution remain replaceable. Cross-document resolution produces proposals requiring host review. |
| Graphiti | Models changing temporal facts, historical context and hybrid retrieval across temporal, text, semantic and graph access. [Overview](https://help.getzep.com/graphiti/getting-started/overview) | Preserve source-time precision and attribution. Do not silently invalidate or merge historical source assertions during candidate extraction. |
| LightRAG | Combines graph and vector indexing with low/high-level retrieval and incremental updates. [Original paper](https://arxiv.org/abs/2410.05779) | Keep vectors and their input/profile digests linked to original chunks. Extraction results support downstream hybrid retrieval without owning a retrieval engine. |
| KAG | Describes mutual indexing between original chunks and knowledge, hybrid logical-form reasoning and knowledge alignment. [Original paper](https://arxiv.org/abs/2409.13731) | Maintain evidence mappings in both directions and preserve quantities, conditions and time. Ontology context is guidance unless strict mode is requested. |
| RAPTOR | Recursively embeds, clusters and summarizes text into a retrieval tree. [Original paper](https://arxiv.org/abs/2401.18059) | Generated summaries may guide retrieval, but their spans cannot replace original document evidence. |

## Techniques and tradeoffs

**Joint extraction** minimizes mandatory calls and suits clear, local relationships. A single structured response still needs deterministic endpoint, source-offset, vocabulary and identity checks. JSON schema alone proves shape, not factual support.

**Staged extraction** makes entity mentions explicit before relation extraction, followed by an independent support assessment. It costs at least three calls per window. Verifier judgments are assessments, never approvals. Omissions and contradictory evidence remain reviewable.

**Bounded agentic extraction** adds planning, critique and controlled context inspection. This is useful for pronouns, distant supporting spans, section boundaries and omissions. We permit only source-neighbor inspection, ontology-term retrieval, one repair and reconciliation by default. Runtime admission, exact evidence validation and graph writing stay outside model control. Concise action outcomes are recorded; private reasoning is not collected.

**Schema-guided discovery** helps align domain vocabulary while open discovery improves recall when an ontology is incomplete. The SDK defaults to guidance, retaining unmapped terms as proposals. Strict mode rejects unavailable vocabulary. Selecting classes uses full IRIs rather than ambiguous labels; all classes are eligible when no scope is supplied. Bounded retrieval reports omitted terms, so eligible does not imply every term appeared in every prompt.

**Entity resolution** has asymmetric failure costs: false merges can contaminate many subsequent queries. Document-local IDs are derived from exact mentions. A plug-in resolver can suggest cross-document identity matches; it cannot approve merges. Embedding similarity and shared labels are retrieval signals, not identity proof.

**Temporal and qualified statements** require preserving negation, uncertainty, who made the statement, quantities and conditional language. We retain these in assertion payloads and assess support separately. A date does not imply timestamp precision. Extraction never upgrades a source statement to independently verified truth.

## RDF fidelity and graph portability

[RDF 1.1](https://www.w3.org/TR/rdf11-concepts/) distinguishes IRIs, blank nodes, typed/language-tagged literals and graph datasets. Preserve them in pinned ontology bundles, including named graphs and import references. Maplib/PyOxigraph operate behind the existing ontology interface. Import resolution is controlled; no model action can fetch URLs or update an ontology.

An RDF ontology is interpretation context, while the candidate store is an LPG. RDF literal qualifiers live in canonical assertion payloads, and store keys are separate mappings. The SDK does not claim complete [OWL 2](https://www.w3.org/TR/owl2-primer/) reasoning or unrestricted [SHACL](https://www.w3.org/TR/shacl/) execution. Cypher compatibility is qualified per adapter: FalkorDB and Neo4j have distinct schema/transaction semantics, so each needs real backend conformance tests. Merely accepting openCypher syntax does not establish identical atomicity or receipt behavior.

## Evaluation design

Measure three different layers against versioned, human-reviewable labels:

1. Extraction correctness: exact entities, endpoints, predicates, literal values, qualifiers and source spans; report precision/recall/F1 and abstention/failure counts.
2. Retrieval evidence coverage: overlap of retrieved original evidence IDs with required evidence, including every span of multi-span claims. Evaluate top-k/cost independently of extraction scores.
3. Answer quality: evaluate source-supported answers against labeled answers with a versioned scorer; record judge/model identity and usage for any model-based judge.

The shipped deterministic fixtures and scoring interfaces establish reproducible bookkeeping, not a benchmark demonstrating production model accuracy. Compare joint/staged/deep on representative private data under equal call and latency budgets before selecting a profile. Log missing denominators and failed cases; do not hide them by averaging only successful runs. Feedback creates review evidence, never automatic training, ontology changes or approval.

## Metadata and operational conclusions

Stable source/version identities must precede execution IDs. A graph mutation binds exact result/mutation digests and the baseline revision. Bounded batches need a manifest and individual authoritative receipts; a network failure can mean an unknown outcome. Retry reconciles receipts before applying remaining batches. Durable vector storage requires a verified callback receipt; returning a Python vector only justifies `returned_only`.

Immutable lifecycle snapshots plus compare-and-swap heads preserve review, revocation and feedback history. Current authorization is checked on protected reads, cached reuse, provider attempts, acceptance and graph writes. Metadata is descriptive: entitlement records do not grant access, and approval records do not compete with the host's authority. Telemetry carries IDs, counts, checksums, stages and outcome codes, excluding source text, vectors, credentials and unrestricted feedback comments.
