# Knowledge SDK — Unified Handbook

One document for the complete seven-package SDK: installation, architecture, source capture, parsing, chunking, embeddings, extraction, evaluation, orchestration, products, graph storage, audit, telemetry, updates and recovery.

This handbook consolidates the end-to-end explanation and detailed package references into this file. Documentation links in the body lead to sections here wherever the material is included; implementation, example, schema and migration links remain source references. Commands assume the repository root unless a section explicitly says otherwise. Code examples that name a provider, database engine, authorizer or previous result require those host-owned dependencies; remote examples run only when you explicitly execute them.

## How to use this document

Read **Part I** for the source-to-product journey. Use **Part II** for the full package-specific contracts, settings and operating behavior. **Part III** describes the optional automatic source-review path, public exports, package extras, developer operations and source provenance of this handbook. The historical verification record is labeled separately and does not assert a new live test.

The current recommended `KnowledgeProductConfig.from_env` profile uses `structured` extraction with bounded field assessment/repair, layout parsing, and local OCR; it sets `automatic_review=None` and `quote_grounding=False`. A directly constructed `KnowledgeProductConfig` has different defaults. Older source-review configurations remain a distinct optional path. The current configuration implementation and the profile table in Part I govern present defaults; a historical run does not change them.

## Contents

| Part | Coverage |
| --- | --- |
| [Part I — End-to-end system](#system) | Architecture, working example, every stage, evidence, outputs, verification, recovery and troubleshooting |
| [21. Source capture and synchronization](#sources) | Filesystem/S3 registration, bounded scans, immutable artifacts, outbox and acknowledgments |
| [22. Document parsing](#parser) | Input contracts, canonical evidence, formats, workers, qualification and limits |
| [23. Chunking and embeddings](#chunks) | Boundary strategies, exact spans, vector profiles, transport, governance and caching |
| [24. Entity and assertion extraction](#extraction) | Client APIs, structured semantics, ontology, checkpoints, incremental processing and graph writes |
| [25. Independent knowledge evaluation](#evaluation) | Snapshots, labels, metrics, judges, comparisons, reports and export |
| [26. Workflows and knowledge products](#orchestration) | DAGs, recipes, policies, core lifecycle, products, review and bundle verification |
| [27. Monitoring, audit and telemetry](#monitoring) | Configuration, measurement, events, transactional audit, exporters and Collector wiring |
| [28. Optional automatic source review](#automatic-source-review) | Explicit legacy source-report review, bounds, evidence and compatibility |
| [29. Public import index](#public-import-index) | Root exports for all seven SDKs and the optional products module |
| [30. Installation and extras index](#installation-extras-index) | Core dependency boundaries and exact optional extras declared in this checkout |
| [31. Historical verification record](#historical-verification) | A previously recorded live run, with its original scope and limits |
| [32. Source and maintenance notes](#source-manifest) | Sources consolidated here and how to keep this handbook aligned with code |
| [33. Developer operations and source map](#developer-operations) | Correct test selection, source navigation, local services, packaging and documentation accuracy review |

<a id="system"></a>
## Part I — The end-to-end system


<a id="contents"></a>
### Contents

1. [System overview and package boundaries](#1-system-overview-and-package-boundaries)
2. [Run a complete local example](#2-run-a-complete-local-example)
3. [Contracts, evidence and identity](#3-contracts-evidence-and-identity)
4. [Capture sources and emit changes](#4-capture-sources-and-emit-changes)
5. [Parse bytes into a canonical document](#5-parse-bytes-into-a-canonical-document)
6. [Plan source-preserving chunks](#6-plan-source-preserving-chunks)
7. [Create governed embeddings](#7-create-governed-embeddings)
8. [Extract entities and assertions](#8-extract-entities-and-assertions)
9. [Evaluate the resulting knowledge](#9-evaluate-the-resulting-knowledge)
10. [Orchestrate and select candidates](#10-orchestrate-and-select-candidates)
11. [Build and consume a portable product](#11-build-and-consume-a-portable-product)
12. [Verify a product without model calls](#12-verify-a-product-without-model-calls)
13. [Project and write graphs](#13-project-and-write-graphs)
14. [Process updates, reuse and withdrawals](#14-process-updates-reuse-and-withdrawals)
15. [Capture, monitoring, audit and authority](#15-capture-monitoring-audit-and-authority)
16. [Durability, cancellation and recovery](#16-durability-cancellation-and-recovery)
17. [Configuration profiles and budgets](#17-configuration-profiles-and-budgets)
18. [Extension points and ownership](#18-extension-points-and-ownership)
19. [Troubleshooting and verification](#19-troubleshooting-and-verification)
20. [Source reading map and glossary](#20-source-reading-map-and-glossary)

<a id="1-system-overview-and-package-boundaries"></a>
### 1. System overview and package boundaries

The repository is a workspace of seven independently installable Python packages. It has no root application server or root Python distribution. Python 3.11+ is supported; repository development uses Python 3.12. The public integrations are Python imports, typed results and explicitly injected clients.

| Distribution / import | Responsibility | Principal result |
| --- | --- | --- |
| `knowledge-sources` / `knowledge_sources` | Inventory filesystem or S3 sources, capture bytes, retain an outbox | `SourceChangeEvent`, `SyncReport` |
| `document-parser` / `document_parser` | Convert captured documents into ordered canonical blocks and evidence | `ParseResult` |
| `chunk-embed` / `chunk_embed` | Plan exact source ranges and optionally obtain vectors | `ChunkingResult`, `EmbeddingResult` |
| `entity-extract` / `entity_extract` | Extract source-grounded entities/assertions, assess them, retain checkpoints and materialize candidates | `ExtractionResult`, write receipts |
| `knowledge-eval` / `knowledge_eval` | Independently evaluate a saved knowledge snapshot | `EvaluationReport` |
| `knowledge-orchestrator` / `knowledge_orchestrator` | Execute bounded workflows, select candidates, retain capture and recover accepted work | `RunReport`, `UpdateReport` |
| `monitoring-audit` / `monitoring_audit` | Emit operational metadata, retain immutable audit checkpoints and expose provider-attempt hooks | Monitor events, `AuditRecord` |

The optional `knowledge_orchestrator.products` module composes all seven into a directory-to-bundle API. The core orchestrator imports independently of optional product/source/evaluation integrations. Core package dependencies still include the parser, chunker, extractor and monitoring SDKs. Optional integrations add their own libraries; installing an extra does not start a service or register every adapter.

```mermaid
flowchart TD
    FS[Filesystem or S3] --> SYNC[Source capture and outbox]
    SYNC -->|immutable captured bytes| PARSE[Canonical document]
    PARSE -->|original blocks, tables, evidence| CHUNK[Source-preserving chunk result]
    CHUNK --> EMBED[Embedding vectors and profile]
    CHUNK --> EXTRACT[Entities, assertions and evidence]
    CHUNK --> STRUCT[Workflow structural check]
    EMBED -. ordering dependency .-> STRUCT
    EXTRACT -. ordering dependency .-> STRUCT
    EXTRACT --> EVAL[Independent knowledge evaluation]
    EVAL --> SHACL[Qualified RDF and full SHACL Core gate]
    SHACL --> EXPORT[Portable product export]
    EXPORT --> VERIFY[Offline verification and effective view]
    EXTRACT --> GRAPH[Explicit projection or graph write]
```

Two relationships matter when reading the code:

- Embedding and extraction are sibling consumers of `chunk.result`. Extraction retains and reads the original source document; vectors are not its evidence. In the default workflow the declared step order places embedding before extraction, but there is no embedding-output input on the extraction step.
- The workflow's built-in evaluation checks source/chunk mechanics. The product builder separately evaluates the extracted knowledge. These are distinct evaluations with distinct responsibilities.

Every new product also resolves its bundled ontology/shapes, passes the bounded ontology context into extraction, and gates source acknowledgment and success on full SHACL Core conformance. Caller domain schemas add constraints; shape conformance remains separate from semantic accuracy and publication approval.

The SDKs provide the preparation and evidence layer for downstream retrieval and knowledge applications. A vector result or GraphRAG export does not itself install a search index, execute an answer pipeline, publish claims or establish canonical identity across documents.

Primary references: [workspace README](README.md), [package declarations](packages/knowledge-orchestrator/pyproject.toml), [built-in adapters and workflow](packages/knowledge-orchestrator/src/knowledge_orchestrator/adapters.py), [product builder](packages/knowledge-orchestrator/src/knowledge_orchestrator/products/builder.py).

<a id="2-run-a-complete-local-example"></a>
### 2. Run a complete local example

From the repository root:

```sh
uv sync --python 3.12 --group dev
.venv/bin/python packages/knowledge-orchestrator/examples/create_knowledge_product.py \
  --output .products/end-to-end-demo
```

Choose an absent or empty output directory each time. The example uses the checked-in `Alice works at Acme.` corpus, deterministic local embedding and completion providers, and the actual product API. Its vectors and support judgments are programmed fixtures: they demonstrate composition and validation mechanics.

The example creates the bundle, calls `verify_product`, and prints a small JSON result with `status`, `mode`, `documents` and `manifest`. Successful local output reports `verified`, `local` and one document. The exported manifest records `structured_revision="structured-v1"` and `semantic_status="fixture_structured_checks"`.

Inspect the result through public imports:

```python
from knowledge_orchestrator.products import load_product_extractions, verify_product

bundle = ".products/end-to-end-demo"
verification = verify_product(
    bundle,
    source_dir="packages/knowledge-orchestrator/examples/fixtures/knowledge_product",
)
assert verification["status"] == "verified"
assert verification["document_count"] == 1

for result in load_product_extractions(bundle):
    print(result.document.document_id)
    for assertion in result.assertions:
        print(assertion.predicate_uri, assertion.qualifiers.semantic_status)
```

To understand just the core controller without embedding/extraction providers:

```python
from knowledge_orchestrator import (
    Orchestrator,
    OrchestratorConfig,
    ProductSpec,
    default_workflow,
)

engine = Orchestrator(
    OrchestratorConfig(
        workflow=default_workflow(),
        product=ProductSpec(id="first-document"),
    )
)
report = engine.run(b"Alice works at Acme.")
outputs = engine.result_outputs(report)
assert report.execution_status == "complete"
assert report.quality_status == "provisional"
assert "parse.result" in outputs and "chunk.result" in outputs
```

Here `provisional` is expected: the default product asks for retrieval and extraction goals, while the default workflow only parses, chunks and checks structure. No model provider is created or called. Execution can finish with a useful candidate even when its semantic goals remain unassessed.

Sources: [complete example](packages/knowledge-orchestrator/examples/create_knowledge_product.py), [fixture implementations](packages/knowledge-orchestrator/examples/knowledge_product_fixtures.py), [offline core example](packages/knowledge-orchestrator/examples/offline.py), [consumer-level example tests](packages/knowledge-orchestrator/tests/test_product_example.py).

<a id="3-contracts-evidence-and-identity"></a>
### 3. Contracts, evidence and identity

<a id="31-the-canonical-document-is-the-common-input"></a>
#### 3.1 The canonical document is the common input

The parser normalizes file-specific output into a `DocumentArtifact`. It contains a source descriptor, ordered `ContentBlock` objects, available pages/tables/cells, evidence regions and a parse-quality report. `ParseResult` wraps that document with resolved configuration, source profiling, routing attempts, fingerprints and provenance.

`parsed.to_chunk_document()` produces the neutral `ChunkDocument` used by chunking and extraction. This conversion preserves the canonical source, blocks, pages, tables, evidence and upstream provenance; it does not parse the document again.

<a id="32-offsets-always-name-the-original-canonical-block"></a>
#### 3.2 Offsets always name the original canonical block

For a span with `block_id`, `start`, `end` and `quote`, the key invariant is:

```python
blocks[span.block_id].text[span.start : span.end] == span.quote
```

Ranges are half-open Python Unicode codepoint ranges. They are not byte positions in a PDF or UTF-8 file, and they are not JavaScript UTF-16 indices. For example, `Zoë paid €5.` has different character and UTF-8 byte lengths. A window beginning partway through a block still uses absolute positions within the whole block.

Evidence references connect those text ranges to native evidence records such as a PDF page/region or a table cell. The available precision depends on the parser. A page locator cannot be promoted to a precise bounding box by relabeling it.

<a id="33-keep-these-identities-distinct"></a>
#### 3.3 Keep these identities distinct

| Identity | What it identifies | What it does not establish |
| --- | --- | --- |
| Tenant/workspace/corpus | Host-supplied scope | Authentication or an access grant |
| Logical document ID | A source lifecycle's document | Equality of documents with identical text |
| Source SHA256 | Exact captured bytes | Their trustworthiness or semantic truth |
| Source version/storage revision | An observed version and upstream storage facts | Equality with a parser generation |
| Document generation | A source-bound canonical representation | A model execution |
| Block/span/evidence ID | Canonical location and its support | Correct semantic interpretation |
| Chunk ID | A source-preserving retrieval unit | A claim or a cross-document entity |
| Embedding profile/fingerprint | Representation configuration and observed vector properties | Search quality |
| Entity/assertion ID | Content, meaning and support bound to the target generation | Global entity resolution or approval |
| Run/operation/attempt ID | An execution, stage or actual invocation | The content identity of a rerun |
| Artifact reference | A retained payload's hash, size and location identity | Permission to read it |

The source SDK preserves logical document identity across an edit within a live lifecycle. Delete/recreate starts another identity, even for identical bytes. Matching entity labels in two documents are local mentions until a host applies an explicit resolution policy.

Sources: [canonical contracts](packages/chunk-embed/src/chunk_embed/contracts.py), [neutral document](packages/chunk-embed/src/chunk_embed/documents.py), [extraction models](packages/entity-extract/src/entity_extract/models.py), [source contracts](packages/knowledge-sources/src/knowledge_sources/contracts.py).

<a id="4-capture-sources-and-emit-changes"></a>
### 4. Capture sources and emit changes

`SyncClient` turns a registered filesystem root or S3 bucket/prefix into an inventory and immutable captured artifacts. It defaults to process-local `MemorySyncStore` and `MemoryArtifactStore`. The host chooses when to invoke it; there is no hidden watcher or scheduler.

The sequence is:

1. Supply a trusted `SyncContext` and register the source.
2. Call `sync_once(source_id, context=..., limits=...)` for finite bounded work.
3. Capture changed bytes and bind their actual size/hash to source metadata.
4. Read outstanding `SourceChangeEvent` values from `pending`.
5. Process the captured version downstream.
6. Acknowledge the event only after the host has a real outcome and receipt.

```python
from pathlib import Path
from knowledge_sources import SourceRegistration, SyncClient, SyncContext

context = SyncContext(tenant_id="local", actor_id="developer", corpus_id="handbook")
sources = SyncClient()
sources.register(
    SourceRegistration(id="docs", kind="filesystem", location=str(Path("documents").resolve())),
    context=context,
)
scan = sources.sync_once("docs", context=context)
events = sources.pending("docs", context=context, limit=100)
# Inspect scan.continuation and scan.failures before treating the inventory as complete.
# Process each event, then acknowledge it with the actual downstream receipt.
```

This example assumes a `documents` directory exists. The product helper performs its own complete bounded capture before processing; it rejects incomplete inventory, continuation or failures and admits at most 1,000 inventory entries. Directory entries consume work too. Larger sources need partitioning or host scheduling through the standalone source API.

Events have per-source monotonic sequence numbers and actions `added`, `updated`, `deleted` or `revoked`. `pending(after=...)` uses an exclusive sequence cursor. Acknowledgment removes pending work while preserving immutable event history. Repeating the same receipt is idempotent; changing an accepted receipt fails.

Filesystem capture excludes symlinks, uses descriptor/no-follow protections, checks metadata around capture and hashes actual bytes. Deletion requires both completed inventory traversal and a targeted current absence check. A failed listing, forbidden read or timeout remains uncertainty. S3 uses an injected host client and conditional capture with observed version/ETag checks; the actual bytes receive a SHA256 because ETag is not a content hash.

To pass a source event to a standalone parser, read `sources.artifact_store.read(event.artifact, tenant_id=...)` and pass the bytes with `document_id=event.document_id`, the actual media type and `source_records=(event.source_record(),)`. A source artifact uses `size_bytes`; the parser's separate artifact-reader reference interface expects `size`, so those reference objects are not interchangeable.

Sources: [source guide](#sources-guide), [sync client](packages/knowledge-sources/src/knowledge_sources/client.py), [connectors](packages/knowledge-sources/src/knowledge_sources/connectors.py), [artifact stores](packages/knowledge-sources/src/knowledge_sources/artifacts.py).

<a id="5-parse-bytes-into-a-canonical-document"></a>
### 5. Parse bytes into a canonical document

`ParserClient.parse` captures an input, profiles the format, selects a registered engine, runs parsing in a supervised worker, validates its canonical output and returns `ParseResult`. Input can be bytes, a local path, a readable binary stream or a supported reference through an injected artifact reader. URL strings are rejected.

```python
from document_parser import ParserClient

parsed = ParserClient().parse(b"Alice works at Acme.", media_type="text/plain")
assert parsed.document.quality.status == "complete"
document = parsed.to_chunk_document()
assert document.blocks[0].text == "Alice works at Acme."
```

Paths can supply filename-based media hints; plain text bytes need an explicit type at the standalone parser boundary. The orchestrator's built-in parse adapter defaults its media hint to `text/plain`; source-update integration supplies the captured event's actual media type. For direct binary orchestration, configure the parse step appropriately.

The engine registry distinguishes installed availability, declared capabilities and qualification. Native text/HTML/Office routes and optional PDF/layout/OCR/bridge routes provide different evidence precision. Explicit engine selection prevents fallback to another engine. Default `ParserConfig` requires qualification and rejects partial output. An explicit `require_qualified=False` profile permits evaluation of that configuration without asserting qualification.

Workers enforce separate source-size, page, archive, image, resident-memory and deadline bounds. Cancellation and deadline handling terminate worker processes and prevent late result acceptance. A returned result is still a whole canonical document; async parsing does not mean pages stream to consumers before validation.

The `from_env` product profile selects PyMuPDF layout parsing, preserves mathematical scripts, enables native glyph recovery and requests local image OCR. OCR needs local Tesseract traineddata. Native glyph recovery uses explicit PDF font mappings and geometry; raw native text and recovery metadata remain available. OCR warnings and ambiguous symbols can require review. These transformations retain evidence and uncertainty; they do not prove mathematical meaning.

Governed orchestration currently rejects selected HTTP parser bridge routes that cannot relay protected attempt capture, admission and deadlines through their subprocess protocol. Standalone parser bridge behavior and optional unused registrations have different admission paths; inspect the selected route.

Sources: [parser guide](#parser-guide), [parser client](packages/document-parser/src/document_parser/client.py), [registry](packages/document-parser/src/document_parser/registry.py), [worker supervision](packages/document-parser/src/document_parser/workers.py), [semantic validation](packages/document-parser/src/document_parser/validation.py).

<a id="6-plan-source-preserving-chunks"></a>
### 6. Plan source-preserving chunks

`ChunkingClient` accepts text or a neutral structured document and returns a validated `ChunkSet` inside `ChunkingResult`. It plans ranges over existing blocks. It does not interpret a string as a filename or parse PDF bytes.

```python
from chunk_embed import ChunkingClient

chunked = ChunkingClient().chunk(document)
block_text = {block.block_id: block.text for block in document.blocks}
for chunk in chunked.chunk_set.chunks:
    reconstructed = "".join(block_text[s.block_id][s.start : s.end] for s in chunk.spans)
    assert chunk.text == reconstructed
```

The default strategy is `hybrid`, targeting 1,800 characters with a hard 2,600-character and 10,400-byte maximum. Native alternatives include fixed-character, sentence, recursive, structural/title/page, clause, table, sliding-window and parent/child planning. Strategies select different boundaries but must preserve exact mapping and hard limits. Sentence heuristics have normal abbreviation limitations; inspect representative documents before choosing a strategy.

`text`, `display_text`, `embedding_text` and contextual prefixes have separate roles. Only original mapped text supplies claim evidence. A sentence retrieval window can contain neighbors while its central sentence remains the embedding unit. Overlap is explicit and can increase duplicate storage and provider work.

Ordinary native chunking needs no model. `semantic` chunking is an explicit exception: it uses an injected governed embedding client to find boundaries. LangChain/Chonkie planners need their extras and explicit registration; their proposed ranges still undergo SDK conformance checks.

A standalone `ChunkingResult.source_document` is excluded from normal serialization. The orchestrator wraps it in `SourceRichChunkingResult`, which serializes the source document plus source quality/findings/page completeness. This is essential for recovering extraction from JSON: original blocks survive the checkpoint instead of being replaced with chunk text or summaries.

Sources: [chunk guide](#chunks-guide), [chunk client](packages/chunk-embed/src/chunk_embed/client.py), [boundary implementation](packages/chunk-embed/src/chunk_embed/chunking.py), [conformance checks](packages/chunk-embed/src/chunk_embed/conformance.py), [source-rich adapter](packages/knowledge-orchestrator/src/knowledge_orchestrator/adapters.py).

<a id="7-create-governed-embeddings"></a>
### 7. Create governed embeddings

Embedding is optional until a workflow explicitly includes an embedding step and injects an `EmbeddingClient`. The product factory includes it. The built-in adapter creates one `EmbeddingInput` per chunk using `chunk.text`, chunk/source/generation IDs, exact spans and upstream provenance. It calls `aembed_documents` and returns `embed.result`.

The operation proceeds through policy admission, bounded batching, per-attempt authorization/capture, provider response validation and final acceptance. Validation checks the returned model identity, indexed cardinality/order, finite vector coordinates and consistent dimensions. Unknown dimensions are pinned by the first accepted real operation; later incompatible vectors fail.

`EmbeddingResult` retains vectors, input mappings, requested/reported model identities, representation profile, dimensions, usage, resolved configuration and provenance. The SDK does not write these vectors to a vector database as part of this operation.

There are two configuration paths:

- Direct `EmbeddingClient(config, ...)` construction performs no model discovery. The product factory uses this path.
- `from_config` / `afrom_config` can perform policy-checked advisory discovery. Discovery does not send a dummy embedding or silently select another model.

`GovernancePolicy()` denies remote processing. Remote calls need consent plus applicable current authority; nonempty provider/model allowlists constrain exact identities. The product creates matching allowlists from explicit clients/configuration. A gateway route can require separate host attestations for processor/region restrictions.

The outer orchestrator's `ExecutionPolicy` applies an additional check: a remote attempt's model and provider must each appear in its exact allowlist. Empty outer allowlists deny those attempts even if the embedding client's own policy admits them. When composing clients manually, configure both policy layers; the product factory does this for you.

Retries count actual invocations, including failures. Retryable HTTP statuses include 429, 502, 503 and 504. A timed-out request may already have executed remotely. Reported usage is retained when present; character counts are not converted into invented tokens or prices.

An optional embedding cache binds representation, purpose, dimensions and policy/scope identity. Cache reads still reauthorize and retain original-producer/new-consumer lineage. The cache is distinct from orchestration step checkpoints and extraction window checkpoints.

Sources: [embedding implementation](packages/chunk-embed/src/chunk_embed/embeddings.py), [provider transport](packages/chunk-embed/src/chunk_embed/providers.py), [governance](packages/chunk-embed/src/chunk_embed/governance.py), [cache](packages/chunk-embed/src/chunk_embed/cache.py), [embedding guide](#chunks-guide-embedding-configuration-and-deliberate-remote-use).

<a id="8-extract-entities-and-assertions"></a>
### 8. Extract entities and assertions

`ExtractionClient` reads a string, a `ChunkDocument`, or parser/chunk/pipeline output that preserves the original source blocks. A chunk result without retained original source cannot substitute generated summaries or embedding inputs as claim evidence.

The high-level execution path is:

1. Validate source/configuration, authorize current scope and establish producer identity.
2. Plan bounded windows over original source ranges and account for serialized request overhead.
3. Reuse eligible accepted checkpoints after validating source/dependency/configuration pins.
4. Execute unresolved windows through the selected strategy and shared governor.
5. Validate source evidence, endpoint references, literals and qualifiers.
6. Merge accepted windows in source order; mint generation-bound identities and retain coverage, metadata and provenance.
7. Return an `ExtractionResult`. Graph writing is an explicit subsequent operation.

<a id="81-what-is-extracted"></a>
#### 8.1 What is extracted

Entities retain labels, types and local mention support. Assertions have a subject, predicate and exactly one resource object or literal. Evidence spans retain exact original block locations. Qualifiers preserve polarity, modality, attribution, conditions, quantities and source time information. An ordinary extracted assertion remains a candidate; semantic assessment and host approval are separate records.

`ExtractionResult` includes the original document, entities, mentions, assertions, evidence, assessments, coverage, usage, stopping reason, resolved configuration, metadata and provenance. Structured extraction also adds `semantic_report`.

<a id="82-strategy-selection-changes-the-actual-work"></a>
#### 8.2 Strategy selection changes the actual work

| Strategy | Work | Interpretation |
| --- | --- | --- |
| `llm_joint` | Joint entities and relationships for each window | Grounded single-pass baseline without a separate verifier stage |
| `llm_staged` | Entities, then relationships, then verification | One assessment per accepted assertion |
| `agentic_deep` | Staged extraction plus bounded critique/tool actions | Default standalone strategy; additional bounded repair/context work |
| `structured` | Source catalogs, native candidates, generation, field checks, assessment, bounded repair and coverage | Current `from_env` product strategy |

Deep tool actions are limited to `inspect_neighbor`, `retrieve_terms`, `repair` and `reconcile`. Context extensions can select original ranges; they cannot introduce invented evidence. There is no unrestricted tool agent.

<a id="83-structured-extraction-in-detail"></a>
#### 8.3 Structured extraction in detail

The structured strategy aims to preserve one meaningful atomic relationship/value together with the context needed to interpret it.

- **Catalog and context:** Build bounded evidence catalogs from admitted source ranges, explicitly resolved references and applicable source context. Models select catalog IDs; the SDK computes exact original offsets.
- **Native candidates:** Supported native table layouts yield values with row, column, header, lexical value and available owner/caption context. Explicit numbered statements and selected prose quantities can also seed candidates. Native table candidates follow deterministic source checks; prose candidates pass the model assessment path.
- **Generation:** Request typed candidates for the primary source prose. Predicates have a controlled versioned vocabulary. Source-role guards reject invalid combinations rather than accepting a copied word as proof of a relationship.
- **Qualification and validation:** Preserve explicit numeric bounds, modality, local/section scope and conditions. Validate exact evidence and field support. Repeated symbols in different scopes remain distinct.
- **Assessment:** Assess subject, predicate direction, object/value, modality, scope, conditions and polarity. The response must cover exactly the required candidate IDs. A positive overall answer cannot override a failed required field check.
- **Repair:** Request complete candidate replacements, then reassess them. Batches contain at most four candidates; at most two semantic repair rounds run, regardless of a larger legacy repair setting.
- **Coverage:** Make a bounded omission pass over the final supported candidates. Recovered candidates go through the same validation/assessment process. This pass is not a guarantee of exhaustive recall.
- **Disposition:** Retain `supported`, `needs_review` and rejected histories with reasons, predecessor links and captured provider exchanges. OCR-only uncertainty, unresolved references or conflicting parameter values prevent unsupported automatic promotion.

Automatic admission also checks relation meaning independently of model agreement. Processing, bounds and limitations must match an unambiguous source-selected owner/value clause, including modality and hypotheses. Measurement roles must match native table evidence; definitions and capabilities require an explicit subject/operator binding. Factual descriptions remain scope rather than hypotheses. Unmatched interpretations stay reviewable, which deliberately reduces automatic recall. The [structured extraction guide](packages/entity-extract/docs/structured.md#independent-source-admission) documents these boundaries.

Durable validation checks repair-history content IDs, predecessor links, rounds and correspondence with the resulting claim. Report status accounts for claims, rejections, cells and completed windows; incomplete structured responses fail even if a legacy partial-result setting is enabled. Reference endpoints default to exact normalized identity, with explicit `contains` matching available for intentional word-level annotations.

Structured qualifiers add `context`, `field_support`, `scope_id` and `semantic_status` alongside the existing conditions. A numerical result can therefore retain its model, dataset, metric, unit and threshold. A theorem conclusion retains source hypotheses. Flattening these into an unconditional edge would lose meaning.

<a id="84-views-and-historical-grounding-paths"></a>
#### 8.4 Views and historical grounding paths

For structured results, `select_view(result, "supported")` and `select_view(result, "needs_review")` derive views while retaining original claim IDs and child provenance. Product loading maps these into the effective and unresolved files described below.

Historical strategies can use `QuoteGroundingProvider`: quote alignment or catalog selection locates support and restores exact offsets before strict validation. The product configuration model defaults `quote_grounding=True`; the current `from_env` structured profile explicitly sets it to `False`. Do not assume the old quote adapter wraps every product run.

An optional ontology supplies local versioned vocabulary guidance or strict membership constraints. Guidance allows explicit open terms; strict mode separates violations into findings. Ontology membership does not prove a relationship. Imports resolve only supplied local dependencies; ontology support is not required for open extraction.

Sources: [extraction client](packages/entity-extract/src/entity_extract/client.py), [structured runtime](packages/entity-extract/src/entity_extract/structured/runtime.py), [structured contracts](packages/entity-extract/src/entity_extract/structured/contracts.py), [structured guide](#extraction-structured), [grounding adapter](packages/entity-extract/src/entity_extract/grounding.py), [ontology guide](#extraction-ontology).

<a id="9-evaluate-the-resulting-knowledge"></a>
### 9. Evaluate the resulting knowledge

`knowledge-eval` evaluates saved knowledge without rerunning extraction. `from_extraction(result)` converts the actual result into a neutral `KnowledgeSnapshot`, preserving IDs, evidence, qualifiers, coverage, semantic metadata and producer history.

The product builder constructs an `EvaluationSuite` with three metrics, each requiring a minimum score of 1.0:

| Metric | Question it answers |
| --- | --- |
| `reference_integrity()` | Do endpoints/evidence references resolve and source ranges have valid bounds? |
| `source_span_fidelity()` | Do quoted strings match exact source ranges? |
| `processing_coverage()` | Were the explicitly declared processing units accepted? |

The evaluation must finish and pass. Its execution has a separate identity parented to the extraction producer. A complete extraction with claims is still rejected by the product builder if this evaluation fails.

```python
from entity_extract.knowledge_evaluation import from_extraction
from knowledge_eval import EvaluationCase, EvaluationSuite, KnowledgeEvaluator
from knowledge_eval.builtin import reference_integrity, source_span_fidelity
from knowledge_eval.contracts import Threshold


def check_result(result, evaluation_context):
    metrics = (reference_integrity(), source_span_fidelity())
    evaluator = KnowledgeEvaluator(
        EvaluationSuite(
            metrics=metrics,
            thresholds=tuple(Threshold(metric_id=m.definition.id, minimum=1.0) for m in metrics),
        )
    )
    return evaluator.evaluate(
        [EvaluationCase(id=result.id, snapshot=from_extraction(result))],
        context=evaluation_context,
    )
```

The caller supplies an `EvaluationContext` matching the producer's tenant/workspace/corpus. In an async application use `aevaluate`.

These structural scores do not measure whether all important facts were found or interpreted correctly. For that, supply versioned reference labels or structured reference cases for a reviewed scope. A product's `semantic_reference` binds cases to source SHA256 values and requires every case to pass before acknowledgment and success-manifest installation. It establishes only the declared reference scope.

Optional judges assess source support or meaning preservation against citations. They need an explicit provider, remote consent/current authority and bounded context. Their findings remain model assessments. Missing labels, unknown source text and zero denominators stay unassessed rather than being turned into passing scores.

For regression comparisons, `compare` checks matching input/label/scoring context before applying thresholds and allowed regression. Fixture-perfect results and same-model assessment cannot establish representative live quality.

Sources: [builder evaluation](packages/knowledge-orchestrator/src/knowledge_orchestrator/products/builder.py), [snapshot adapter](packages/entity-extract/src/entity_extract/knowledge_evaluation.py), [evaluator](packages/knowledge-eval/src/knowledge_eval/evaluator.py), [built-in metrics](packages/knowledge-eval/src/knowledge_eval/builtin.py), [evaluation guide](#evaluation-guide).

<a id="10-orchestrate-and-select-candidates"></a>
### 10. Orchestrate and select candidates

<a id="101-a-validated-dag-and-a-finite-recipe-catalog"></a>
#### 10.1 A validated DAG and a finite recipe catalog

`WorkflowDefinition` contains `StepSpec` nodes. Input references use `$source` or `step_id.port`; schemas and declared ports must agree with registered `StepPlugin` implementations. `after` adds ordering without passing data. Conditions can skip a node; a downstream consumer must explicitly permit a potentially missing input. Validation rejects unknown references, cycles, incompatible ports and unavailable required capture capabilities before execution.

The full default product workflow has these ports:

| Step | Input | Output |
| --- | --- | --- |
| `parse` | `$source` | `parse.result`: `ParseResult` |
| `chunk` | `parse.result` | `chunk.result`: `SourceRichChunkingResult` |
| `embed` | `chunk.result` | `embed.result`: `EmbeddingResult` |
| `extract` | `chunk.result` | `extract.result`: `ExtractionResult` |
| `evaluate` | `chunk.result`, ordered after embed/extract | `evaluate.evaluation`: orchestration `Evaluation` |

The local controller advances the DAG in topological order one step at a time. `RunBudget.concurrency` governs batch documents; it does not parallelize DAG nodes. Extraction windows and embedding batches have their own concurrency settings.

A `Recipe` supplies step-specific configuration overrides. The planner may select only configured, unused alternatives within the run's allowance. It cannot invent a new model/configuration. The product helper uses one recipe and no remediation wave; lower-level orchestration supports an explicit catalog and bounded corpus remediation.

<a id="102-the-accepted-state-machine"></a>
#### 10.2 The accepted state machine

```mermaid
stateDiagram-v2
    [*] --> Steps: start and capture
    Steps --> Steps: accept next step or checkpoint reuse
    Steps --> Evaluation: workflow outputs ready
    Evaluation --> Decision: accept candidate and evaluation
    Decision --> Apply: accept bounded planner decision
    Apply --> Steps: next configured recipe
    Apply --> Sinks: stop or review with candidate sinks
    Apply --> Done: stop or review without sinks
    Sinks --> Done: retain staging receipts
    Steps --> Suspended: uncertain external effect
    Sinks --> Suspended: uncertain sink acknowledgement
```

`plan` captures source/configuration hashes and component/policy pins without provider calls. `start` retains source/configuration capture, creates run metadata and returns a run ID. `advance`/`aadvance` accepts one phase under a lease/fence. `run`/`arun` starts and advances until a report. `resume`/`aresume` continues accepted state.

Each step loads inputs, validates schemas, checks reusable read checkpoints, captures resolved input/configuration, executes or reconciles the plugin, captures/validates output and accepts the output references with cursor progress. Checkpoint keys include plugin fingerprint, effective step configuration and encoded inputs. Required captures and durable output acceptance can block progress.

Evaluation accepts a candidate. The decision phase retains the planner input/decision; applying that accepted decision starts another recipe, stages sinks or finishes. Accepted candidate allowance and decisions survive interruption together. Work interrupted before acceptance may execute again.

Selection ranks eligible, error-free candidates by goal satisfaction, unmet required gates, diagnostics, provider attempts and configured recipe order. An earlier eligible result survives a later recipe regression or failure. That is why `selected` can coexist with partial execution.

<a id="103-read-every-status-independently"></a>
#### 10.3 Read every status independently

| Field | Values | Meaning |
| --- | --- | --- |
| `execution_status` | `complete`, `partial`, `failed`, `cancelled`, `suspended` | Whether bounded execution finished and whether effects are unresolved |
| `quality_status` | `provisional`, `assessed`, `qualified`, `failed` | Strength of selected candidate's evaluation evidence |
| `capture_status` | `complete`, `partial`, `unknown` | Availability/completeness of requested capture |
| `durability` | `memory`, `durable` | Run-store acceptance, independently of graph/file receipts |
| `ready_for_review` | Boolean | A selected candidate is available for explicit review |

`assessed` requires passing gates for every requested goal and all required gates. `qualified` additionally requires matching dataset identity and passing benchmark-basis gates for every goal and required gate. A dataset name or model confidence alone is insufficient. Partial extraction is ineligible unless `ProductSpec.allow_partial_outputs=True`; the high-level product builder still requires a complete extraction.

Sources: [core](packages/knowledge-orchestrator/src/knowledge_orchestrator/core.py), [decision acceptance](packages/knowledge-orchestrator/src/knowledge_orchestrator/decisions.py), [contracts and quality predicates](packages/knowledge-orchestrator/src/knowledge_orchestrator/contracts.py), [plugin validation](packages/knowledge-orchestrator/src/knowledge_orchestrator/plugins.py), [API reference](#orchestration-api).

<a id="11-build-and-consume-a-portable-product"></a>
### 11. Build and consume a portable product

<a id="111-the-live-api"></a>
#### 11.1 The live API

After supplying the environment values named in the repository's `.env.example`:

```python
from knowledge_orchestrator.products import (
    KnowledgeProductConfig,
    create_product,
    load_product_extractions,
    verify_product,
)


def build_live_product():
    config = KnowledgeProductConfig.from_env(".env")
    manifest = create_product(
        "documents",
        ".products/handbook",
        config=config,
        allow_remote=True,
        product_id="handbook",
    )
    verification = verify_product(".products/handbook", source_dir="documents")
    effective = load_product_extractions(".products/handbook")
    return manifest, verification, effective
```

Calling this function sends admitted content to the explicitly configured providers. `from_env` reads dotenv data; it never executes the file. Existing process variables win. It requires explicit completion/embedding model names, optionally reads embedding dimensions, and installs the selected API key in the process environment only when absent. The returned configuration does not carry the credential. The factory requires `allow_remote=True`; injected providers with unknown remote capabilities are treated conservatively.

For local or custom execution, inject `ProductClients(parser, chunking, embeddings, extraction)` with truthful provider capabilities. The checked-in complete example does exactly this. The builder trusts injected Python clients and does not mutate their selected policies.

<a id="112-the-builders-actual-sequence"></a>
#### 11.2 The builder's actual sequence

1. Reserve a sibling `.<output-name>.lock` using exclusive file creation.
2. Validate the input directory and an absent/empty output outside that input directory.
3. Resolve and preflight the bundled base plus configured domain ontology/shapes, then construct/inject clients, metadata-only monitoring, a memory audit sink, source synchronization and the explicit full workflow. The schema identity is a captured extraction dependency.
4. Capture a complete bounded inventory and read pending source events in source-key order.
5. For each event, call `plan_update` and `execute_update`; require a staged update and complete captured workflow.
6. Load the selected outputs. Require complete extraction with nonempty entities and assertions.
7. Evaluate the actual extraction and require all three structural metrics to pass.
8. Export captured source bytes, stage outputs, evaluation, projection, lineage, update receipts and protected captures.
9. For structured extraction, export supported/unresolved views and semantic decisions. Require supported claims; run any source-bound reference cases.
10. If explicitly configured, execute the separate automatic-review profile. It is disabled in the current `from_env` profile.
11. Project the effective extractions to qualified RDF, export schema inputs/mappings/reports, and require full SHACL Core conformance through pySHACL. Invalid shapes, engine failures and nonconformance prevent success and acknowledgments.
12. Bind the schema validation ID into source receipts, inventory artifact hashes and prepare `.manifest.pending`.
13. Acknowledge all source events with their processing/export receipts, then replace the pending manifest with `manifest.json` as the last success marker.

The return value is the mapping written to the final manifest. A failed workflow can retain diagnostic captures in `failed-runs/`; failed evaluation/reference runs can retain reports. A partial destination is not a completed product. Events are not acknowledged for failed processing/evaluation; the convenience host's source/run stores are process-local, so these pending facts are not a restart service.

Exporting files, acknowledging source metadata and renaming the final manifest are separate operations. There is no distributed transaction across them. A forced termination can leave a stale reservation lock or partial directory. Check that no writer remains before recovering that destination; successful nonempty products are never overwritten.

<a id="113-bundle-layout"></a>
#### 11.3 Bundle layout

```text
product/
  manifest.json
  observations.json
  audit.json
  semantic-reference.json                 # when configured
  schema/
    config.json
    base-ontology.ttl
    base-shapes.ttl
    domain-ontology.ttl
    domain-shapes.ttl
    ontology.ttl
    shapes.ttl
    knowledge.ttl                         # qualified claims and evidence
    mapping.json
    report.json
    report.ttl
    dependencies/                         # when configured
  documents/<document-id>/
    source.bin
    source-event.json
    parsed.json
    chunks.json
    embeddings.json
    extraction.json                      # original processing result
    evaluation.json
    graphrag.json                         # original lossless export
    update.json
    orchestration.json                   # protected payloads included
    lineage.json
    semantic-validation.json             # structured products
    validated-extraction.json
    unresolved-extraction.json
    validated-evaluation.json
    validated-graphrag.json
    semantic-reference-results.json      # when configured
    semantic-reference-evaluation.json    # when configured
```

Manifest artifact paths are relative, so a valid bundle can be moved. Hashes cover the listed artifact files; the manifest is the separate inventory/success marker. Product contents include original documents and provider payloads and should be stored as protected data.

<a id="114-load-the-intended-view"></a>
#### 11.4 Load the intended view

| Call | Result |
| --- | --- |
| `load_product_extractions(path)` | Verified effective view: structured supported output, bound legacy amendments, or original extraction |
| `load_product_extractions(path, view="candidates")` | Original processing results with available candidate/semantic diagnostics |
| `load_product_extractions(path, view="needs_review")` | Structured unresolved view; rejects products without that policy |

The loader verifies the bundle before loading. Reading `extraction.json` directly always gives the original processing receipt, which may differ from the effective knowledge view.

Legacy source-review products can retain host-supplied retain/exclude/add decisions through `apply_product_review`, exporting to a new destination with original artifacts preserved. Structured products instead bind correction to their extraction/repair policy; the verifier rejects a mixed structured-plus-legacy-amendment policy. Review and automatic support do not confer human or publication approval.

Sources: [builder](packages/knowledge-orchestrator/src/knowledge_orchestrator/products/builder.py), [configuration](packages/knowledge-orchestrator/src/knowledge_orchestrator/products/config.py), [structured export](packages/knowledge-orchestrator/src/knowledge_orchestrator/products/structured.py), [effective loader](packages/knowledge-orchestrator/src/knowledge_orchestrator/products/reviews.py), [product guide](#orchestration-products), [semantic review](#orchestration-semantic-review).

<a id="12-verify-a-product-without-model-calls"></a>
### 12. Verify a product without model calls

`verify_product(bundle, source_dir=None)` reloads exported evidence and checks relationships between artifacts. It makes no model requests and needs no environment file. It raises on invalid data; success returns `status="verified"`, document/artifact counts, observed model/usage details and applicable structured/review summaries.

Verification checks more than file hashes:

1. Require a supported nonempty manifest and consistent local/live markers.
2. Reject escaping, absolute, duplicate or symlink-dependent artifact paths. Require the actual file inventory to match declared artifacts exactly.
3. Verify every listed file's SHA256.
4. Check source bytes against the captured event hash/size, document IDs and parser source identity.
5. Reload canonical/parser/chunk models and revalidate exact chunk mapping, source quality/findings and retained source document equality.
6. Check vector count/order against chunk IDs and finite coordinate/dimension shape.
7. Reload complete extraction against the same source and validate grounding.
8. Import GraphRAG tables plus sidecar and require an exact extraction round trip.
9. Rebuild the evaluation snapshot and recompute structural metric scores, checking producer lineage and IDs.
10. Check orchestration report/capture inventories, every protected payload's hash/size, original captured bytes, configuration identity and equality between selected captures and exported outputs.
11. Check staged update and acknowledgment receipt identities and the presence of monitoring/audit evidence.
12. For structured products, reconstruct views and replay the recorded structured provider exchanges; for legacy review products, reconstruct amendments and their evaluations.
13. For schema-enabled products, reconstruct the qualified RDF graph/mapping from effective extractions and captured ontology inputs, check the declared schema protocol and receipt, and rerun the recorded pySHACL engine version. Historical products retain their original not-performed status; removing a schema marker cannot silently downgrade a new product.

When `source_dir` is provided, verification also requires matching original input bytes and the complete expected source-key set. Without it, the captured `source.bin` is the portable source authority. Verification does not rerun the original parser/provider; it cannot independently validate missing observations or determine that a self-consistent source interpretation is true.

An outer checksum change cannot hide many inconsistent edits because downstream relationships and scores are recomputed. There is no cryptographic publisher signature or independent trust anchor in this format: consistency verification does not authenticate the bundle's author or prove source semantics. Model replay reproduces recorded decisions using saved responses; it does not ask an independent model to adjudicate them again.

Sources: [verifier](packages/knowledge-orchestrator/src/knowledge_orchestrator/products/verification.py), [structured verification](packages/knowledge-orchestrator/src/knowledge_orchestrator/products/structured.py), [structured replay](packages/entity-extract/src/entity_extract/structured/replay.py), [tamper checks](packages/knowledge-orchestrator/tests/test_products.py), [structured product tests](packages/knowledge-orchestrator/tests/test_structured_product.py).

<a id="13-project-and-write-graphs"></a>
### 13. Project and write graphs

Projection and materialization are separate operations.

`ProjectionClient.project(result)` builds a graph-oriented view. `export_graphrag(...)` exports GraphRAG tables plus a lossless sidecar retaining canonical assertions, qualifiers, evidence and provenance. The sidecar is required for an exact extraction round trip; plain relationship tables can lose important context. The product builder exports these files without automatically writing an external graph.

`ExtractionClient.write(result)` / `awrite` explicitly materializes candidates into an injected graph backend. Available adapters include memory, Neo4j and FalkorDB. Candidate persistence does not itself approve assertions. Contextual/conditional assertions must retain their qualifiers rather than being flattened into unconditional positive shortcuts.

Before graph mutation, writing retains an immutable protected `WritePlan`: exact extraction, mutation/checksum manifest, operation IDs, baseline revision and applicable approval/partial-output choices. Actual graph operation markers/receipts establish materialization. A metadata observation alone does not prove the write happened.

For restart recovery, inject a durable plan store and require it explicitly. `recover_write` reads the protected plan under current authority, checks graph markers and resumes unresolved work with namespace coordination. `reconcile_write` observes actual markers. Abandonment records a host decision and preserves later reconciliation; it cannot roll back an already dispatched remote mutation.

`GraphStagingSink` lets orchestration stage candidates in a dedicated namespace with idempotency/reconciliation. Its default local bindings/write plans remain process-local unless the host provisions appropriate durable components. A durable graph server is not sufficient to make the whole workflow recoverable.

Sources: [projections](packages/entity-extract/src/entity_extract/projections.py), [projection guide](#extraction-projections), [write implementation](packages/entity-extract/src/entity_extract/writing.py), [materialization guide](#extraction-materialization), [staging sinks](packages/knowledge-orchestrator/src/knowledge_orchestrator/sinks.py).

<a id="14-process-updates-reuse-and-withdrawals"></a>
### 14. Process updates, reuse and withdrawals

The source-update coordinator binds authoritative source events to orchestration. It rechecks current registration/scope/source head and pins configuration/dependency revisions. `plan_update` makes no provider calls, but it records an accepted preview in the run store; it is not a purely stateless query.

```python
# `event` is an authoritative source event and `engine` has sources=sources injected.
plan = engine.plan_update(event, context=context)
update = engine.execute_update(plan, context=context)
# Inspect update.state, reason, run_id and affected dependencies before acknowledgement.
```

An unchanged-content event can reuse a staged baseline when producer/configuration pins and complete dependency facts match. Otherwise processing recomputes from the new captured bytes. If a prior extraction is available, the built-in extraction adapter can plan/extract incrementally and capture the reuse plan/change proposals.

Incremental window reuse requires exact source mappings, complete dependencies and matching computation behavior. Repeated text alone is not section identity. Changed model/prompt/policy/ontology/context or ambiguous source structure invalidates reuse. Opaque extensions conservatively force recomputation. Reused outputs are rebound to target-generation IDs and exact support; old producer calls are not counted as new usage.

Change proposals such as supersession/removal remain proposed. They do not automatically edit graph records or carry approval to new content. Some whole-generation upstream fingerprints invalidate all windows, so section-level savings are not guaranteed for every pipeline.

Deletion/revocation requires withdrawal rather than extraction. Dependency traversal is bounded and reports incomplete impact; the coordinator blocks incomplete impact instead of silently rebuilding a subset. A host withdrawal handler must return an actual `serving_denied=True` receipt. An empty source outbox or a local tombstone does not by itself remove an item from an external serving index. External downstream dependencies also need a host rebuilder.

Sources: [update coordinator](packages/knowledge-orchestrator/src/knowledge_orchestrator/updates.py), [dependency index](packages/knowledge-orchestrator/src/knowledge_orchestrator/dependencies.py), [incremental implementation](packages/entity-extract/src/entity_extract/incremental.py), [incremental guide](#extraction-incremental), [update tests](packages/knowledge-orchestrator/tests/test_source_updates.py).

<a id="15-capture-monitoring-audit-and-authority"></a>
### 15. Capture, monitoring, audit and authority

<a id="151-four-kinds-of-retained-information"></a>
#### 15.1 Four kinds of retained information

| Mechanism | Contents | Failure/ownership semantics |
| --- | --- | --- |
| Monitoring | Sanitized bounded operational facts, timings, counts, IDs, usage when exposed | Best effort; host explicitly starts exporters |
| Audit | Immutable event/action/outcome records and accepted persistence receipts | Required audit failure blocks the relevant acceptance |
| Provenance | Producer identities, source/derivation links, accepted/rejected decisions, known gaps | Describes evidence and completeness independently of approval |
| Protected capture | Original bytes, resolved configuration, inputs/outputs, provider bodies and decisions | Artifact retention/authorization governs reads and recovery |

Logging a success does not substitute for an audit checkpoint. A provenance hash does not retain its payload. Capturing payloads does not make a process-local run store durable. Each mechanism answers a different operational question.

Full orchestration capture is the default. `CapturePolicy` can exclude kinds, require particular kinds, redact fields and set expiry/size bounds. Required missing captures block acceptance. `capture_manifest` projects current availability; `get_report` can show partial capture after expiry/deletion without rewriting accepted history. `purge_captures` records deletion intents and tombstones after acknowledged removal. Physical backups/retention remain host concerns.

SDK HTTP providers can expose raw HTTP plus normalized request/response capture. An arbitrary injected provider may expose less. Capability declarations are host contracts; they cannot prove trusted custom Python reported every transport byte. Provider bodies go to protected capture, never monitoring events.

<a id="152-provider-attempt-governance"></a>
#### 15.2 Provider attempt governance

`monitoring_audit.attempts` supplies context-local hooks. The orchestrator installs an observer around governed operations. Before each actual provider attempt it authorizes current identity, checks consent/allowlists/deadline, reserves attempt/cost capacity and creates an attempt identity. Completion/error and protected payload observations link to that invocation. A custom provider must use the same hooks to participate correctly.

Retries and failed invocations consume attempt capacity. Tool observation capture does not invent an extra provider call. `usage` contains exposed provider facts; unknown usage/cost remains unknown. Setting `max_spend` requires a host-supplied conservative reservation estimator at construction; the SDK contains no implicit price table.

<a id="153-the-host-supplies-authentication-and-access-policy"></a>
#### 15.3 The host supplies authentication and access policy

Tenant/actor/workspace IDs are provenance labels supplied by a trusted caller. They are not authentication. Host callbacks authorize source reads, execution, attempt admission, acceptance, artifact/lineage/export reads and sink writes. Omitted callbacks use trusted local-host semantics. Shared services must derive scope from their real authenticated session and inject current policy.

Serialized configuration cannot import arbitrary executable plugins and rejects common credential keys. Registered Python plugins/callbacks/providers are trusted code; the SDK is not their sandbox. A source reference or content hash never grants access.

Sources: [capture](packages/knowledge-orchestrator/src/knowledge_orchestrator/capture.py), [step context and attempt observer](packages/knowledge-orchestrator/src/knowledge_orchestrator/context.py), [attempt hooks](packages/monitoring-audit/src/monitoring_audit/attempts.py), [monitoring/audit reference](#monitoring-api), [provenance](packages/chunk-embed/src/chunk_embed/provenance.py).

<a id="16-durability-cancellation-and-recovery"></a>
### 16. Durability, cancellation and recovery

The convenience product builder uses process-local source/run/audit stores and exports files. Its manifest explicitly records `exported_files_with_process_local_state`. Those files preserve results and recorded history; they do not provision an orchestration recovery service.

Different components need different durable stores:

| State | Default | Durable integration |
| --- | --- | --- |
| Source inventory/outbox/leases | `MemorySyncStore` | `PostgresSyncStore` or host ledger |
| Captured source bodies | Source `MemoryArtifactStore` | Source `FileArtifactStore` or host adapter |
| Orchestration cursor/candidates/decisions | `MemoryRunStore` | `PostgresRunStore` |
| Protected run payloads | Orchestrator `MemoryArtifactStore` | Orchestrator `FileArtifactStore` or host adapter |
| Extraction accepted windows | Memory checkpoint store | PostgreSQL/host-ledger checkpoint adapters |
| Graph write plans/coordination | Memory/per-client plans | Durable write-plan store and namespace coordinator |
| Audit/provenance persistence | Returned/memory evidence | Explicit PostgreSQL sink or host adapter |

The two packages' artifact stores have different contracts despite sharing class names. Wire them to their owning subsystem. Constructors do not initialize database schemas; `initialize()` or packaged migrations are explicit deployment actions. Durable source metadata rejects memory-only source bodies. Durable orchestration requires full capture, a durable artifact store, explicit positive capture retention and stable callback/component revisions.

Lease ownership and monotonically fenced acceptance prevent a stale worker from committing progress. Recovery compares captured source/configuration/plugin/policy pins before continuing. Accepted read-step checkpoints can skip repeated work when the retained unredacted output is available. Accepted extraction windows are a separate reuse boundary. Missing or expired payloads can make recovery impossible even if metadata survives.

An external side effect needs idempotency/reconciliation. If execution may have written remotely but no reliable acknowledgment exists, the controller suspends with an uncertain effect instead of blindly trying another recipe. Provider requests interrupted before acceptance can repeat and incur charges; exactly-once remote execution is not promised.

Cancellation boundaries differ:

- Parser cancellation supervises and cleans up killable worker processes.
- Native HTTP embedding uses cancellable async transport; cancellation cannot undo a request already accepted remotely.
- Orchestrator cancellation fences further result acceptance; arbitrary synchronous code already running in a thread may continue.
- `SyncClient.async_once` runs capture in a thread; cancelling the await does not automatically stop the in-flight capture.

Use async APIs inside an event loop. Synchronous facades generally run their own loop and reject nested use. Batch iterators yield document results, not partially validated pages/chunks/tokens. Orchestrator async batches yield completed reports; its sync facade collects before yielding. Batch recovery uses a sealed manifest and existing batch ID.

`TemporalExecutor` dispatches the same accepted core state machine through explicit workers/resource queues. It requires durable core stores. Protected payloads stay outside Temporal workflow history. Hosts own client/worker lifecycle and authorization; Temporal retries do not turn provider side effects into exactly-once execution.

Sources: [run stores](packages/knowledge-orchestrator/src/knowledge_orchestrator/stores.py), [capture stores](packages/knowledge-orchestrator/src/knowledge_orchestrator/capture.py), [Temporal integration](packages/knowledge-orchestrator/src/knowledge_orchestrator/temporal.py), [batch implementation](packages/knowledge-orchestrator/src/knowledge_orchestrator/batch.py), [checkpoint storage guide](#extraction-storage), [decision recovery tests](packages/knowledge-orchestrator/tests/test_decision_recovery.py).

<a id="17-configuration-profiles-and-budgets"></a>
### 17. Configuration profiles and budgets

There are multiple layers of defaults. Calling `ExtractionClient()` is different from constructing `KnowledgeProductConfig` directly, and both differ from `KnowledgeProductConfig.from_env`. Inspect `resolved_config` when diagnosing a run.

| Limit/selection | Core/standalone default | Current `from_env` product profile |
| --- | --- | --- |
| Workflow | Parse, chunk, structural evaluation | Parse, chunk, embed, extract, structural evaluation |
| Orchestrator recipes | Up to 3 allowed; catalog contains one baseline by default | One recipe, no remediation wave |
| Outer deadline | 900 seconds (`RunBudget`) | 2,400 seconds |
| Outer provider attempts | 256 | 1,024 |
| Extraction strategy | `agentic_deep` | `structured` |
| Extraction document cap | 128,000 characters / 512,000 bytes | 256,000 characters / 1,024,000 bytes |
| Extraction windows | 10,000 characters / 40,000 bytes, at most 64 | 6,000 characters / 24,000 bytes, at most 128 |
| Extraction concurrency | 2 windows | 4 windows |
| Extraction deadline / request timeout | 300 / 60 seconds | 1,800 / 180 seconds |
| Extraction calls / attempts | 128 / 2 | 768 / 2 |
| Serialized extraction request caps | 64,000 codepoints / 256,000 bytes | 128,000 codepoints / 512,000 bytes |
| Configured semantic repairs | 1 | 2; structured runtime caps at 2 |
| Embedding deadline / attempts | 60 seconds / provider default | 180 seconds / 2 |
| Parser route | Auto, qualification required, partial disallowed | PyMuPDF layout, qualification not required, partial allowed |
| Automatic legacy source review | Only when explicitly configured | Disabled (`None`) |
| Legacy quote grounding wrapper | Product config defaults to enabled | Disabled for structured profile |

Direct `KnowledgeProductConfig` defaults its outer deadline to 1,800 seconds and attempts to 256. Its nested dictionaries are overrides, not the entire current recommended profile. The parser's partial opt-in does not guarantee product acceptance: workflow/source checks and structured handling still decide eligibility. In particular, only mechanically complete OCR warning cases enter the special reviewable-source path; arbitrary parse errors do not become complete evidence.

All size units are actual bytes or Unicode characters/codepoints as labeled. They are not token limits. Request overhead, response reserve, per-stage admission, outer capture bounds and provider limits apply together. The default orchestration capture limit is 64 MiB per artifact; source SDK and parser limits are separate, so the smallest applicable bound wins. Raising only the outer deadline does not raise extraction's internal budget.

Extraction reserves mandatory-stage transport capacity before optional work; transport retries and semantic repairs are separate controls. Custom providers must expose actual attempt hooks for outer bounds to account for their requests. No budget manufactures an absent recipe or an unknown price.

Sources: [product profile](packages/knowledge-orchestrator/src/knowledge_orchestrator/products/config.py), [run/capture defaults](packages/knowledge-orchestrator/src/knowledge_orchestrator/contracts.py), [extraction defaults](packages/entity-extract/src/entity_extract/config.py), [parser defaults](packages/document-parser/src/document_parser/config.py), [embedding defaults](packages/chunk-embed/src/chunk_embed/embeddings.py).

<a id="18-extension-points-and-ownership"></a>
### 18. Extension points and ownership

| Need | Extension point | Contract to preserve |
| --- | --- | --- |
| Another source system | Connector and source stores | Honest listing/absence, captured bytes, fenced metadata acceptance |
| Another parser | `ParserRegistry.register` | Serializable worker plugin, truthful capabilities, canonical evidence, validation |
| Another boundary planner | `ChunkerRegistry.register` | Exact source ranges and hard size limits |
| Another embedding backend | Injected embedding provider | One actual attempt per call, indexed response shape and truthful identity |
| Another extraction backend | `complete_json` provider | Capabilities, typed wire output, original evidence, attempt/capture hooks |
| Domain-specific scoring | `FunctionMetric` or metric protocol | Stable definition/revision, explicit prerequisites and item observations |
| Another workflow stage | `StepPlugin` | Declared schemas/ports, stable revision/configuration pins, capture/effect semantics |
| Another selection strategy | Evaluator/planner/selector callbacks | Existing eligible candidates and configured recipes; durable revision pins |
| External candidate destination | Staging sink | Stable ID/revision, receipt, idempotency and reconciliation |

Executable extensions are explicitly registered in trusted Python. Configuration names those registrations; it does not dynamically import code. A custom schema validator must return exactly `True` or raise. A plugin's output mapping must match declared ports exactly. Mark behavior/configuration changes with new pins so recovered work cannot silently change meaning.

Most SDK clients have no uniform `close()` or context-manager protocol. The host owns injected streams, HTTP/service clients, database engines, graph connections, workers and exporters. Parsing closes its workers; built-in embedding HTTP transport closes request clients. Telemetry `bootstrap` is an explicit owner and exposes flush/shutdown. Resource ownership should be part of the application's composition, alongside authority and durability choices.

Sources: [plugin API](packages/knowledge-orchestrator/src/knowledge_orchestrator/plugins.py), [provider protocols](packages/entity-extract/src/entity_extract/providers.py), [embedding providers](packages/chunk-embed/src/chunk_embed/providers.py), [custom metrics](#evaluation-guide-external-knowledge-and-custom-metrics), [telemetry lifecycle](#monitoring-api-exporter-startup-and-ownership).

<a id="19-troubleshooting-and-verification"></a>
### 19. Troubleshooting and verification

Follow retained evidence from the nearest failing boundary. Start with the run/update report, then the protected capture and source quality, then independent evaluation and effective semantic view.

| Symptom | Inspect | Typical explanation / next step |
| --- | --- | --- |
| Default run is `complete/provisional` | Product goals and evaluation gates | Native workflow has no semantic goal evidence; supply relevant evaluation |
| No remote request occurred | Included workflow steps, injected clients, policy | Client injection alone does not add a step; admission can fail before I/O |
| `policy_denied` or admission failure | Current host authority, consent, exact identities, capture | Resolve actual denial before retrying |
| Parser reports unavailable engine | Registry, extra, selected profile/version/assets | Installation and qualification are independent |
| Text bytes rejected | Actual media type | Supply `text/plain` at the standalone parser boundary |
| Evidence offset/literal rejected | Whole original block and admitted ranges | Offsets must be original codepoints; copied text must be exact |
| Embedding mismatch | Indexed responses, reported model/aliases, dimensions | Use one compatible representation; do not mix dimensions/models |
| Budget exhausted | Outer attempts/deadline plus inner calls/request sizing | Failed retries count; tune the limiting layer or split input |
| No supported structured output | `semantic-validation.json`, unresolved view and raw captures | Required source/field support failed; inspect scope/conditions and responses |
| Product directory lacks manifest | Failed-run captures, evaluation/reference reports and `schema/report.json` or `schema/failure.json` | Processing, semantic/reference checks or SHACL validation did not complete successfully |
| SHACL nonconformance | Qualified graph, shapes, field/evidence mapping and normalized/RDF reports | Fix the actual claim or additive domain constraints; conformance does not establish source truth |
| Output is already in use | Sibling reservation lock and active writer | Avoid concurrent writers; investigate stale locks after interruption |
| Selected outputs unavailable | Capture expiry/deletion/redaction and run ID/tenant | Live objects do not bypass capture authorization/retention |
| Resume revision mismatch | Workflow, policy, plugin and callback pins | Reconstruct matching dependencies or start an explicitly new run |
| Run is suspended | `uncertain_effects`, protected intents and external receipts | Reconcile actual external state before any redispatch |
| Deleted source still served | Withdrawal receipt and external serving layer | Host must enforce serving denial and acknowledge it |
| Rehashed export still rejected | Selected capture equality, snapshot, replay and sidecar | File hashes are only one layer of verification |

Useful repository commands:

```sh
# Focus on the complete product journey and offline verifier.
.venv/bin/python -m pytest -c pyproject.toml \
  packages/knowledge-orchestrator/tests/test_products.py \
  packages/knowledge-orchestrator/tests/test_product_example.py \
  packages/knowledge-orchestrator/tests/test_structured_product.py

# Broader development checks and independent package builds.
make lint typecheck test-unit
make build
```

PostgreSQL tests require an explicitly configured disposable `KDOCS_TEST_POSTGRES_URL`; Temporal/S3 integrations have separate opt-ins and services. Read skipped reasons. Fixture/injected transport tests establish implementation behavior, while live model quality, deployment capacity and crash recovery under the real host require their own measured evidence.

<a id="20-source-reading-map-and-glossary"></a>
### 20. Source reading map and glossary

Read these in order for the complete journey:

1. [Product example](packages/knowledge-orchestrator/examples/create_knowledge_product.py): concrete caller composition.
2. [Product builder](packages/knowledge-orchestrator/src/knowledge_orchestrator/products/builder.py): capture, workflow, evaluation, export and acknowledgment order.
3. [Built-in adapters](packages/knowledge-orchestrator/src/knowledge_orchestrator/adapters.py): exact types and source preservation between SDKs.
4. [Core](packages/knowledge-orchestrator/src/knowledge_orchestrator/core.py) and [decisions](packages/knowledge-orchestrator/src/knowledge_orchestrator/decisions.py): fenced execution and candidate selection.
5. [Extraction client](packages/entity-extract/src/entity_extract/client.py) and [structured runtime](packages/entity-extract/src/entity_extract/structured/runtime.py): windows, source-grounded candidates and bounded repair.
6. [Product verifier](packages/knowledge-orchestrator/src/knowledge_orchestrator/products/verification.py): the bundle's executable consistency contract.
7. [Core safety tests](packages/knowledge-orchestrator/tests/test_core_safety.py), [product tests](packages/knowledge-orchestrator/tests/test_products.py) and [structured product tests](packages/knowledge-orchestrator/tests/test_structured_product.py): failure and tampering examples.

| Term | Meaning in this repository |
| --- | --- |
| Canonical document | Ordered source-derived blocks with available pages, tables and evidence |
| Grounding | Binding fields and claims to admitted exact source support |
| Assertion | A subject/predicate/object-or-literal claim with qualifiers and evidence |
| Candidate | Proposed knowledge or a retained recipe output awaiting further evaluation/review |
| Supported | Structured source/field checks or model assessment admitted the claim under that policy |
| Coverage | Acceptance of declared processing units; it is not semantic recall |
| Recipe | A configured alternative containing per-step overrides |
| Gate | An evaluation condition with category, pass/unknown state and evidence basis |
| Qualified | Matching dataset and passing benchmark gates for all required goals/gates |
| Capture | Protected retained execution payloads and their availability records |
| Provenance | Causal producer/consumer history, identities and explicit gaps |
| Audit | Immutable checkpoint records with explicit persistence semantics |
| Checkpoint | Accepted reusable work; distinguish source progress, run steps and extraction windows |
| Fence | Ownership token checked when accepting metadata/progress |
| Staged | Candidate processing/storage outcome, before a host publication decision |
| Product ontology | Declared classes and relationships used to describe product entities and claims |
| Product shapes | Declared constraints on entities, claims and evidence relationships |
| Shape conformance | Whether the declared graph satisfies its product shapes, separately from factual accuracy and approval |
| Domain schema | Caller ontology and shapes that specialize the shared product contract |
| Effective view | The verified view a consumer should load under the product's bound policy |
| Receipt | Evidence of an observed accepted outcome at one specific boundary |



## Part II — Package reference

The following chapters include the package guides and detailed API references in full. Repeated examples are independent recipes unless they explicitly share prior setup.


<a id="sources"></a>
## 21. Source capture and synchronization


<a id="sources-guide"></a>
### Guide and contracts

<a id="sources-guide-source-synchronization-sdk-guide"></a>

<a id="sources-guide-purpose-and-installation"></a>
#### Purpose and installation

`knowledge-sources` captures observed source bytes into immutable artifacts, maintains a resumable inventory and emits ordered `SourceChangeEvent` values. Its finite calls are suitable for host jobs, requests or command-line programs. It does not run a scheduler or decide whether downstream knowledge is approved or published. See [product integration](#orchestration-products) for composition with the other SDKs.

Python 3.11+ is required. Core dependencies are Pydantic 2, `monitoring-audit` and `chunk-embed`. From the repository root, install sibling local projects together as shown in the README when no published distributions are available. Extras are `s3` (boto3 1.35–<2), `postgres` (SQLAlchemy 2–<3 and psycopg binary 3.2–<4) and `dev` (pytest, ruff, mypy, build). Filesystem operation needs no S3 or SQL dependencies.

`client` owns sync/replay/acknowledgment; `contracts` defines immutable metadata; `connectors` implements filesystem/S3 listing and capture; `artifacts` stores captured bodies; `stores` owns atomic metadata/leases; `postgres` implements durable metadata. Public imports are listed in `knowledge_sources.__all__`. Optional libraries are used when their adapters are selected; import and construction perform no service discovery or migration. Monitoring uses an injected or existing monitor; OpenTelemetry exporter startup remains explicit host configuration.

<a id="sources-guide-context-registration-and-budgets"></a>
#### Context, registration and budgets

`SyncClient(*, store=None, artifact_store=None, connectors=None, authorizer=None, monitor=None)` defaults to `MemorySyncStore` plus `MemoryArtifactStore`. There is no global client or hidden background loop. `register(registration, *, context)` and `sync_once(source_id, *, context, limits=None)` validate the corresponding Pydantic contract or dictionary. Contracts are frozen, reject unknown fields and reject nonfinite numeric values.

`SyncContext` requires nonempty `tenant_id` and `actor_id` (maximum 128 characters). `workspace_id="default"`, `corpus_id="default"`, `policy_revision="trusted-host-v1"`. These labels describe the execution scope; an authenticated host supplies authority. When provided, `authorizer(action=..., target=source_id, context=...)` must return exactly `True`. Actions include `source.register`, `source.read`, `source.sync`, `source.accept`, `source.events`, `source.revoke` and `source.acknowledge`. Sync/acceptance recheck current host policy rather than treating initial registration as perpetual consent.

`SourceRegistration` fields:

| Field | Meaning / default |
| --- | --- |
| `id` | Required source ID, 1–128 characters |
| `kind` | Required `"filesystem"` or `"s3"` |
| `location` | Required absolute filesystem root, or bucket name without slash/colon |
| `prefix` | `""`; S3 key prefix; forbidden for filesystem registrations |
| `revision` | `"1"`; changed registration values need a new revision |
| `enabled` | `True`; disabled sync returns `state="disabled"` |

Registration resolves a host-chosen filesystem root alias once and returns the canonical registration. Use that returned value when constructing an injected connector. The root or bucket/prefix and workspace/corpus scope cannot be retargeted under the same source ID. Create another registration for a new location. A scan pins the registration revision; changing it mid-scan prevents continuation until the pinned configuration is restored. This prevents mixing inventories from different configurations.

`SyncLimits` values bound each finite call:

| Field | Default / bounds |
| --- | --- |
| `max_entries` | 100, range 1–10000; paged observation/work budget |
| `max_source_bytes` | 52428800 (50 MiB); one captured source |
| `max_capture_bytes` | 209715200 (200 MiB); aggregate capture budget |
| `max_seconds` | 30 seconds, >0 to 3600; checked between work/chunks |
| `lease_seconds` | 120 seconds, >0 to 7200; renewable ownership |

Bytes are actual streamed bytes, not token estimates. Directory entries also consume observation work. A call is not a frozen source snapshot. Set connector I/O timeouts separately because a deadline check cannot interrupt a host library blocked inside a read.

<a id="sources-guide-finite-scans-and-typed-results"></a>
#### Finite scans and typed results

`sync_once` begins a new scan when no scan exists or the prior one completed; otherwise it resumes listing/reconciliation/retry work. `SyncReport` contains `source_id`, `scan_id`, `state` (`partial`, `complete`, `disabled`), `inventory_complete`, per-call `events`, bounded `failures`, `observed`, `captured_bytes`, `durability` (`memory`/`durable`) and `continuation`. An inventory may be complete while capture retries remain pending. `continuation=True` means work remains, not that immediate retry will resolve an unavailable source.

For a local finite input, resume while continuation is true and there are no unresolved failures. A production scheduler should apply its own bounded retry/backoff policy for failures rather than spin on a missing root or denied object. `checkpoint(source_id, context=...)` returns `None` before work, then `SyncCheckpoint` with scan ID, phase (`listing`, `reconcile`, `complete`), event sequence and pinned registration revision. It is an observation of stored progress, not a cursor callers edit.

`async_once` (spelled exactly this way) is the async wrapper:

```python
# Inside an async function, after registration:
# report = await client.async_once("policies", context=context)
```

It runs the finite operation in a worker thread. Cancelling the awaiting task does **not** stop an in-flight capture; the worker retains ownership until completion or loss of its fence. There is no async event generator or continuous watch API. Hosts choose scheduling and concurrency. A second worker for the same tenant/source encounters `LeaseBusy`; a stale worker cannot accept metadata after `FenceLost`. These exceptions are available in `knowledge_sources.stores`.

Connectors stream byte chunks during capture, but `artifact_store.read(...)` returns a complete verified byte string. The default memory implementation retains bodies and metadata in process, so use bounded datasets. PostgreSQL pages inventory work without loading the whole inventory; one returned listing page/report/event page is still materialized.

<a id="sources-guide-events-identities-and-downstream-acknowledgment"></a>
#### Events, identities and downstream acknowledgment

`SourceChangeEvent` includes `id`, `tenant_id`, `source_id`, monotonic per-source `sequence`, `key`, `document_id`, `lifecycle_id`, `version`, `action`, `content_changed`, current/previous artifact, upstream revision, media type, registration revision and workspace/corpus/policy scope. Actions are `added`, `updated`, `deleted`, `revoked`. Added/updated events require an acknowledged captured artifact. Deleted/revoked events may have no current artifact; branch on action before reading a body.

An edit keeps `document_id` and lifecycle while incrementing the event version. Delete/recreate, including identical bytes at the same path, starts a new document identity. A rename/move is a deletion plus creation; two keys with equal content do not share logical identity. A changed upstream version can produce an `updated` event with `content_changed=False`. Byte SHA256, listing revision, actually captured storage VersionId, lifecycle/version, registration revision and execution observation are different concepts.

`event.source_record()` projects the shared `chunk_embed.provenance.SourceRecord` using the existing event/document identities; it does not recapture content or claim complete downstream processing. Capture metadata and source IDs do not grant content access. The source SDK returns reports/events rather than automatically constructing a parser's `ProvenanceBundle`.

Read outstanding work through `pending(source_id, *, context, after=0, limit=100, withdrawals_only=False)`. `after` is an exclusive **event sequence**, not a list offset. Pages are bounded to 1–10000 rows. Acknowledged history cannot hide an earlier unacknowledged item because the pending outbox is separately stored. Use `withdrawals_only=True` to prioritize unresolved deletion/revocation events.

After a real host-owned downstream outcome, call `acknowledge(event, *, context, receipt=...)`. Identical repeated receipt is idempotent; a conflicting receipt or modified event fails. Receipt must be serializable and free of secrets/content. Acknowledgment removes pending/withdrawal work but preserves immutable event history. An empty pending page does not itself prove successful serving withdrawal.

To pass captured bytes to the parser, explicitly read the artifact and bind logical/source identity:

```python
from document_parser import ExecutionContext, ParserClient


# `client`, `context` and an added/updated `event` come from a completed capture.
def parse_captured_event(client, context, event):
    payload = client.artifact_store.read(event.artifact, tenant_id=context.tenant_id)
    return ParserClient().parse(
        payload,
        media_type=event.media_type or "text/plain",
        document_id=event.document_id,
        source_records=(event.source_record(),),
        context=ExecutionContext(
            tenant_id=context.tenant_id,
            actor_id=context.actor_id,
            workspace_id=context.workspace_id,
            corpus_id=context.corpus_id,
        ),
    )
```

The fallback media type above is appropriate only when the host knows its input is text; select the actual type for unknown binary formats. Parser provenance keeps absent upstream observations explicit. The [offline integration example](packages/knowledge-sources/examples/offline.py) also shows staged orchestrator updates; native preparation makes no model requests. Embedding/extraction need explicitly configured clients and policies. Hosts own downstream activation and withdrawal, and repeated execution after interruption remains possible.

<a id="sources-guide-filesystem-and-safe-deletion"></a>
#### Filesystem and safe deletion

Filesystem capture excludes symlinks. It opens root components/descendants relative to retained directory descriptors with no-follow semantics, preventing later ancestor symlink substitution from escaping the registered root. Captures check source metadata before/after streaming and hash actual bytes, including reconciliation when size/mtime are unchanged. Traversal resumes by directory offsets; concurrent directory modifications may only appear next cycle.

Deletion requires completed inventory traversal **and** a targeted current absence check. Truncated/failed listing, root failure, forbidden reads, symlink changes and timeout are uncertainty, not proof of deletion. Failed captures retain retry state; a never-captured source that disappears records a loss issue rather than fabricated bytes. `revoke(source_id, key, *, context)` explicitly denies an observed live source without deleting upstream content or physically erasing captured history. Repeated revocation is idempotent for the existing live lifecycle. Historical denial is not lifted by recreation.

Filesystem protections rely on supported host descriptor/no-follow primitives. The SDK does not translate filesystem or S3 ACLs into end-user entitlements. Use the live authorizer and protect artifact storage separately.

<a id="sources-guide-durable-stores-s3-and-extension-interfaces"></a>
#### Durable stores, S3 and extension interfaces

Durability requires both `PostgresSyncStore(host_engine)` and a durable artifact store such as `FileArtifactStore(directory)`. A durable metadata store paired with a memory artifact store is rejected. File artifacts use tenant-scoped content addressing, bounded copying, SHA256, temporary files, file/directory fsync and atomic replacement. Reads verify tenant fingerprint, size and digest. Hash-based paths are isolation checks, not encryption. Hosts provision filesystem permissions, encryption, retention and backup; stored bytes can be sensitive.

Call `store.initialize()` explicitly during deployment, or apply the package [migration](packages/knowledge-sources/migrations/001_sources.sql). No constructor runs DDL. `LedgerSyncStore` can use an existing host ledger engine; the table still owns source metadata only. PostgreSQL transactions serialize short metadata operations per tenant/source using advisory locks; external I/O happens outside those transactions. Renewable leases/fences prohibit stale acceptance. Cursor progress cannot pass an unrecorded capture or durable retry. Crashes may leave unreferenced blobs; a blob alone is not accepted inventory. PostgreSQL keys over 1500 UTF-8 bytes fail explicitly and remain unresolved.

For S3, construct a host-configured boto3 client and inject `S3Connector(registration, client=...)` through `connectors={registration.id: connector}`. The host owns credentials, endpoint, retry/timeouts, TLS/encryption and the client's lifetime. No connector client is created implicitly. The adapter uses `list_objects_v2`, `head_object` and conditional `get_object`; it pins a HEAD-observed VersionId when available, verifies ETag/version/length and hashes returned bytes. ETag is not a content hash. Unversioned reconciliation rehashes content. List/HEAD timestamp precision can differ, and listing is not a point-in-time bucket snapshot. A 403 is never absence. The package's MinIO reference stack is the qualified service; evaluate other S3-compatible endpoints for these operations and semantics.

A custom connector supplies `registration`, `list_page(cursor, *, limit, directory="") -> ListingPage`, `capture(entry) -> iterable[bytes]`, and `exists(key) -> bool`; optional `prepare_capture(entry)` binds stronger validators before capture. False absence is a deletion risk, so raise on uncertainty. Artifact adapters supply `durable`, `put_stream(chunks, *, tenant_id, max_bytes) -> SourceArtifact` and `read(ref, *, tenant_id) -> bytes`. Metadata adapters must implement transactional `get`/`put`/`delete`/ordered `page`, claim/renew/release and fenced transactions with the actual atomicity guarantees. Declaring `durable=True` is a host contract, not an SDK durability test.

No SDK-wide close protocol is provided. Operations close their own directory descriptors and S3 response bodies. Hosts close injected service clients and dispose SQLAlchemy engines after their work completes.

<a id="sources-guide-verification-and-troubleshooting"></a>
#### Verification and troubleshooting

Run from the repository root:

```sh
python -m pytest -c pyproject.toml packages/knowledge-sources/tests
python -m build --wheel --outdir dist/knowledge-sources packages/knowledge-sources
```

Default tests exercise local behavior and injected service responses. MinIO integration is explicitly enabled with `KDOCS_SOURCE_S3_INTEGRATION=1` and host-provisioned test configuration; do not point disposable tests at production buckets. For repeated partial reports, inspect failures/checkpoint, restore source availability and retry with a host backoff policy. For scope mismatch, use the original context or a new registration. For lease failures, bound blocking I/O relative to renewal rather than running concurrent workers on the same source. For a parser rejecting source artifact references, read this SDK's bytes explicitly: `SourceArtifact.size_bytes` is not the parser artifact-reader reference's `size` interface.

<a id="parser"></a>
## 22. Document parsing


<a id="parser-guide"></a>
### Inputs, engines, evidence and configuration

<a id="parser-guide-document-parser-sdk-guide"></a>

<a id="parser-guide-package-boundaries-and-installation"></a>
#### Package boundaries and installation

`document-parser` captures one local source, profiles its format, selects a registered engine, validates its canonical document and returns execution evidence. It does not schedule ingestion or publish a product. `DocumentPipeline` adds chunking and an optional injected embedding client. The [product integration guide](#orchestration-products) covers higher-level composition.

Python 3.11+ and Pydantic 2 are required. The core depends on `chunk-embed`, which depends on `monitoring-audit`. Install all three local projects together from the repository root, as shown in the README, when developing without published distributions. These are the actual extras:

| Extra | Installs / purpose |
| --- | --- |
| `pdf` | `pypdf==7.1.1`, native PDF text and profiling |
| `layout` | PyMuPDF 1.26–<2 and pinned pypdf; native PDF geometry/tables |
| `office` | python-docx 1.2–<2, python-pptx 1–<2, openpyxl 3.1–<4 |
| `anydoc` | `firecrawl-anydoc==0.2.5` |
| `liteparse` | `liteparse==2.19.0`, Pillow 11–<14, pinned pypdf |
| `images` | Pillow 11–<14 for bounded image validation |
| `http` | HTTPX 0.28–<1 for local bridge adapters |
| `yaml` | PyYAML 6–<7 for config files |
| `postgres` | `chunk-embed[postgres]` for provenance persistence |
| `dev` | pytest, pytest-asyncio, reportlab and build |

The native OOXML adapter reads archives/XML itself; the `office` extra supplies optional Office libraries used by integrations and fixtures. Installing an extra does not register an optional profile, start a service, qualify a version or provision OCR assets.

<a id="parser-guide-inputs-capture-and-typed-results"></a>
#### Inputs, capture and typed results

`ParserClient(config=None, *, registry=None, sink=None, artifact_reader=None, monitor=None)` accepts a `ParserConfig` or dictionary. `ParserClient.from_config(value, **kwargs)` also accepts a JSON or optional YAML **file path**, not a JSON text string. Unknown fields are rejected.

`parse(source, *, config=None, media_type=None, context=None, document_id=None, provenance=None, source_records=(), sink=None)` accepts nonempty bytes, a `Path`/path string, or a binary object with `read()`. A string containing `://` is rejected. Bytes and streams with no binary signature need `text/plain`, `text/markdown` or `text/html`; supported filename suffixes supply this hint for paths. Signatures detect PDF, PNG/JPEG/TIFF and supported OOXML ZIP contents. A conflicting declared type fails. The stream is read from its current position and remains host-owned.

An artifact reference exposing `sha256`, `key` and `size` needs an injected `artifact_reader.get(ref)` that returns bytes. Capture verifies the returned size and SHA256. This is a distinct duck-typed interface from `knowledge_sources.SourceArtifact`, whose size field is `size_bytes`; for that contract, read the capture store explicitly and pass the resulting bytes.

`profile(source, ...)` captures and inspects the source without returning parsed blocks. PDF profiling executes in the worker envelope. `inspect_capabilities()` returns registered capability dictionaries; inspect availability and qualification independently.

`ParseResult` is a Pydantic contract with `document`, `sections`, `resolved_config`, `profile`, `routing_attempts`, `artifact`, `fingerprint` and `provenance`. Serialize it with `model_dump(mode="json")` or `model_dump_json()`. The canonical `DocumentArtifact` contains:

- A `SourceDescriptor` with logical document ID, source version, SHA256, byte size, media type and optional scope/policy references.
- Ordered `ContentBlock` objects with exact extracted `text`, `raw_text`, section path, source evidence references and extensions.
- Actual `Page`, `TableArtifact`/`TableCell` and `EvidenceRegion` values where supported.
- `ParseQualityReport.status` (`complete`, `partial`, `failed`) and explicit findings.

The contracts reject duplicate canonical IDs and missing evidence references. Parser semantic validation applies additional checks to engine output. Canonical character ranges use Python string offsets into extracted blocks, not offsets into a PDF, archive or encoded source file. A document/page/element locator must not be interpreted as a bounding box. Rendered Office coordinates belong to the rendition.

`result.to_chunk_document()` preserves blocks, tables, evidence and provenance for `ChunkingClient`; it does not parse again. Source bodies belong in protected artifacts. Provenance is structured evidence and does not carry source text or embedding vectors.

<a id="parser-guide-configuration-reference"></a>
#### Configuration reference

All sizes below are bytes unless identified as counts or seconds. `ParserConfig` extends `ParseOptions` but overrides `allow_partial` to **False**.

| Fields | Defaults and behavior |
| --- | --- |
| `strategy`, `engine` | `"auto"`, `None`; strategies: `auto`, `native`, `layout`, `ocr`, `hybrid`; explicit engine prevents fallback to other engines |
| `profiles` | `()`; explicit `ParserProfile` entries for optional adapters |
| `allow_partial`, `require_qualified` | `False`, `True`; incomplete documents fail by default; pending profiles excluded |
| `max_source_bytes` | 209715200 (200 MiB); capture limit |
| `max_pages`, `sample_pages_max` | 2000, 8; document limit and profiling sample count (sample range 1–100) |
| `max_page_stream_bytes` | 33554432 (32 MiB); PDF page-stream budget |
| `max_archive_bytes`, `max_archive_members` | 536870912 (512 MiB), 10000; declared OOXML expansion/member limits |
| `max_image_pixels` | 50000000; width × height; image frames also bounded by `max_pages` |
| `max_resident_bytes` | 2147483648 (2 GiB); supervised process-group resident memory; minimum 64 MiB |
| `deadline_seconds`, `concurrency` | 300, 2; total operation deadline (up to 86400), async batch concurrency (1–16) |
| `require_regions`, `require_tables` | both `False`; capability and output requirements |
| `required_precision` | `"document"`; `document`, `element`, `page`, `region`, `slide`, `cell` |
| `target_pages` | `()`; otherwise unique positive original page numbers |
| `ocr_languages` | `("eng",)`; nonempty explicit language IDs |
| `include_notes`, `include_comments` | both `False` |
| `include_hidden`, `include_deleted_revisions` | both `False`; requested unsupported content yields findings |
| `max_fallback_attempts` | 1 (0–3); additional candidates after the initial selection |
| `require_durable_audit` | `False`; acceptance requires a working durable sink when enabled |

Default `engine_priority` is `native_text`, `native_html`, `native_office`, `pypdf`, `liteparse_native`, `pymupdf`, `anydoc_native`, `liteparse_tesseract`, `docling`, `mineru`, `unstructured`, `marker`. Sparse PDF profiles prioritize OCR-capable candidates. Mixed native/scanned PDFs may route per page; original page numbers, producer evidence and subset digests survive composition. Cross-page section/table continuity is not inferred.

OOXML extraction preserves DOCX paragraph/table order and merged cells, PPTX source shape ordering and slide/shape locators, and XLSX formulas separately from values/caches. It does not execute macros or recalculate formulas. Nested DOCX tables and comments have explicit limitations. HTML omits active script/resources and performs no remote fetches.

<a id="parser-guide-optional-profiles-and-qualification"></a>
#### Optional profiles and qualification

A `ParserProfile` selects `anydoc_native`, `liteparse_native`, `liteparse_tesseract`, `liteparse_office_rendered`, `pymupdf`, `docling`, `mineru`, `unstructured` or `marker`. Other fields default to `None` except `wire_format="kdocs-cir-v1"` and `ocr=tables=regions=False`. Qualification requires both `qualification_manifest` and its lowercase 64-character `qualification_sha256`. OCR uses `tessdata_path`; rendered Office requires `executable` and `artifact_directory`. Bridge profiles require loopback `endpoint` and explicit `version`; endpoints cannot contain credentials. Supported wire formats also include `docling-serve-v1`, `mineru-structured-v4` and `marker-json-v1`.

Qualification binds the engine version, adapter/SDK source, behavior configuration, local assets and platform to observed checks. Runtime rechecks manifests/assets before execution. Changing extraction behavior requires requalification; varying budgets/routing/page subsets does not manufacture a new fidelity claim. `require_qualified=False` permits explicit local evaluation, not production qualification. The built-in pypdf profile is marked passed only at 7.1.1.

Anydoc's native Office normalization lacks original element positions, so evidence stays document-level. It rejects formula-bearing XLSX when formula/cache separation cannot be established, and PPTX notes unless requested; hosted OCR and PDF Markdown output are excluded. LiteParse native performs no OCR; Tesseract needs local traineddata. PyMuPDF supplies native layout and optional local image OCR when `ocr_images=True` and traineddata is available. Rendered Office uses a private LibreOffice profile and retains a digest-addressed PDF with conversion lineage.

Optional native integrations use worker tokenizer guards and qualified macOS Seatbelt egress denial. Unsupported isolation platforms fail closed for those profiles. Loopback bridge workers additionally require server deployment isolation and qualification; loopback addressing alone does not isolate a server. See [deployment assets](packages/document-parser/deployment/parser_sdk) for qualification tooling and scoped evidence. Synthetic fixture passes do not establish production accuracy or throughput.

<a id="parser-guide-async-batches-failures-and-lifecycle"></a>
#### Async, batches, failures and lifecycle

Use `await client.aparse(...)` in an async application. Parsing is delegated to killable subprocesses, including stdin/notebook use. Cancellation signals the supervisor and waits for worker cleanup before propagating; deadlines terminate the process group and prevent late acceptance. Capture, expansion, page and supervised memory budgets bound distinct resources. Inputs and output artifacts can still occupy significant host memory: this API returns a whole document.

`iter_parse(sources, ...)` is sequential. `aiter_parse(sources, *, concurrency=None, ...)` uses a bounded task queue over a regular iterable and yields in input order. Both return `BatchResult(index, result, error, provenance)` per item. Failure of one document is represented as a content-free error code without dropping other documents. These are document batch iterators, not page/token streams. Each batch child receives a fresh run identity under an optional parent context.

```python
import asyncio
from document_parser import ParserClient


async def main():
    client = ParserClient()
    async for item in client.aiter_parse(
        [b"Valid text.", b""], media_type="text/plain", concurrency=2
    ):
        if item.error:
            print(item.index, item.error["code"])
        else:
            print(item.index, item.result.document.quality.status)


asyncio.run(main())
```

`DocumentSDKError` exposes `code`, `stage`, `retryable`, `details`, `provenance` and optional `partial_result`; `as_dict()` is a bounded public envelope. Catch `EvidenceIntegrityError` to inspect strict incomplete output. Set `allow_partial=True` only when the consumer explicitly accepts labeled gaps. Common errors are `InputValidationError`, `UnsupportedFormatError`, `EngineUnavailableError`, `EncryptedDocumentError`, `ResourceLimitError`, `DeadlineExceededError` and `ProcessingCancelledError`. Audit persistence errors retain their type and do not turn into successful parsing. Never infer a retry is harmless solely from a transport failure.

`ParserClient` has no close/context-manager protocol. The operation owns worker cleanup; hosts own input streams, artifact readers, sink connections and injected monitors. Exporter/telemetry startup is an explicit host action; imports do not configure OpenTelemetry exporters.

<a id="parser-guide-provenance-persistence-and-extension"></a>
#### Provenance, persistence and extension

Logical documents, source-record revisions, exact byte digests, storage versions, parsed generations and run/operation/attempt IDs are separate. Supply `document_id=` to preserve host logical identity across edits. Local capture records actual local observations and marks missing upstream history partial. Supplying source records does not grant content access. Batch provenance association uses matching logical identity, digest and ancestors, so unrelated records remain history rather than becoming this document's inputs.

Section fingerprints hash exact UTF-8 text plus framed block/range boundaries, without whitespace or Unicode normalization. `DocumentSection` carries references instead of heading text. `attach_metadata` and shared `UserFeedback`, `Interaction`, `RunIssue`, `StoreKeyMap` contracts attach observations; they neither approve evidence nor perform storage writes.

Every call returns provenance by default (`returned_only`). Inject `chunk_embed.PostgresProvenanceSink` with a trusted tenant and explicitly call `initialize()` during deployment to enable append-only persistence. Hosts authorize metadata/lineage reads; an artifact reference is not a capability. Durable cross-run imports require historical producer events already persisted under that tenant. `document_parser.lineage.trace_lineage` traverses an in-memory bundle; `chunk_embed.exporters.to_openlineage_events` exports data without transmitting it. See the [chunk-embed guide](#chunks-guide) for sink and governance semantics.

For custom engines, register a trusted top-level serializable object with `ParserRegistry.register(plugin)`. It must expose `ParserCapabilities` and `parse(payload, source, options) -> DocumentArtifact`; register explicit engine IDs and honest evidence/qualification. Workers must serialize the plugin. All injected output passes semantic validation. For composed parsing/chunking/embedding, use `DocumentPipeline(parser=..., chunking=..., embeddings=..., sink=...)` and `process`/`aprocess`; stage sinks preserve the outer run until final acceptance.

The module map is `client` (execution/results), `config` (validated settings), `sources` (capture/profiling), `registry` (selection), `workers`/`execution` (isolation), `validation` (semantic checks), `adapters` (normalization), `qualification` (profile receipts), `pipeline` (composition), `lineage` (exports/traversal), and `contracts` (shared canonical types).

<a id="parser-guide-verification-and-troubleshooting"></a>
#### Verification and troubleshooting

Run from the repository root:

```sh
python -m pytest -c pyproject.toml packages/document-parser/tests
python -m build --wheel --outdir dist/document-parser packages/document-parser
```

For `engine_unavailable`, inspect registered availability, selected format and qualification before relaxing requirements. For incomplete PDF output, inspect quality findings and page routes; installing an OCR extra alone does not configure a qualified OCR profile. For resource failures, tune the specific documented budget against measured inputs, not only the deadline. For unknown text bytes, supply their media type. For required durable audit, initialize the sink and persist upstream runs before composition. Package [schemas](packages/document-parser/schemas) describe structure; runtime semantic validation and authorization still apply.

<a id="parser-guide-scientific-layout-and-image-text"></a>
#### Scientific layout and image text

The PyMuPDF profile supports `preserve_math_scripts=False` (default),
`ocr_images=False` (default), `ocr_tessdata_path=None`, `ocr_language="eng"`, and
`ocr_dpi=200` (72–600). Math preservation groups geometric scripts into explicit
canonical notation; the unmodified engine text is retained in `raw_text`, and
source-region evidence remains bound to the original PDF. Image OCR is local,
needs traineddata, and produces explicit review findings. It does not silently
qualify recognition accuracy or diagram understanding. The product integration
uses these features in its [automatic quality profile](#automatic-source-review).
The `pdf-geometric-scripts-v2` transformation requires smaller font size and a
raised/lowered baseline; an engine superscript flag alone is insufficient because
some PDFs apply that flag to ordinary prose following a formula. Original engine
text and PDF bytes remain available for comparison.

<a id="parser-guide-native-scientific-glyph-recovery"></a>
#### Native scientific glyph recovery

The opt-in `recover_native_glyphs=True` layout option repairs a specific native text-layer failure: control characters can stand for large delimiters in Type1 math fonts. The parser reads the PDF font's explicit `Encoding/Differences`, maps recognized parenthesis/bracket/brace glyph names, and joins touching inline fragments using their geometry. This preserves the order of a formula such as `S(c · w)` rather than appending its parentheses.

`ContentBlock.raw_text` retains native text; extensions retain `native_glyph_recoveries` (font/encoding xrefs, original codepoints and glyph names) and `native_inline_fragments`. The captured PDF is the portable authority for those xrefs. Unrecognized or ambiguous glyphs are left unchanged. Recovery is separate from OCR and does not certify mathematical meaning. Historical configuration serialization is unchanged when this option is disabled.

<a id="chunks"></a>
## 23. Chunking and embeddings


<a id="chunks-guide"></a>
### Strategies, vectors, governance and provenance

<a id="chunks-guide-chunking-and-embedding-sdk-guide"></a>

<a id="chunks-guide-installation-and-module-map"></a>
#### Installation and module map

`chunk-embed` owns canonical source-preserving chunks, optional remote embedding operations and provenance. Python 3.11+, Pydantic 2 and `monitoring-audit` are core dependencies. Installing native chunking does not require a parser, HTTP library, model framework or database. Install sibling local dependencies together as shown in the README when developing without published wheels.

| Extra | Dependency / use |
| --- | --- |
| `http` | HTTPX 0.28–<1; native HTTP provider |
| `yaml` | PyYAML 6–<7; YAML config files |
| `postgres` | SQLAlchemy 2–<3, psycopg binary 3.2–<4; durable provenance |
| `langchain` | text-splitters 1.1.3 and core 1.8.4; qualified recursive planner |
| `chonkie` | chonkie 1.7.0 and chonkie-core 0.10.2; qualified fast planner |
| `dev` | pytest, pytest-asyncio, hypothesis, ruff and mypy |

Modules: `client` defines chunking/results/batches; `documents` supplies neutral inputs; `contracts` supplies canonical blocks/chunks/tables; `strategies`, `chunking`, `semantic`, `library` implement boundary planning; `embeddings`, `providers`, `operations`, `governance`, `cache` implement governed vectors; `provenance`, `audit`, `postgres`, `lineage`, `related`, `exporters` own evidence. Optional public exports are resolved lazily. Telemetry/exporter startup is host-controlled and explicit; import does not configure OpenTelemetry exporters.

<a id="chunks-guide-chunking-inputs-and-outputs"></a>
#### Chunking inputs and outputs

`ChunkingClient(config=None, *, registry=None, embeddings=None, sink=None, monitor=None)` accepts `ChunkConfig` or a dictionary. `from_config` also loads a JSON or optional YAML path. `chunk(source, options=None, *, context=None, sink=None, policy=None)` accepts text, `ChunkDocument`, or a matching structured model/dictionary. It does not interpret strings as file paths or parse PDF bytes. Use `document_parser.ParserClient` for files and pass `parsed.to_chunk_document()`.

`ChunkDocument.from_text(text)` creates deterministic inline source/block/evidence IDs using exact UTF-8 text. `from_document(value)` preserves matching canonical fields: `document_id`, `generation_id`, `source`, `blocks`, `pages`, `tables`, `evidence`, `provenance`. Unknown outer fields from structured documents are filtered. Inputs without upstream capture history remain explicitly partial in provenance.

`ChunkingResult` carries `chunk_set`, `resolved_config`, `strategy_identity`, `fingerprint`, `provenance` and an excluded-from-serialization `source_document`. `chunk_set.chunks` contains `Chunk` contracts with IDs, source version, exact `text`, `spans`, evidence/block/policy references, parent/dependency links, `display_text`, `embedding_text`, `context_prefix`, and counts. `SourceSpan.start/end` are half-open Python string offsets into the referenced canonical block. Reconstruct `chunk.text` by concatenating these slices in order, as demonstrated in the README. Neither character positions nor evidence locators are byte offsets into an original file.

Generated contextual prefixes and embedding text are distinct from source text. `sentence_window` stores surrounding retrieval text/spans under `annotations["retrieval_window"]` with `embedded=False`; only the central sentence is the embedding unit. Keep these fields separate when calculating duplicated embedded content or showing citations. Parent/child retrieval expands using retained source links rather than inventing a larger source span.

<a id="chunks-guide-chunk-configuration-and-strategy-selection"></a>
#### Chunk configuration and strategy selection

| `ChunkConfig` field | Default / units |
| --- | --- |
| `strategy` | `"hybrid"` |
| `target_chars`, `max_chars` | 1800, 2600 Unicode characters; target ≤ maximum |
| `max_bytes` | 10400 UTF-8 bytes; minimum 4 |
| `parent_chars` | 6400 characters |
| `contextual_prefix`, `protect_clauses` | both `True` |
| `overlap_chars` | 0; nonnegative and strictly less than `max_chars` |
| `respect_page_boundaries` | `False` |
| `include_headers_footers` | `False` |
| `semantic_threshold` | 0.78, inclusive range 0–1 |
| `window_sentences` | 1 neighbor per side, range 0–20 |
| `semantic_batch_size` | 8, range 1–128 |
| `semantic_unit_chars` | 2500 characters per semantic unit |
| `max_semantic_units` | 4096; checked before external disclosure |

Native strategies are `fixed_character`, `sentence_window`, `hybrid`, `structural`, `by_title`, `by_page`, `sentence`, `recursive`, `clause`, `parent_child`, `table` and `sliding_window`. `by_page` requires canonical pages. Tables require canonical table evidence to preserve their richer semantics. Sentence boundaries are punctuation heuristics, including their limitations with abbreviations. `recursive` prefers paragraphs, then sentence/whitespace boundaries, then exact Unicode slices. Overlap is explicit and can increase storage and provider use. Inspect actual chunks on representative material before selecting budgets.

`semantic` requires an injected governed `EmbeddingClient`, makes real embedding requests to place boundaries and retains exact source ranges. It is handled separately from the native registry catalog. Character/byte budgets are never converted into local tokenizer counts. They do not establish a provider context-window guarantee, and inputs are not silently truncated to make a request fit.

Optional library planners require the selected extra **and** explicit registration:

```python
from chunk_embed import ChunkingClient
from chunk_embed.library import register_library_chunkers
from chunk_embed.strategies import ChunkerRegistry

registry = ChunkerRegistry()
register_library_chunkers(registry, ["langchain_recursive"])
client = ChunkingClient({"strategy": "langchain_recursive"}, registry=registry)
```

Only the supported `langchain_recursive` and `chonkie_fast` profiles are qualified, not every API in those libraries. Planners propose ranges; SDK validation enforces exact source mapping and hard budgets. `ChunkerRegistry.register(ChunkStrategy(...), callable)` supports host implementations taking `(document, options) -> ChunkSet`. A callable `cache_identity()` can supply implementation identity. Register a new descriptor/version for changed behavior; downstream conformance still applies.

<a id="chunks-guide-sync-async-and-document-batches"></a>
#### Sync, async and document batches

`await client.achunk(...)` is the async equivalent. `chunk()` raises `ValidationFailure` inside an already running event loop; use `achunk` there. Native `achunk` still performs synchronous CPU boundary work: async naming does not promise parallel CPU throughput.

`iter_chunk(sources, *, context=None, concurrency=2)` uses bounded thread workers. `aiter_chunk` accepts regular or async iterables with concurrency 1–64. Both yield input-order `BatchResult(index, result, error, provenance)`, preserving each failed document as an error item. Successful chunk batch provenance is on `item.result.provenance` (the separate envelope field may be unset). These iterators stream document results; they do not stream individual chunks before document validation. Whole source documents/results still occupy memory. Each item receives a fresh child execution context.

```python
from chunk_embed import ChunkingClient

for item in ChunkingClient().iter_chunk(["Valid.", 123], concurrency=2):
    if item.error:
        print(item.index, item.error["code"])
    else:
        print(item.index, len(item.result.chunk_set.chunks))
```

<a id="chunks-guide-embedding-configuration-and-deliberate-remote-use"></a>
#### Embedding configuration and deliberate remote use

`EmbeddingConfig` is a frozen dataclass; `from_dict` rejects unknown fields. `from_file` loads JSON, TOML or optional YAML. `EmbeddingClient` accepts either a config object, dictionary or path. Its direct constructor performs no discovery; `from_config`/`afrom_config` perform policy-checked advisory model discovery, without dummy embedding inputs. Missing catalog entries never switch models. Discovery failure can continue with an explicit configured dimensional profile; otherwise a provider failure becomes a configuration error.

| Fields | Defaults / meaning |
| --- | --- |
| `provider` | `"openrouter"`; `gateway` also supported; `litellm`, `openai_compatible`, `litellm_gateway` normalize to gateway |
| `base_url`, `model` | OpenRouter defaults: `https://openrouter.ai/api/v1`, `openai/text-embedding-3-small`; gateway requires both explicitly |
| `api_key`, `api_key_env` | both `None`; configure one; environment lookup occurs during config construction |
| `dimensions`, `model_revision` | `None`; requested profile, not provider attestation |
| `batch_size`, `concurrency` | 8, 2; positive integers |
| `max_request_chars`, `max_request_bytes` | 48000 characters, 192000 UTF-8 bytes |
| `max_item_chars`, `max_item_bytes` | `None`; optional additional per-input limits |
| `deadline_seconds` | 60.0; total operation deadline across attempts/batches |
| `max_attempts` | provider default: 2 OpenRouter, 1 gateway; includes initial attempt |
| `input_type_mapping` | `{}`; maps `document`/`query` to provider values |
| `supported_parameters` | `None`; optional declared support for requested parameters |
| `response_model_aliases` | `{}`; explicit configured-to-reported model aliases |
| `output_transforms` | `()`; only `"l2_normalize"` supported |
| `require_durable_audit` | `False` |

Constructing the default HTTP provider requires `[http]`. This function is an opt-in remote example: calling it sends the displayed text and can incur charges. The host provisions `OPENROUTER_API_KEY`; no secret belongs in committed configuration.

```python
from chunk_embed import EmbeddingClient, EmbeddingConfig, GovernancePolicy


async def embed_with_host_consent():
    config = EmbeddingConfig(api_key_env="OPENROUTER_API_KEY", dimensions=1536)
    policy = GovernancePolicy(
        remote_processing_consent=True,
        allowed_providers=("openrouter",),
        allowed_models=(config.model,),
    )
    client = await EmbeddingClient.afrom_config(config, policy=policy)
    result = await client.aembed_documents(["Invoices are retained for seven years."])
    return result.vectors, result.profile, result.provenance
```

`embed_documents`/`aembed_documents` accept a list or tuple of strings or `EmbeddingInput` objects. Convert chunks explicitly to `EmbeddingInput` with their text and source references, or use `ChunkEmbeddingPipeline`. `embed_query`/`aembed_query` accept one query. Outputs retain input order and mappings. `EmbeddingInput` includes text plus optional input/run-item/source/chunk IDs, spans, refs, upstream provenance and document generation. `EmbeddingResult` contains vectors, model/reported model, dimensions, provider-reported usage, representation profile/fingerprint, item mappings, resolved config and provenance. Usage is not invented from character counts. Unknown dimensions pin atomically on the first accepted real operation; later mismatches fail. Requested and reported revisions remain distinct, with unknown actual revision recorded honestly.

Vectors must have correct cardinality/indexes, finite numeric coordinates, consistent dimensions and an accepted model identity. Invalid batches, policy revocation or cancellation prevent final acceptance; already sent requests may still have executed remotely. Retryable HTTP statuses include 429, 502, 503 and 504; transport uncertainty is audited and can cause repeated paid execution. Built-in HTTP clients use cancellable async I/O for a total deadline, disable redirects and close transport clients per request. There is no embedding stream iterator; one operation returns its full accepted result.

<a id="chunks-guide-governance-caching-and-host-adapters"></a>
#### Governance, caching and host adapters

`GovernancePolicy()` denies remote work. Allowlist defaults are empty (unrestricted after explicit consent), except purposes default to `document`, `query`, `discovery`. Optional restrictions cover models, providers, classifications, regions/processors, trusted contexts and durable audit. Regions/processors require a trusted gateway route attestation or host-enforced upstream routing; model metadata cannot attest to a processor. The OpenRouter adapter requests no provider fallback, required parameter support and denied data collection; host policy remains responsible for actual authorization.

A host `authorizer(**kwargs)` must return exactly `True` at admission, each attempt/retry, acceptance and cache reuse. It receives context, provider, model, purpose, phase, inputs and policy. Derive authority from a trusted session: caller-supplied tenant/actor labels are descriptive. `cache_scope` and `policy_revision` bind policy/cache scope. Constructors and methods can supply policy; keep host authority consistent across calls.

`MemoryEmbeddingCache(max_entries=1024)` is optional and process-local. Persistent cache adapters implement `get(key) -> CacheEntry | None` and `set(key, entry)`. Keys include representation, purpose, dimensions and scope/policy identity. Reuse needs a usable scope and known dimensions; it still reevaluates live authorization and records the original producer/new consumer. A hit does not repair missing upstream provenance. `client.operation(...)` returns `EmbeddingOperation` for host integrations that need `execute`/`aexecute`, current `authorize` or a `record_reuse` receipt for host-verified output. Reuse recording performs no destination write.

Injected providers implement `EmbeddingProvider`: sync/async `discover(*, timeout)` and `embed(texts, *, purpose, timeout)`. Return OpenAI-style indexed embedding response dictionaries. Providers perform one attempt; the client owns policy, retries, response validation and acceptance. Hosts own injected provider resources and their I/O timeout behavior. There is no `EmbeddingClient.close()` protocol.

<a id="chunks-guide-provenance-persistence-and-composition"></a>
#### Provenance, persistence and composition

`ExecutionContext` separates ingestion/run/operation/attempt identities from tenant, actor, workspace, corpus and policy references. An embedding constructor context is a parent template: implicit calls create fresh child runs. A method-level explicit context is preserved; its caller owns the run lifecycle. Source versions, byte hashes, storage versions, chunk generations and embedding profiles are separate identities.

`ProvenanceBundle` holds immutable normalized records, events, causal edges, outputs, status, completeness, missing source IDs and durability. Exact section fingerprints include UTF-8 content and framed source ranges without normalization. Local inline inputs do not establish upstream inventory/scan completeness. Imported provenance combines conservatively: partial dominates unknown, which dominates complete. Conflicting identities/tenant scopes reject an entire import. `UserFeedback`, `Interaction`, `RunIssue`, `StoreKeyMap` and `attach_metadata` add observations, not approval or storage side effects.

The default bundle is `returned_only`. `MemoryAuditSink` is inspection storage without durability. `PostgresProvenanceSink(engine=host_engine, tenant_id=trusted_tenant, authorize=host_authorizer)` supports explicit `initialize()` and append-only transactional history. Construction performs no DDL. Enable durable requirements in embedding config/policy and pass the sink to operations. `AuditSession.checkpoint()` records intent before external work and acceptance afterward; sink failure blocks durable acceptance.

PostgreSQL identical IDs/payloads are retry-safe; conflicts abort the transaction and terminal runs cannot reopen. Persist producer runs first: imported cross-run events must already exist identically under the trusted tenant. Reads through `history`, `lineage`, `traverse` are bounded; source metadata/lineage access requires host authorization for returned neighbors. Opaque references do not grant source access. Raw bodies, vectors and credentials belong outside audit annotations.

`ChunkEmbeddingPipeline(chunking, embeddings, sink=...)` offers `process`/`aprocess`, keeps distinct stage operations under one outer run and finalizes after acceptance. Use it instead of separately closing multiple stages with a shared run ID. For files, see `DocumentPipeline` in the [parser guide](#parser-guide). `chunk_embed.exporters.to_openlineage` and `to_openlineage_events` return data without transmitting it. [Product integration](#orchestration-products) covers the complete SDK composition.

<a id="chunks-guide-verification-and-troubleshooting"></a>
#### Verification and troubleshooting

From the repository root:

```sh
python -m pytest -c pyproject.toml packages/chunk-embed/tests
python -m build --wheel --outdir dist/chunk-embed packages/chunk-embed
```

Install `build` separately for wheel creation; it is not in this package's `dev` extra. PostgreSQL tests use an explicitly configured disposable `KDOCS_TEST_POSTGRES_URL`. For an unavailable strategy, inspect registration and install its pinned extra. For governance denial, inspect current consent/authorizer before retrying. For dimensions/model mismatch, select a compatible representation rather than mixing vectors. For budget failures, reduce source chunks or batch sizes; increasing character limits does not increase provider token limits. For durable import failure, persist upstream history before importing. Package [examples](packages/chunk-embed/examples) and [schemas](packages/chunk-embed/schemas) are package-owned; schemas cover structure, while semantic validation and host authorization remain runtime requirements.

<a id="extraction"></a>
## 24. Entity and assertion extraction


<a id="extraction-guide"></a>
### Execution and evidence

<a id="extraction-guide-extraction-sdk-guide"></a>

`ExtractionClient` accepts a string, a `chunk_embed.documents.ChunkDocument`, or
parser/chunk/pipeline results that retain original source blocks. Strings become
an evidence-bearing source document automatically. A chunk result must retain
`source_document`: summaries, generated text and embedding inputs cannot replace
original claim evidence. Use `ExtractionPipeline` when you want one composed
parser/chunker/embedder/extractor execution; graph writing remains an explicit
next operation.

<a id="extraction-guide-deterministic-offline-start"></a>
#### Deterministic offline start

This fixture uses only local Python. It demonstrates source validation and graph
mechanics, and makes no model-quality claim. Run it after the local installation
in the [README](#extraction).

```python
import json
from entity_extract import ExtractionClient, ExtractionConfig
from entity_extract.graphs.memory import MemoryGraph
from entity_extract.providers import Completion


class FixtureProvider:
    capabilities = {"provider": "fixture", "model": "fixture-v1", "remote": False}

    async def complete_json(self, system, user, schema, *, context):
        payload = json.loads(user)
        block = payload["blocks"][0]
        text, offset = block["text"], block["start"]
        assert text == "Zoë paid €5."

        def span(start, end):
            return {
                "block_id": block["block_id"],
                "start": offset + start,
                "end": offset + end,
                "quote": text[start:end],
            }

        return Completion(
            content={
                "entities": [
                    {
                        "local_id": "zoe",
                        "label": "Zoë",
                        "class_uri": "urn:knowledge-docs:open:class:person",
                        "evidence": [span(0, 3)],
                    }
                ],
                "assertions": [
                    {
                        "subject": "zoe",
                        "predicate_uri": "urn:knowledge-docs:open:property:paid",
                        "literal": "€5",
                        "evidence": [span(0, len(text))],
                    }
                ],
            },
            model="fixture-v1",
            usage={},
        )


client = ExtractionClient(
    ExtractionConfig(strategy="llm_joint"),
    provider=FixtureProvider(),
    graph=MemoryGraph("offline-example"),
)
result = client.extract("Zoë paid €5.")
assert result.state == "complete"
assert result.assertions[0].state == "candidate"
assert result.evidence[0].spans[0].quote == "Zoë paid €5."
written = client.write(result)
assert written.receipts
# A typed extraction can be retained in an authorized host artifact store:
serialized = result.model_dump_json()
assert type(result).model_validate_json(serialized).id == result.id
```

For all three strategies, the more complete
[pipeline fixture](packages/entity-extract/examples/pipeline.py) implements extraction, entity,
relationship, verification and critique responses. It also retains parser,
chunking and embedding lineage through a metadata store. Replacing a fixture
provider with a model provider changes quality and costs; the fixture's perfect
support answers are programmed responses.

<a id="extraction-guide-evidence-and-meaning"></a>
#### Evidence and meaning

`EvidenceSpan(block_id, start, end, quote, evidence_refs=())` uses half-open
Unicode codepoint offsets into the **whole original block**, including for windows
that start partway through a block. The fixture adds `block["start"]` for this
reason. A quote must have exactly `end - start` Python characters and must equal
`block.text[start:end]`. Byte offsets and UTF-16 string indices are incompatible
for some Unicode content. The core validator performs no normalization or
nearest-quote repair; an optional provider adapter is described below.

Validation requires evidence to lie inside source ranges admitted to that window.
Native evidence references must exist on the source block; invented references
are rejected. Entity surface labels must occur in cited evidence, relationship
endpoints must resolve to local mentions, and literals must be copied from cited
text. Assertions can cite multiple original spans. Canonical mention, entity and
assertion IDs are derived from the target generation, meaning and support;
matching labels across documents do not establish shared real-world identity.

Qualifiers preserve polarity, modality, attribution, conditions and quantities.
Their copied text and supporting references must be grounded. `validity.source_times`
retains exact source wording, precision and role; a year does not become a made-up
instant. Explicit valid/recorded time intervals require timezone-aware endpoints
and exact timestamp wording in support. Unknown qualifications remain unknown.

These checks establish structural grounding and copied content. They cannot
prove entailment, resolve every ambiguous pronoun or measure facts that were
missed. A relationship with a valid quotation can still be semantically wrong.
`assessments` therefore record `supported`, `contradicted`, `insufficient` or
`unassessed` separately. Approval and publication are separate host decisions.

<a id="extraction-guide-optional-quote-grounding"></a>
#### Optional quote grounding

For models that cannot reliably count offsets, explicitly wrap the provider with
`QuoteGroundingProvider`. Direct `ExtractionClient` behavior remains strict.
The wrapper changes extraction-stage wire schemas to request `block_id` and a
short verbatim `quote` (maximum 500 characters), removing model-generated
`start`, `end` and `evidence_refs`. Verification and critique pass through.

```python
from entity_extract import QuoteGroundingProvider

quote_client = ExtractionClient(
    {"strategy": "llm_joint"},
    provider=QuoteGroundingProvider(FixtureProvider()),
)
quoted_result = quote_client.extract("Zoë paid €5.")
assert quoted_result.evidence[0].spans[0].quote == "Zoë paid €5."
```

The adapter searches only admitted original blocks, applying per-codepoint NFKC
normalization and ignoring whitespace for matching. A supplied block ID is
preferred only when it identifies one match; otherwise the match must be unique
across admitted blocks. Missing or ambiguous support raises `ValidationFailure`.
It restores the **exact original** quote, block and absolute codepoint offsets,
then ordinary extraction validation still runs. Entity labels can likewise be
restored from a unique match within their admitted supporting quotations.
Paraphrases, omitted words and ellipses do not become evidence automatically.

Provider/model/remote capabilities and actual request metadata delegate to the
underlying provider, with the alignment revision added to capabilities. There
are no hidden requests or retries. With payload capture configured, raw HTTP
responses retain the original model output; the normalized completion contains
aligned evidence. A content-free `grounding.alignment` payload records the
revision (`unique-source-quote-v1`) and aligned-span count. Keep both capture layers
when diagnosing whether a failure came from the model response, quote ambiguity
or subsequent source validation. This alignment establishes location, not semantic
support or approval. The optional
[knowledge product composition](#orchestration-products)
selects the wrapper by default via its own `quote_grounding` setting.

<a id="extraction-guide-strategies-and-bounded-execution"></a>
#### Strategies and bounded execution

`llm_joint` makes one joint entity-and-relationship completion per window. It
validates the result but does not run an independent semantic verification stage.
Use it for a predictable single-pass baseline.

`llm_staged` runs entities → relationships → verification. Relationships receive
the mention seed; a relation-only response may retain those seed mentions. The
verifier must return exactly one assessment per accepted assertion and cannot
invent assertion IDs. A custom verifier can replace the provider verification
stage without changing those identity checks.

`agentic_deep`, the default, adds critique to staged extraction. The critic sees
bounded source-window previews and can request only `inspect_neighbor`,
`retrieve_terms`, `repair` or `reconcile`. A context reader may select original
ranges but cannot inject invented evidence. Repairs/reconciliation consume
additional completion and re-verification work. There is no arbitrary shell,
network-tool or unrestricted agent interface.

Independent windows execute concurrently up to `concurrency`; merge order follows
source order. Each window owns its context, assessments and audit session. The
shared governor reserves worst-case transport capacity for mandatory stages
before optional work: joint needs one stage, staged three, deep four, multiplied
by `max_attempts` per window. The call ceiling counts provider attempts, including
failed transport attempts. An insufficient mandatory budget fails admission
before model calls. Semantic repair and transport retries are separate budgets.

Document/window and request sizing use both codepoints and UTF-8 bytes, with an
explicit response reserve; no implicit tokenizer estimates are used. A 60-second
request timeout remains bounded by the shared 300-second default deadline.
`max_tool_actions` bounds extension/tool work too. Reserved calls do not imply
actual usage; output `usage` sums numeric provider-reported facts only. Missing
measurements are not evidence of free execution.

With `allow_partial=False`, a failed window raises. With extraction opt-in enabled,
eligible ordinary failures can return accepted windows plus failed coverage and
`state="partial"`. Security denial, conflicts, resource limits and required audit
failures still raise. Cancellation remains cancellation. A partial result needs
another explicit `write(..., allow_partial=True)` opt-in for graph materialization.

<a id="extraction-guide-recovery-lifecycle-and-downstream-use"></a>
#### Recovery, lifecycle and downstream use

A checkpoint is an accepted completed window, including repaired candidates,
assessments, exact source dependencies and original producer evidence. It skips
provider work only after current permissions, source spans and identity pins are
checked. Configuration, prompts/schema content, model, ontology, selected context
and scopes participate in identity. Custom extensions require a behavior-covering
`revision` before reuse is enabled. See [storage](#extraction-storage) and
[incremental extraction](#extraction-incremental) for durable adapters and conservative
reuse when sources change.

`result.provenance` records execution and actual service attempts;
`result.metadata` records processing, context and candidate snapshots. Each later
write, lifecycle observation, projection or evaluation retains its own execution.
`MetadataBundle.authorized_dump(context=..., authorize=...)` authorizes records
and protected lineage references before serialization. Metadata persistence,
audit persistence and actual graph commits have independent receipts.

`LifecycleClient` in `entity_extract.lifecycle` records authorized observations,
issues, review/approval or supersession snapshots. It requires an explicit host
callback for `record_<record_type>` and protected `record_reference` checks.
Approval revisions bind the same exact target/digest; descriptive entitlement
definitions do not grant access. Shared `UserFeedback`, `RunIssue` and
`StoreKeyMap` are aliases of `chunk_embed.provenance` contracts. Explicit
`Legacy*` types read historical extraction shapes; `legacy_projection` rejects
losses it cannot represent truthfully and never migrates stored originals.

For evaluation, install `[eval]` and adapt a saved result with
`entity_extract.knowledge_evaluation.from_extraction(result)`. It preserves
IDs, evidence, qualifiers, coverage and producer artifacts for independent
[knowledge-eval](#evaluation-guide) scoring. Legacy
`entity_extract.evaluation.evaluate_sets` and `EvaluationClient` remain available
for explicit versioned set/custom scorers. `qualification.ExperimentRunner`
compares pinned datasets, extraction variants, category scorers and thresholds;
[qualification.py](packages/entity-extract/examples/qualification.py) demonstrates mechanics and remains
`qualified=false` for its fixture-only evidence. Legacy `EvaluationClient`
receives explicit `(MetricDefinition, scorer)` pairs, where synchronous scorers
return `(value, denominator, failures)` or `ScoredObservation` with actual
producer evidence. It requires current host `evaluate` authority and separate
`import_scorer_evidence` permission before accepting scorer history. Categories
are `extraction`, `retrieval_evidence` and `answer_quality`; call them separately.
`ExperimentRunner` accepts explicitly pinned clients/variants, an optional
versioned downstream observer and independent category evaluators. Its dataset,
source, label, variant and metric pins cannot silently change their content for
the same revision. A memory experiment catalog is process-local. Unknown usage,
unreviewed scope or missing required evaluation remains a qualification gap;
fixture outcomes cannot certify a live model.

For graph persistence read [materialization](#extraction-materialization). For a checked
GraphRAG table roundtrip or bounded evidence neighborhood read
[projections](#extraction-projections). These operations retain candidates and source
support; they neither approve claims nor create a complete GraphRAG index.


<a id="extraction-guide-catalog-evidence-and-explicit-proposal-filtering"></a>
#### Catalog evidence and explicit proposal filtering

For PDF-heavy live composition, `QuoteGroundingProvider(provider, quote_catalog=True, invalid_candidates="omit")` supplies deterministic source excerpt IDs instead of asking a model to count offsets or copy long quotes. It restores the exact original span for each selected ID. The default adapter mode remains quote alignment with `invalid_candidates="raise"`.

The explicit omit policy drops absent/ambiguous entity surfaces, unsupported literals or qualifiers, and claims depending on rejected entities. The protected `grounding.alignment` capture records rejected entity IDs and assertion indices alongside alignment counts and policy. Raw provider HTTP remains captured; the normalized response contains the retained, aligned output. Final strict SDK validation still runs. Source-window processing completeness does not establish extraction recall. See the [product composition guide](#orchestration-products).

<a id="extraction-guide-window-boundaries-and-semantic-review"></a>
#### Window boundaries and semantic review

Source windows prefer word boundaries when a word fits within a fresh
window. This prevents a window from presenting a suffix such as `eisli` as a new
entity when the source word is `Kleisli`. Original offsets and every character
are preserved; a token exceeding the entire configured character/byte budget
still requires a hard cut. Bounded processing does not establish semantic recall.
Exact quotations also do not prove correct relation subjects, types, theorem
hypotheses or numerical context. The optional orchestrator product composition
provides [source-bound semantic amendments](#orchestration-semantic-review)
without changing strict extraction or marking candidates as human verified.

<a id="extraction-guide-automatic-source-review"></a>
#### Automatic source review

The default `ReviewConfig.claim_policy` is `source_reports`: all original compact
relations remain candidates, while the amendment proposal exports complete
attributed passages for their evidence, native tables, numbered statements and
paragraph units of at least 40 characters. This preserves context even when a
model misses a parameter or accepts an underspecified theorem relation. Set
`claim_policy="reviewed_relations"` only when the host accepts model-reviewed
relations with the documented semantic limits. Both policies preserve the original
extraction and make no publication decision.

`entity_extract.source_review.SourceReviewClient` adds bounded assessment of
entity kinds and exact claim tuples, per-page omission checks, deterministic
semantic guards and whole-document source consistency checks. New statements
select original source units rather than model-written values. Its result is a
review proposal with provider-attempt evidence, not human approval. It has no
orchestrator dependency. The [automatic quality guide](#automatic-source-review)
describes its configuration and optional end-to-end product composition.

Joint window planning now also measures provider serialization overhead and
subdivides oversized requests before any model calls; byte/codepoint fences
still apply at every actual attempt. Layout documents with many short blocks
therefore cannot unexpectedly exhaust a request budget late in extraction.

<a id="extraction-api"></a>
### API, configuration and providers

<a id="extraction-api-api-configuration-and-providers"></a>

Read the [guide](#extraction-guide) for a runnable offline example and evidence semantics.
The root namespace exports `ExtractionClient`, `ExtractionPolicy`,
`ExtractionConfig`, `ExtractionResult`, `IncrementalPlan`, `IncrementalResult`,
`MetadataBundle`, `HTTPCompletionProvider`, `QuoteGroundingProvider` and
`ExtractionPipeline`. Other
contracts and adapters are explicitly imported from their owning submodules.

<a id="extraction-api-client-methods-and-typed-results"></a>
#### Client methods and typed results

Construct `ExtractionClient(config=None, provider=..., policy=..., ...)` with an
`ExtractionConfig` or compatible mapping. Construction validates configuration;
it performs no model discovery, graph initialization or schema installation.
`inspect_capabilities()` reports available strategies/modes/backend names,
provider readiness and sizing conventions, without probing remote services.
Select `strategy="structured"` for the [atomic fact and automatic repair pipeline](#extraction-structured); existing strategies retain their historical behavior.

| Entry point | Behavior |
| --- | --- |
| `extract(source, **options)` / `await aextract(...)` | One typed `ExtractionResult`. |
| `iter_extract(sources, **options)` / `aiter_extract(...)` | Incremental document batch iteration yielding `BatchResult`. Async input may itself be an async iterable. |
| `operation(source, **options)` | Captures source/configuration inputs for later `.execute()` or `await .aexecute()`; live policy callbacks retain current authority. |
| `write(result, **options)` / `await awrite(...)` | Explicit candidate graph materialization with a protected accepted plan. |
| `extract_and_write(source, write_options=..., **options)` / async counterpart | Returns `(extraction_result, write_result)`. |
| `plan_incremental` / `aplan_incremental` | Provider-free proposed reuse plan. |
| `extract_incremental` / `aextract_incremental` | Executes a rechecked plan; returns result plus proposed changes. |
| `metadata_query`, `metadata_history`, `trace_lineage` | Require a configured metadata store. |

Extraction options are `context`, `policy`, `ontology`, `class_uris`,
`reference_data`, `entitlement_definitions` and `sink`. Use
`chunk_embed.provenance.ExecutionContext` for explicit tenant/actor/run scope;
the single-extraction default is tenant `local`, actor `local-operator`. Prefer
async methods inside an event loop. Batch iteration streams **completed document
results**, not tokens, mentions or incomplete model JSON; it processes documents
incrementally. Within a document the configured windows may run concurrently.

`BatchResult.index` preserves input index, with either a result or a `BatchError`
containing a stable `code` and `retryable` flag. Raw provider messages are excluded.
Cancellation is not an ordinary batch item failure. Inspect each item's error
rather than treating a completed iterator as success for every document.

`ExtractionResult` includes source `document`, IDs/fingerprints, `entities`,
`mentions`, `assertions`, grouped `evidence`, `assessments`, resolution proposals,
window `coverage`, agent `actions`, ontology contexts and unmapped/out-of-vocabulary
findings. It also returns `state`, `stopping_reason`, numeric `usage`, resolved
configuration, model identity, metadata and provenance. Models support Pydantic
JSON serialization/validation. `as_candidate_set()` is an explicit compatibility
projection retaining spans and support assessments; historical coverage can
report ranges as unknown instead of inventing them.

`write` options include graph/context/policy overrides, `expected_revision`,
`approval_refs`, `allow_partial=False`, `plan_store`, `coordinator`, `plan_id`,
`namespace`, and `require_durable_plan=False`. `WriteResult` exposes receipts,
metadata/provenance, manifest, plan ID and observed durability flags. Graph
connection and initialization are explicit:

```python
from entity_extract.graphs import connect
# Requires [neo4j], an existing service and host-managed credentials:
# graph = connect("bolt://localhost:7687", "knowledge", backend="neo4j",
#                 auth=(username, password)).initialize()
```

`connect(url, name)` otherwise selects FalkorDB and requires `[falkordb]`.
`MemoryGraph` in `entity_extract.graphs.memory` is a local fixture backend.
Read [materialization](#extraction-materialization) before relying on restart recovery or
multiple writers. Graph, metadata and plan commits are separate transactions.

<a id="extraction-api-extractionconfig-reference"></a>
#### ExtractionConfig reference

`ExtractionConfig.from_file(path)` reads JSON, TOML or YAML (the `yaml` extra).
The file can contain fields directly or under an `extraction` object. For example
see [config.json](packages/entity-extract/examples/config.json). Unknown contract fields are rejected.
Limits below are enforced by model validation and execution; they are not token
budgets or guarantees of semantic quality.

| Field | Default | Meaning / constraint |
| --- | --- | --- |
| `strategy` | `agentic_deep` | Built-in or explicitly registered strategy name. |
| `ontology_mode` | `guidance` | `guidance` or `strict`. |
| `window_chars` | 10000 | Codepoints per source window, 128–20000. |
| `window_bytes` | 40000 | UTF-8 bytes per source window, at least 4. |
| `max_document_chars` | 128000 | Positive document codepoint ceiling. |
| `max_document_bytes` | 512000 | Positive document byte ceiling. |
| `max_windows` | 64 | 1–256 source windows. |
| `concurrency` | 2 | 1–8 concurrent window tasks. |
| `deadline_seconds` | 300 | Positive shared execution deadline. |
| `request_timeout_seconds` | 60 | Positive per-attempt timeout, bounded by remaining time. |
| `max_tool_actions` | 256 | 1–1024 tool/extension actions. |
| `max_calls` | 128 | Positive provider-attempt ceiling, including retry attempts. |
| `max_attempts` | 2 | 1–4 transport attempts per completion. |
| `max_repairs` | 1 | 0–3 bounded semantic repair allowance. |
| `max_input_codepoints` | 64000 | Positive framed-request codepoint budget. |
| `max_input_bytes` | 256000 | Positive framed-request UTF-8 byte budget. |
| `response_reserve_chars` | 8000 | Nonnegative response reserve; byte admission reserves four times this value. |
| `allow_partial` | `False` | Return eligible ordinary window failures as partial results. |
| `max_candidates` | 200 | Per-window entity/assertion ceiling, 1–2000; provider output schema separately caps each collection at 200. |
| `model` | `None` | Optional expected model; must agree with configured provider. |
| `response_model_aliases` | `()` | Explicit additional acceptable response model identities. |
| `structured_context_chars` | 12000 | Additional original context budget, 1000–32000 characters; explicit numbered references precede ambient assumptions. |
| `prompt_revision` | `source-claims-v2` | Versioned behavior pin; actual prompt/schema content also enters identity. |

<a id="extraction-api-providers-consent-and-usage"></a>
#### Providers, consent and usage

A provider exposes `capabilities` containing `provider`, `model`, `remote` and,
where applicable, `endpoint`, plus async
`complete_json(system, user, schema, *, context)`. Return
`entity_extract.providers.Completion(content, model, usage, request_id=None,
response_bytes=None)` or an equivalent object. A local provider must explicitly
declare `remote=False`; an absent remote declaration is treated conservatively.

```python
from entity_extract import (
    ExtractionClient,
    ExtractionConfig,
    ExtractionPolicy,
    HTTPCompletionProvider,
)

provider = HTTPCompletionProvider(
    model="your-explicit-model",
    provider="gateway",
    base_url="https://your-gateway/v1",
    api_key_env="EXTRACTION_API_KEY",
)
policy = ExtractionPolicy(
    remote_processing_consent=True,
    allowed_models=("your-explicit-model",),
    allowed_providers=("gateway",),
)
client = ExtractionClient(
    ExtractionConfig(model="your-explicit-model"), provider=provider, policy=policy
)
# client.extract(source) would now perform remote processing and incur provider costs.
```

Install `[http]` for that adapter. Defaults are provider `openrouter`, endpoint
`https://openrouter.ai/api/v1`, credential variable `OPENROUTER_API_KEY`, and
`max_output_tokens=4096`. Gateway mode requires an explicit URL. Only HTTPS or
loopback HTTP endpoints are accepted; embedded credentials, query strings,
fragments and redirects are excluded. OpenRouter requests disable fallbacks,
request supported parameters and request data-collection denial. Credential
presence is checked at execution, not construction.

`ExtractionPolicy` defaults to no remote consent, empty model/provider allowlists,
policy revision `local-v1`, no authorizer and no graph approval requirement.
Remote use requires consent and a model in `allowed_models`; a nonempty provider
allowlist further restricts provider identity. Host callbacks recheck current
phases and must return exactly `True`. `requires_graph_approval` and
`approval_authorizer` govern target-bound approval where selected by the host.
Response model identity must match the selected model or an explicit
`response_model_aliases` entry. Aliases are acceptance declarations, not model
selection, automatic routing or proof of version reproducibility.

Usage accepts finite nonnegative numeric measurements; Boolean measurements are
invalid, and nonnumeric provider detail objects are omitted from the numeric
projection. The HTTP adapter excludes known billing-detail keys `is_byok`,
`cost_details`, `prompt_tokens_details` and `completion_tokens_details` from this
typed numeric projection while retaining captured raw HTTP responses. Attempts
and unknown outcomes remain recorded. A timeout does not
prove a remote provider performed no work or incurred no charge.

<a id="extraction-api-extension-seams-and-operations"></a>
#### Extension seams and operations

Constructor injection supports `strategies`, `planner`, `verifier`, `resolver`,
`ontology_retriever`, `context_reader`, `checkpoint_store`, `metadata_store`,
`graph`, `write_plan_store`, `write_coordinator`, `sink` and `monitor`.
`entity_extract.protocols` describes the duck-typed contracts. Strategies receive
`payload`, the governed `call` completion path and execution context; verifiers
assess accepted assertions; resolvers propose identity reconciliation without
silently merging entities. Host extensions are trusted Python, not sandboxed.
Use the supplied admission path for provider calls, honor remaining time and
bound external I/O. Declare a `revision` covering code **and configuration** for
checkpoint reuse; optional `configuration_digest` and `cache_identity` further
pin it. Missing revisions disable reuse conservatively.

| Failure | Inspect / action |
| --- | --- |
| `CapabilityUnavailableError` | Explicit provider/graph/store selection and installed extra. |
| `ValidationFailure` | Original block offsets, copied literal/qualifier text, schema, vocabulary and response model. |
| `ResourceLimitError` | Mandatory stages × windows × attempts, request reserve, window count and tool/deadline budgets. |
| `SecurityPolicyError` | Consent/model policy, current tenant scope, callback result or exact approval binding. |
| `ConflictError` | Stale checkpoints/plans, immutable revisions or graph baseline; retain exact plan rather than silently rebasing. |
| Unknown graph acknowledgement | Save protected plan ID and observed receipts; reconcile authoritative graph markers and recover. |
| No incremental savings | Missing structural mappings, opaque extensions, whole-generation upstream pins or deep cross-window dependencies. |

Use [storage](#extraction-storage) for explicit migration setup, [incremental](#extraction-incremental)
for reuse limits, and [projections](#extraction-projections) for checked evidence-preserving
interchange. Raw source, model payloads and protected plans belong in authorized
artifact storage; operational telemetry is not a second source-content store.

<a id="extraction-structured"></a>
### Structured extraction and source semantics

<a id="extraction-structured-structured-extraction"></a>

Select this strategy through the existing client. It creates atomic relationships
and values, with source-grounded entities and qualified assertions. It does not
replace facts with paragraph reports.

```python
from entity_extract import ExtractionClient

# provider implements complete_json and declares provider/model/remote capabilities.
client = ExtractionClient(
    {"strategy": "structured", "max_repairs": 2, "max_calls": 512},
    provider=provider,
    policy=policy,
)
result = client.extract(document, context=context)
for assertion in result.assertions:
    print(assertion.predicate_uri, assertion.qualifiers.semantic_status)
```

Use the same explicit remote-processing policy, model identities and monitoring
configuration as the other strategies. All generation, assessment, repair and
coverage calls use the existing execution budget, permissions and captured provider
protocol. A provider failure, incomplete response, missing assessment, or exhausted
budget fails the operation. At most two semantic repair rounds run, even if a
larger legacy `max_repairs` setting is supplied.

<a id="extraction-structured-what-a-claim-preserves"></a>
#### What a claim preserves

The existing subject, predicate and object-or-literal contract remains authoritative.
`AssertionQualifiers` adds four optional fields. They are omitted entirely for
historical results that did not supply them, preserving old serialized identities.

| Field | Meaning |
| --- | --- |
| `context` | Typed `ClaimContext` entries: system, model, dataset, metric, threshold, parameter, value_role, unit, example, theorem, assumption and other explicit scope. Optional entity references must match the grounded value. |
| `conditions` | Existing individually grounded hypothesis clauses; conditional conclusions retain their assumptions here. |
| `field_support` | `FieldSupport` maps each subject, predicate, object/value, polarity, modality, condition and context field to indices in this claim's evidence spans. |
| `scope_id` | Original source block/table scope; repeated symbols in distinct scopes have separate identities. |
| `semantic_status` | `supported`, `needs_review`, or `rejected`; automatic support confers no human approval. |

The controlled vocabulary is versioned in `structured/vocabulary.py`. Authorship,
affiliation, parameter values and numbered conclusions have deterministic role
checks. A measurement requires explicit metric context. Unsupported predicates or
invented fields cannot enter the supported view. Contextual assertions cannot be
flattened into unconditional positive graph shortcuts.

<a id="extraction-structured-pipeline-and-evidence"></a>
#### Pipeline and evidence

The SDK assembles supported native table layouts directly from cells: numeric
model/task result matrices and parameter/value tables. Each value retains its row,
column, header, source lexical value and available explicit caption/owner context.
Default and configured settings remain distinct. Unsupported/ambiguous cells are
accounted for with reasons. An unknown subject header remains unresolved rather than
being assigned a model kind. The subject column may occur anywhere; a numeric
column before it is still accounted for. All numeric value columns participate in
source-conflict checks, including single-word parameter names. Values from different systems or thresholds are not
merged. Decimal equality is used when comparing independently specified references.

For prose, bounded source catalogs include primary window text, complete numbered
statements and explicitly referenced assumptions. Models select catalog evidence
IDs. The SDK computes exact offsets; model-supplied offsets are never trusted.
Copied field values must occur in their own evidence. For mathematical conclusions
or hypotheses, a null wire value selects an atomic original fragment, avoiding
model retranscription of symbols.

Explicit numbered statements with source-selected hypotheses and a `Then` conclusion are also seeded as candidates, so an omitted generation response cannot erase them. Any model proposal with the same uniquely resolved numbered subject is normalized to that complete native conclusion, local premises and statement type before assessment. This prevents alternate predicates from bypassing theorem conditions. These candidates receive the same assessment and bounded repair as other prose. Ambiguous selections are recorded as skipped, rather than invented.

Generation is followed by deterministic validation, explicit per-candidate field
assessment and, where needed, complete replacement plus reassessment in batches of at most four. Assessment and repair wire schemas use objects keyed by every required candidate identity, preventing duplicate list IDs from replacing omitted records. Exact completeness is required. A separate
coverage pass can recover missing atomic facts through the same pipeline. It sees the final supported candidates; rejected originals do not count as represented facts. Explicit source numeric qualifiers such as `approximately`, `at least` and `at most` are retained in typed context before the exact candidate is assessed. OCR-only
fields lack automatic native corroboration and remain unresolved. Unmapped control/private-use/replacement glyphs also prevent automatic support. Conflicting
source parameter values remain unresolved rather than choosing a winner.

The default admission policy is conservative for formal content. Symbolic maps,
functor/category relations, equivalences, extensions and model-interpreted formal
definitions remain `needs_review`; matching source text plus model agreement does
not establish their mathematical meaning. They retain their source evidence and
candidate history without spending repair calls on an interpretation that requires
a domain reviewer. Exact complete native conditional theorem conclusions, clear
computational growth bounds and atomic numeric measurements remain eligible.
A complete quotation of a theorem establishes what the paper states, not proof
correctness. This policy trades automatic recall for fewer false structured facts;
inspect the unresolved view when completeness matters.

Identity and relation checks reject full source sentences as entity names, including
self-relations whose endpoints were given different kinds. A containing system is
not `part-of` its component list. Constituent workflow steps belong in composition
relations, and repeated captions or selection rationale are not definitions. A
limitation must describe the affected resource; a remedy cannot inherit the
limitations it addresses. Independent properties of multiple systems cannot be
bundled into one limitation. Parameter choices use values and configuration context.

Measurements retain known native system/dataset/experiment roles. A prose value
referencing a table must carry its dataset and experiment scope or stay unresolved;
the model name and numeric value alone do not identify the experiment. Explicit
source table locators are retained before assessment. No missing dataset is invented.

Source qualifiers are part of meaning. Section assumptions retain their complete
containing sentences; fixed-parameter clauses use citation-aware boundaries.
Future modality applies to the relevant action clause. Potential limitations
retain `possible` modality, passive processing uses input/instrument roles, and
past comparative results cannot become task names or general capabilities.

`ExtractionResult.semantic_report` records canonical claim dispositions, native
cell accounting, source issues, rejected candidates and processing coverage.
Both supported/unresolved decisions and rejected candidates retain structured candidate histories with content IDs, predecessor links and complete fields. Normalized request/response captures retain the actual provider repair sequence. Rejected wire candidates retain their original fields and reason. A source uncertainty is not a
provider failure.

<a id="extraction-structured-independent-source-admission"></a>
#### Independent source admission

Model agreement alone cannot promote a relation. Supported processing, growth,
bound and limitation claims must match a source-selected atomic owner/value clause,
including its modality and explicit hypotheses. Coordinated passive clauses keep
separate input owners; scheduled or ambiguous processing remains reviewable.
Capabilities require the source to assign the action to that agent. A definition
must bind its exact subject, and a parameter value requires a source assignment or
matching native row/column roles. Native measurements must preserve their metric,
dataset, system and threshold roles. Ordinary descriptions belong in scope context,
not hypothesis fields. These deliberately narrow English rules reduce automatic
recall; unmatched valid interpretations remain available for review.

Source-selected candidates recover clear bounds, named processing instruments,
named task/model usage and atomic limitations when generation omits them. They use
the ordinary assessment and bounded repair pipeline; they are never automatically
supported merely because a pattern matched. Numbered-statement coverage counts
numbered statements separately from other candidate seeds.

The durable boundary validates candidate-history content IDs, predecessor chains,
repair rounds and terminal fields against the canonical claim. Native table
claims require matching cell accounting. Report status is derived from claims,
rejections, cells and completed windows; empty or incomplete processing cannot be
relabeled successful. Structured provider incompleteness fails even when a legacy
`allow_partial` setting is enabled.

<a id="extraction-structured-views-and-evaluation"></a>
#### Views and evaluation

```python
from entity_extract.structured.views import select_view, validate_report
from entity_extract.structured.evaluation import evaluate_reference_cases

validate_report(result)
supported = select_view(result, "supported")
unresolved = select_view(result, "needs_review")
checks = evaluate_reference_cases(
    result,
    [
        {
            "id": "employment",
            "predicates": ["works-at"],
            "subject": ["Alice"],
            "object": ["Acme"],
            "expected": "supported",
        }
    ],
)
```

Views retain original claim identities and derive child provenance. GraphRAG
sidecars preserve qualifiers and field evidence. Persistence validates these fields
again. The optional `knowledge-eval` adapter carries the semantic report and source
pages into a neutral snapshot. `structured_reference_metric` evaluates explicit
reference cases against the actual tuple fields and qualifiers, never arbitrary
words in the embedded source. Polarity is checked explicitly; callers can require exact modality. Explicit inverse predicates can represent equivalent
relationship direction. Subject/object matching defaults to exact normalized identity.
Set `subject_match="contains"` or `object_match="contains"` only when an annotation
intentionally specifies a word-level criterion; this is a weaker identity check.
Reference scope, reviewed source identity and expected
source conflicts must be specified by the caller.

Structural fidelity, automatic model assessment, bounded reference recall and
human adjudication are different results. Same-model assessment has correlated
failure risk. Neither a perfect reference score nor a copied quote proves global
semantic completeness or mathematical correctness.

<a id="extraction-structured-knowledge-product-integration"></a>
#### Knowledge-product integration

`KnowledgeProductConfig.from_env` selects this strategy, layout parsing and local
OCR. Supply `semantic_reference={"sources": {source_sha256: {"cases": [...]}}}`
to require all annotated facts before export. Missing mandatory support or conflict
alternatives prevents source acknowledgement and the success manifest. References
are exported with their recomputed evaluation. Without references, semantic status
is explicitly `model_assessed` for remote providers. The deterministic local example records `fixture_structured_checks`; fixture results demonstrate mechanics and do not establish semantic quality.

The product retains `extraction.json` as the raw processing receipt and exports
`validated-extraction.json`, `unresolved-extraction.json`, `semantic-validation.json`,
`validated-graphrag.json` and evaluations. Load them through
`load_product_extractions(path, view="effective" | "candidates" | "needs_review")`.
`verify_product` reconstructs supported/unresolved views and replays captured
structured calls with network access unnecessary. It cannot recreate absent model
responses. Legacy `apply_product_review` amendments cannot be mixed with a structured bundle policy; structured corrections belong to extraction and recorded repair. Existing strategies and historical source-report bundles keep their
original protocol; they are not upgraded by relabeling old output.

The recommended parser profile opts into `recover_native_glyphs`. It resolves only recognized punctuation from explicit Type1 font `Encoding/Differences` records, joins touching inline fragments geometrically, and preserves raw text, font xrefs and fragment evidence. It adds no guessed symbols or OCR-based proof. The option is omitted from historical configuration serialization when disabled.

<a id="extraction-structured-source-quantities-and-reference-resolution"></a>
#### Source quantities and reference resolution

The strategy also seeds explicit prose counts, chunk lengths, top-k retrieval counts,
and prose values for parameters named in native tables. These are candidates, not
an admission shortcut: every one goes through field assessment and repair. Units
and the source clause remain in context. Explicit approximation/bound qualifiers
are retained. Unsupported grouped numerals are skipped rather than converting a
trailing group such as `000` into a new count.

References use a typed `(kind, identifier)` identity. `Definition 1` cannot resolve
to `Theorem 1`; integer, decimal and appendix-letter identifiers remain distinct.
Only explicit heading matches supply definitions. Missing or ambiguous local
references appear in coverage diagnostics, and essential unresolved references
prevent automatic support. References explicitly attributed to external citations
are recorded as external instead of guessed from a local statement with the same
number.

<a id="extraction-structured-relation-roles-and-assessment"></a>
#### Relation roles and assessment

A copied surface is necessary evidence, but does not establish a correct relation.
The SDK rejects unresolved pronoun endpoints, task-as-instrument roles, caption-only
property claims, and parameter assignment lists used as a single value. Long
non-JSON parameter descriptions are conservatively rejected as non-atomic; this
length guard is a heuristic, not a definition detector. Parameter definitions use
`defined-as`; conditional assignments require one `has-value` claim per value with
its own conditions. JSON collection settings remain legitimate single values.

The model supplies a source relationship explanation before its verdict. It checks
subject identity/kind, predicate direction, the object **or literal** (`value_correct`),
modality, scope, conditions and polarity separately. Any false check prevents
support and its name reaches the repair request even if the accompanying prose
sounds positive. `might`/`may` limitations retain possible modality. The SDK owns
generation identities; assessment and replacement maps must cover every supplied
identity exactly. Corrected candidates are reassessed, and exhausted candidates
remain in rejection history or the unresolved view.

These checks are intentionally conservative. Same-model generation and assessment
can share semantic mistakes. Validate a new domain against independently annotated
references and inspect complete tuples, entity kinds, all qualifiers and the
original pages. Checking only that a literal occurs in a quote misses role reversal,
missing conditions and wrong entity identity.

Native table identifier recovery uses in-cell native span order for displaced underscore glyphs. It requires an identical character multiset and one identifier token, preserves original detector text and cell geometry in `native_table_identifier_recoveries`, and introduces no character substitutions. Parameter and string-setting identifiers keep their original underscores.

Explicit `For/If/When condition: name = number` clauses seed separate conditional parameter-value candidates with original condition and assignment spans. They are still assessed and repaired normally. The declared-table parameter seeder skips the same numeric positions so it cannot introduce a second unconditional version.

<a id="extraction-structured-entity-identity-and-relation-direction"></a>
#### Entity identity and relation direction

Bare citation markers and table/figure locators are evidence context rather than
scientific entities. First-person source sentences cannot be entity names.
Coordinated model lists are split; an explicitly source-defined singular name may
retain its conjunction. Evidence catalogs keep `et al. [year]` with its antecedent.

`uses` expresses usage, including explicit dataset conventions. `processed-with`
expresses a passive input-to-processor relation; a chunk embedded using a model
is not the agent using that model. The deterministic role guard requires an
explicit passive construction rather than banning dataset subjects universally.
`has-capability` requires a grounded task/method resource object and forbids a
self-capability. Source-report paragraphs are not capability values.

Parallel explicit counts retain their respective source clause in scope, so two
50-question cohorts about different tasks do not collapse into one undivided
count context. These typed safeguards supplement assessment and do not establish
semantic truth for arbitrary domains.

<a id="extraction-structured-scientific-conditions-and-focused-coverage"></a>
#### Scientific conditions and focused coverage

Explicit section-wide declarations are carried into numbered theorem conditions,
with their original evidence. Both “throughout this section” and “for the rest of
the section” declarations are recognized; numbered section boundaries prevent
assumptions leaking into a later setting. Declarations split across nearby source
blocks retain their complete native text. Applicable declarations are reapplied
before each assessment/replacement, and persistence rejects supported conclusions
that omit them. Evidence ordering follows document order for reproducible replay.
A proof heading or a visibly truncated enumeration cannot serve as a conclusion.

The existing coverage pass prioritizes original source passages about explicit
complexity, bounds and limitations. It does not add an untracked provider stage.
Bounds and limitations keep explanatory original scope; automatic `For …` and
fixed-parameter conditions come only from the candidate's evidenced clause, never
an unrelated sentence in the same paragraph. Scientific result signals such as
quadratic growth use `has-complexity`; numeric cardinalities use `has-size`.
Bibliographic titles are excluded from primary scientific-fact generation, while
subsequent appendix material remains eligible. Generation may abstain; required
reference gates still fail if a necessary fact is missing.

The vocabulary excludes the generic `has-property` relation. Capability claims
require an actual capable agent and a task/method object. Source-supported
precision/configuration facts can use the parameter contract instead of a prose
property wrapper. The assessment request has its own skeptical instructions,
separate from generation. Explicit aims/plans/future capabilities retain planned
modality; these safeguards still need independent source review for a new domain.

Source-selected prose conclusions remain distinct from mathematical diagrams. A
conditional conclusion involving a composite, tensor/map arrows or a diagram is
retained for domain review even when its copied native text is exact: PDF text
ordering can omit or reorder endpoints. Explicit test-suite/W-suite noun surfaces
are normalized to `test-suite` before assessment; that transformation is captured
in candidate history. A later sentence's fixed-parameter qualifier is not attached
to an earlier bound. Deictic example counts such as “again” require review of their
antecedent and fixed parameters rather than a guessed scope.

Clear passive embedding/storage operations can be source-selected when generation
omits them. They still undergo the same model field assessment, deterministic
validation and bounded repair. The selector admits a sentence-initial input and
an unambiguous bounded instrument name; it abstains on negation, planned processing,
ambiguous multiword names and clipped name boundaries. A matching supported
processing relation is not duplicated by this selector.

Prose recovery also selects explicit nominal tasks that use a source-named model
and single-sentence negative properties of named algorithms/tools. Each retains
its own owner and modality. Positive, negated or merely planned model usage is
not invented. A source-owned alias such as “our system” is bound only when the
document contains exactly one explicit first-person named declaration of that
resource kind; duplicate names or competing declarations remain unresolved.
The declaration enters the bounded native context and field evidence, and the
normalization is recorded before assessment.

`defined-as` requires explicit defining language; a copula, a contribution report
or a selection rationale is insufficient. A model's output/application expression
is not its model identity. Test-suite typing follows the noun phrase head, so
“constructing test suites” remains a task. Growth assigned to a later result cannot
be attached to its earlier components. Source-explicit plural library/model lists
require individual identities rather than certification as one named resource.
Comparative capability claims require the experiment and comparator scope.

<a id="extraction-ontology"></a>
### Ontology and local RDF

<a id="extraction-ontology-local-rdf-and-ontology-guidance"></a>

Ontology use is optional: install `entity-extract[ontology]` for pinned
`maplib==0.23.1` and `pyoxigraph>=0.5,<0.6`. Root client imports do not initialize
an RDF engine. Without an ontology, extraction uses explicit open vocabulary
IRIs such as `urn:knowledge-docs:open:class:person` and
`urn:knowledge-docs:open:property:works-at` rather than arbitrary unresolved terms.

```python
from entity_extract.ontology import OntologyManager, ExtractionScope

manager = OntologyManager()
bundle = manager.import_bundle(
    """
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
<urn:example:Person> a owl:Class ; rdfs:label "Person" .
<urn:example:paid> a owl:DatatypeProperty ;
    rdfs:domain <urn:example:Person> ; rdfs:label "paid" .
""",
    syntax="turtle",
    name="Payment vocabulary",
)
scope = ExtractionScope(class_uris=("urn:example:Person",))
profile = manager.compile_profile(bundle, scope=scope)
assert profile.classes[0].uri == "urn:example:Person"
# With an explicitly configured extraction provider:
# result = client.extract(source, ontology=bundle, class_uris=["urn:example:Person"])
```

`import_bundle(content, syntax="turtle", name="Ontology", dependencies=None)`
accepts text. Turtle, N-Triples, N-Quads, TriG, RDF/XML and JSON-LD are supported;
short syntax aliases include `ttl`, `nt`, `nq`, `jsonld`, `rdfxml` and `xml`.
`n3` accepts only the Turtle subset. The bundle retains source content,
normalized N-Quads, version/digest, local dependency artifacts, indexed terms and
diagnostics. Terms include class/property kind, label, definition, parents,
domain and range where declared. It is a bounded extraction vocabulary, not a
complete logical model of every RDF construct.

The manager defaults to 8 MiB input, 100000 triples, 30 seconds and import depth
8. Limits include imported dependencies. Time checks are cooperative around
native operations, not a hard subprocess kill. `owl:imports` resolves exclusively
through the supplied URI-to-content `dependencies` mapping; a URL is an identifier,
never an instruction to fetch. Missing local imports, XML DTD/entity declarations,
remote JSON-LD contexts and JSON-LD context imports are rejected. Dependency values are Turtle text and must declare `owl:versionIRI` or
`owl:versionInfo` on the imported ontology URI. Import depth/combined budgets apply;
network imports are never followed.

`validate_scope` requires every selected IRI to be a class in that exact bundle.
Omitting `class_uris` means all eligible classes; an explicit empty selection
means no selected classes. `compile_profile` returns scoped classes and available
property candidates. `context(bundle, query, limit=12, scope=...)` ranks local
terms by lexical overlap and scope, with deterministic URI ordering and bounded
parent inclusion. The extraction retriever adds its own pinned context selection
and omission metadata. Context selection is not evidence that every ontology term
was considered by a model.

The public `entity_extract.ontology.retrieval` module exposes
`LocalOntologyTermIndex`, `OntologyContextRetriever`, `ContextBudget` and typed
candidate/context views. Retrieval pins bundle/version and index revision,
retains unresolved/omitted candidate reasons and separates zero-overlap fallback
guidance from matched terms. The client's default context retrieval uses at most
40 terms, 12000 codepoints and 48000 UTF-8 bytes; it enables a deterministic
unmatched-term fallback for small vocabularies. A standalone `ContextBudget`
defaults to 40 terms, 200 candidates, 24000 codepoints and 96000 bytes, with
explicit source/schema/prefix and response-reserve accounting fields. These
limits describe context representations rather than the provider's token window.

`ontology_mode="guidance"` is the default: eligible known terms and explicit open
terms can coexist; unmapped terms remain visible. `strict` partitions vocabulary
violations into separate out-of-vocabulary findings instead of silently promoting
them into accepted claims. Selected class scopes are exact; strict property
eligibility also checks relation to selected domain/range context. Source evidence
requirements apply in either mode. Ontology membership cannot prove entailment.

`query(bundle, sparql)` supports local read-only SELECT and ASK. SERVICE, FROM,
updates and loading operations are blocked. Queries execute against supplied
bundle data; they do not contact endpoints. `diff(old, new)` reports quad additions
and removals plus diagnostics. Blank nodes use source-local encounter order;
graph-isomorphism equivalence is not inferred.

<a id="extraction-ontology-full-shacl-core"></a>
#### Full SHACL Core

`OntologyManager.validate(data, shapes, syntax="turtle")` now runs **pySHACL** in a separate process. Install `entity-extract[shacl]` for validation alone, or `entity-extract[ontology]` for validation and Maplib/PyOxigraph ontology management. The custom subset is removed. Reports explicitly identify `pyshacl-core-v1`, the installed engine version, input hashes and execution policy. Historical reports keep their historical profile; they are not relabeled as full Core.

```python
from entity_extract.ontology import OntologyManager

report = OntologyManager(max_seconds=30).validate(data_turtle, shapes_turtle)
print(report.conforms, report.profile, report.engine_version)
for result in report.violations:
    print(result.focus_node, result.path, result.constraint, result.message)
# Complete RDF report: retains complex paths, severity and nested detail.
report_turtle = report.report_graph
```

This uses the engine's complete Core support, including logical operators, nested and qualified shapes, property pairs, numeric/string constraints and sequence/alternative/inverse/repeated paths. Tests include 29 pinned W3C Core fixtures; this is declared integration coverage, not an independent certification claim. The normalized violation list also retains nested results; use the RDF report's `sh:result` links when counting only top-level results.

Shapes receive Meta-SHACL checking. Invalid shapes, parsing failures, missing dependencies, timeouts and exhausted limits raise an error; they are distinct from a completed `conforms=False` report. Default limits are 8 MiB combined RDF input, 100,000 triples and 30 seconds. Output is bounded too. The worker is terminated at its deadline. The historical Jena adapter is not selected by this path and no Java runtime is required.

Validation takes local text, with remote imports, JSON-LD context fetching, XML DTD/entities, SPARQL/JS extensions, advanced rules and remote endpoints disabled. Inference expansion is `none`; SHACL's normal class/subclass handling still applies. The worker denies Python network/process calls, which is an SDK execution guard rather than an operating-system sandbox. The deployment host owns stronger process isolation.

<a id="extraction-ontology-product-ontology-and-domain-schemas"></a>
#### Product ontology and domain schemas

Every new `create_product` journey resolves a packaged, versioned SDK ontology and shapes before provider calls. The effective supported extraction is projected to qualified RDF and validated before source acknowledgements and the success manifest. The product extra installs the required ontology/validation dependencies. Existing core imports still initialize no RDF engine.

```python
from entity_extract.ontology.product_schema import ProductSchema
from knowledge_orchestrator.products import KnowledgeProductConfig, create_product

schema = ProductSchema.from_files(
    ontology="domain-ontology.ttl",
    shapes="domain-shapes.ttl",
    class_bindings={"person": "urn:domain:Human"},
    predicate_bindings={"works-at": "urn:domain:employer"},
)
config = KnowledgeProductConfig.from_env(".env")
manifest = create_product(
    "documents",
    ".products/domain",
    config=config,
    product_schema=schema,
    allow_remote=True,
)
print(manifest["schema_validation"])
```

The ontology in this example must explicitly declare `urn:domain:Human` as an OWL/RDFS class and `urn:domain:employer` as an object property. Bindings use canonical SDK kind/predicate names, are immutable once resolved, and cannot change resource/literal predicate roles. Ontology labels alone never establish equivalence. `class_uris` optionally selects canonical classes or explicitly bound domain classes. `dependencies` supplies local Turtle content for explicitly versioned imported schemas.

Domain schema files **add** constraints. They cannot redefine reserved SDK vocabulary or shapes, deactivate base shapes or remove shared claim/evidence requirements. The schema's identity includes configuration, base resources, engine version and validation policy. Structured generation, assessment, repairs and coverage receive the bounded ontology context and declared bindings. Orchestration captures that exact dependency, and changed schemas invalidate incremental extraction reuse.

<a id="extraction-ontology-qualified-rdf-representation"></a>
#### Qualified RDF representation

The namespace `urn:knowledge-sdk:product:v1:` describes source claim records. A claim has `rdf:subject`, `rdf:predicate` and `rdf:object`, plus `kp:canonicalPredicate`, `kp:polarity`, `kp:modality`, `kp:condition`, `kp:context`, `kp:fieldSupport` and exact `kp:evidence`. Entities retain their original kind and an explicitly bound domain type. Literals retain declared datatype/language and lexical form; absent datatype metadata stays a string. Numeric types are not guessed from source text.

The graph does not assert these tuples as unconditional facts. For example, a measurement conditional on an experiment remains a claim with that context. Domain shapes should target mapped entities or qualified claim records. A constraint on the employer's type can use a sequence path through `rdf:object` on the relevant employment claim; a constraint on its subject can traverse `rdf:subject`. No flattening silently discards a condition or negative polarity.

`schema/knowledge.ttl` contains the combined product graph, and `schema/mapping.json` connects each RDF record to its canonical document/entity/claim/evidence IDs. `schema/` also includes base/domain/effective ontology and shapes, local dependencies, configuration, full RDF validation report and normalized report. They are all manifest-checksummed. The validation receipt records the engine, policy-derived identity, graph/shapes digests, claim count and outcome; source receipts reference its validation identity.

`verify_product` reconstructs this graph from effective extractions and exported schema inputs, checks the mapping and captured extraction dependency, then reruns the recorded full engine version without provider calls. Bundles can be moved and verified without original sources or credentials. Historical products report SHACL as `not_performed` under their original protocol. A schema-enabled bundle cannot lose its marker/artifacts and silently use that fallback. Checksums and reconstruction establish consistency; publisher authenticity needs independent host trust.

A nonconforming graph retains its reports and completed processing diagnostics, but has no success manifest or source acknowledgements. Shape conformance never establishes factual accuracy, completeness or publication approval; existing semantic/reference checks remain separate.

<a id="extraction-ontology-rdf-term-fidelity-and-review-amendments"></a>
#### RDF term fidelity and review amendments

Schema assembly and bundle comparison preserve typed literal lexical forms: `"01"^^xsd:integer` and `"1"^^xsd:integer` remain different RDF terms. Plain strings and explicit `xsd:string` use their shared RDF 1.1 identity without changing their text. Graph comparison tolerates triple ordering and blank-node labels, but never erases a different numeric lexeme. See [RDF 1.1 literals](https://www.w3.org/TR/rdf11-concepts/#section-Graph-Literal). Binding sidecars include both full canonical and bound vocabulary IRIs, and bindings never match unrelated IRIs by suffix. Applicable bound definitions remain in scoped request context within the declared budget.

For supported legacy source-review amendments of schema-enabled products, `review-schema/` holds a separately validated derived graph and `review_schema_validation` links to the original receipt. Original source acknowledgements and processing schema artifacts remain unchanged. Structured products continue to use their captured extraction/repair protocol.

<a id="extraction-storage"></a>
### Storage and checkpoint setup

<a id="extraction-storage-storage-and-recovery-setup"></a>

Constructing an SDK storage adapter performs no schema initialization. Reuse the
host's configured PostgreSQL engine and initialize deliberately, using the host's
migration authority. Memory stores remain useful for local runs and have
`durable=False`.

```python
from entity_extract import ExtractionClient
from entity_extract.checkpoints import PostgresCheckpointStore
from entity_extract.postgres import PostgresMetadataStore

# existing_engine, provider, policy and these authorization callbacks are host-owned.
metadata = PostgresMetadataStore(
    engine=existing_engine,
    tenant_id=tenant_id,
    authorize=authorize_metadata,
)
windows = PostgresCheckpointStore(
    engine=existing_engine,
    tenant_id=tenant_id,
    authorize=authorize_checkpoint,
)
metadata.initialize()
windows.initialize()
client = ExtractionClient(
    provider=provider,
    policy=policy,
    metadata_store=metadata,
    checkpoint_store=windows,
)
```

For SQL-managed setup, apply metadata migrations [001](packages/entity-extract/migrations/001_metadata.sql)
and [002](packages/entity-extract/migrations/002_indexed_lineage.sql), and completed-window migration
[003](packages/entity-extract/migrations/003_windows.sql). `PostgresMetadataStore.initialize()` also
backfills references recoverable from old snapshots; bundle-only edges discarded
by older producers require replaying the original bundle. Current immutable
payloads are never rewritten. Filtered `query` uses bounded limit/offset pages;
`lineage(subject_id, max_depth=..., max_nodes=...)` reports truncation and unresolved
references rather than claiming a complete corpus traversal.

For an already initialized host ledger, use `LedgerMetadataStore` from
`entity_extract.ledger` and `LedgerCheckpointStore` from
`entity_extract.checkpoints`. Both take the existing ledger, `tenant_id`, `actor`,
current `authorize` callback and optional captured `claim`. They use the ledger's
acceptance/CAS and fencing authority; they do not create a second approval store.
The host supplies these adapters explicitly. Retain current permission and
claim checks on protected reads as well as acceptance. Do not share a mutable
thread-local request session as a storage callback.

A completed-window checkpoint contains exact accepted candidates, support
assessments, admitted spans, context dependencies and original producer evidence.
A fresh client with the same configured store may reuse those records after
current authorization and identity checks. This skips provider work only when all
required source/configuration/context pins remain valid. A durable checkpoint does
not prove its audit bundle is durable; each audit receipt retains its own observed
state. Current consumer execution and usage remain separate from the producer.

Metadata `put_bundle` accepts all immutable records and explicit lineage edges
atomically within its backend transaction. A failed record or revision check
rejects the bundle. Graph commits use separate receipts and recovery boundaries;
see [graph materialization](#extraction-materialization).

The metadata `authorize(action, subject)` callback receives each typed metadata
record for `write`, and each actual `chunk_embed.provenance.ProvenanceEdge` for an
explicit bundle-edge `write`. An edge has `parent_id`, `child_id`, and `relation`;
it has no record identity or independent tenant grant. Its namespace is the trusted
store tenant. The host must authorize the exact edge endpoints and relationship.
Returning false for `write` rejects all mutations, including edge-only bundles.
All record and explicit-edge checks finish before any batch mutation is accepted;
a denied edge rejects accompanying records as well. Existing scope-level reads
still pass `None`, and protected reference reads pass typed lineage references.

<a id="extraction-incremental"></a>
### Incremental reuse and change proposals

<a id="extraction-incremental-incremental-extraction"></a>

`ExtractionClient.plan_incremental(previous, source, **extraction_options)` returns
an `IncrementalPlan`. `extract_incremental(previous, source, plan=plan,
**extraction_options)` returns an `IncrementalResult` containing the new SDK
result and reviewable change proposals. Async counterparts are
`aplan_incremental` and `aextract_incremental`. Options are the same context,
policy, ontology, class scope, reference data, entitlement definitions, and audit
sink used by extraction. No provider calls occur during planning. The offline
[example](packages/entity-extract/examples/incremental_reprocessing.py) demonstrates reuse mechanics;
it makes no model quality or cost claim.

```python
plan = client.plan_incremental(previous_result, edited_document, context=context)
outcome = client.extract_incremental(previous_result, edited_document, plan=plan, context=context)
new_result = outcome.result
for proposal in outcome.changes:
    assert proposal.state == "proposed"
```

Both calls reauthorize the previous and target source reads. Execution recomputes
the plan from current authoritative checkpoints and current configuration; a
changed source, context, model, prompt, policy, ontology, class scope, reference
version, or checkpoint checksum rejects a captured stale plan. The caller's
execution context supplies scope, and extraction/rebinding use fresh child runs.
A plan does not grant permission, approve a claim, or authorize a graph write.

<a id="extraction-incremental-reuse-eligibility"></a>
#### Reuse eligibility

A target window can reuse only a completed accepted checkpoint with complete,
explicit dependencies and a matching computation fingerprint. Existing
source-bound cache fingerprints and generation identities retain their meaning.
The optional computation pin is separate; older results/checkpoints without it
use full extraction. Absent optional pins serialize in their legacy shape.

Mappings require the same logical document and unique source structural paths.
Parser `DocumentSection` ranges and `SectionFingerprint` records are verified
against exact source bytes and source-bound digests. Unique block section paths
provide whole-block mappings. When no path exists, an unchanged block identity
is accepted only within the same source descriptor/version. Repeated text alone
never identifies a section. Missing/ambiguous sections, edited consumed ranges,
or windows that split/merge differently require extraction. A verified range
mapping may relocate an unchanged section within a block; there is no quote
search or Unicode normalization.

All admitted source and context dependencies must map exactly. Deep extraction
consumes previews of every window, so source/layout changes conservatively
invalidate deep work. Opaque planners, verifiers, resolvers, context readers,
ontology retrievers, and custom strategies require full recomputation. Planning
never invokes an opaque ontology retriever. Its target context is explicitly
unresolved until ordinary extraction. Strict-mode checkpoints containing
out-of-vocabulary findings are re-extracted so separated proposals retain target
source support. These conservative decisions are visible on each window.

Chunk/embedding result fingerprints and profile metadata remain invalidation
inputs. Some upstream fingerprints bind the entire generation; edited pipeline
results with those fingerprints therefore fall back to full extraction. This
version does not promise section-level savings for every parser/chunk/embed
pipeline representation. Passing original, structurally mapped document artifacts
supports section reuse without replacing evidence with summaries or vectors.

<a id="extraction-incremental-validation-lineage-and-change-proposals"></a>
#### Validation, lineage, and change proposals

Reuse reconstructs the accepted output (including semantic repairs), validates
it against the original source, and maps every mention/assertion span to the
target. Qualifier, quantity, and lexical source-time references are rebound.
Ordinary extraction validation mints target-generation mention/entity/assertion
identities, support groups, and graph metadata. Assessments are remapped to those
assertions without being turned into approvals.

The configured checkpoint store accepts the rebound target window with its usual
first-winner/CAS/fence semantics; ordinary extraction reloads and validates that
winner. There is no second acceptance authority. Producer provenance remains
linked and unchanged, while content-free incremental reuse events describe the
new consumer. Reused calls are not reported as current provider usage. Original
producer action details remain in the previous protected artifact; current result
actions describe rebinding/cache consumption, not replayed agent calls.

`ChangeProposal` offers `supersede` only when semantic qualifications and exactly
mapped support agree with replacement candidates. Lost/edited evidence produces
`remove` proposals. Every proposal remains `proposed`. Extraction does not delete,
promote, approve, or otherwise mutate graph records.

<a id="extraction-incremental-host-integration"></a>
#### Host integration

The host owns prior-artifact selection, current source identity, permission checks,
review decisions and any graph release workflow. Retain the prior result and
checkpoint store in protected storage, construct the target `ChunkDocument` with
truthful source structure, and retain the returned plan beside the proposed
outcome. A plan is reviewable operational data, not execution authority.

When configuration or ontology changes invalidate work, ordinary extraction
recomputes affected windows. Existing review and approval decisions remain host
records; proposed supersession/removal must pass the host's independent workflow.
No SDK call here edits a document store, starts a worker or publishes a graph.

<a id="extraction-materialization"></a>
### Graph write plans and recovery

<a id="extraction-materialization-protected-graph-write-plans-and-recovery"></a>

`write` / `awrite` persist a complete immutable `WritePlan` before dispatching any
graph mutation. The protected plan includes the exact canonical extraction result,
manifest, mutation/result checksums, pinned baseline revision, operation IDs,
approval references, and partial-result opt-in. Graph operation markers remain the
authority for actual materialization. Metadata observations and coordinator state
do not establish graph writes or policy approval.

```python
from entity_extract.materialization import PostgresWritePlanStore
from entity_extract.writing import recover_write
from chunk_embed.provenance import ExecutionContext

plans = PostgresWritePlanStore(
    engine=existing_engine,
    tenant_id="tenant",
    authorize=host_plan_permission_check,
)
# Explicit installation: also creates the namespace-coordination table.
plans.initialize()
written = client.write(result, plan_store=plans, require_durable_plan=True)

# A fresh client can recover using only the protected plan ID and current context.
recovered = recover_write(
    fresh_client,
    written.plan_id,
    plan_store=plans,
    context=ExecutionContext(tenant_id="tenant", actor_id="current-actor"),
)
```

The same interfaces have memory and existing-host-ledger adapters. Memory is
nondurable, including the default per-client plan store. `WriteResult` reports
`plan_durable` and `coordination_durable`; require durable plan storage explicitly
when process-loss recovery is required. PostgreSQL initialization and packaged
`004_materialization.sql` are explicit; construction performs no schema writes.
`LedgerWritePlanStore` stores plans and decisions through the host's existing
`put_records` / `commit_claim` transaction and captured claim fences. Its explicit
initialization creates only its coordination table. No new approval authority or
source artifact store is created. Configure protected access and retention for
plan payloads, which contain original source text. They never enter audit telemetry.

A store's `get`, `accept`, `get_abandonment`, and `record_abandonment` recheck its
current host callback. Writer callbacks additionally recheck current graph access
and target-bound approval before dispatch, after audit/metadata I/O, and on every
resumed batch. Ordinary candidate persistence does not require human approval.
Incomplete results remain disabled unless explicitly opted in. A recovery of a
partial extraction also requires the current caller's explicit `allow_partial`.

<a id="extraction-materialization-namespace-coordination"></a>
#### Namespace coordination

Memory coordination proves only local cooperation. Configured PostgreSQL/ledger
stores default to PostgreSQL session advisory locks and durable active-plan
reservations. The lock uses a dedicated unpooled connection to the same configured
database, avoiding starvation of the operational pool. Hosts using custom
connection creation can inject `PostgresNamespaceCoordinator(connector=...)` with
their existing auxiliary connector. Lock acquisition has a bounded timeout;
cancellation waits for the acquiring worker and releases any acquired lock.

All cooperating writers must use the same tenant/namespace coordinator. A lease
covers manifest planning and all bounded batches. A failed partial plan retains its
reservation across processes, allowing that exact plan to resume while preventing
another writer from consuming its pinned revisions. Successful authoritative
completion releases the reservation even if metadata persistence later fails.
A subsequent worker can also reconcile a completed reservation through graph
markers. No global transaction spans graph, plan store, metadata, and audit.
Out-of-band graph writes or connection failures may produce revision conflicts;
the SDK preserves the exact plan and refuses to silently rebase it.

The public coordinator interface is `acquire(namespace)` returning a lease with
`active_plan_id`, `reserve(plan_id)`, `complete()`, and `release()`. Host alternatives
retain their own lock/fence authority. An explicit `namespace` write option can
supply a stable host backend namespace; use the same value during recovery.
Default durable-adapter namespaces use adapter kind and graph name. Include endpoint
identity in an explicit host namespace when coordinating multiple installations.

<a id="extraction-materialization-failed-acknowledgements-and-later-observations"></a>
#### Failed acknowledgements and later observations

Exceptions expose `plan_id`, the exact `manifest` when available, `metadata`, actual
observed `receipts`, and plan storage state. A failed acknowledgement first records
an unknown observation; a readable matching graph marker can append a later applied
snapshot without turning the transport error into success. If permissions are lost
after a committed write, its observed receipt remains applied. Denial cannot make
an observed write unknown or erase it. Recovery uses the original mutation layout,
checksums and baseline and appends observations in an independent execution.

```python
try:
    client.write(result, plan_store=plans)
except Exception as failure:
    # Store these references in the host's protected operational recovery state.
    plan_id = failure.plan_id
    observed_receipts = failure.receipts
```

Metadata uses atomic bundle acceptance, including proposed/applied snapshot pairs.
A metadata outage cannot destroy the previously accepted plan or authoritative
graph marker. Synchronous stores, graph calls, coordination and audit checkpoints
are offloaded from the async event loop. No source text, vectors, provider request
bodies, credentials, or full mutation payloads are added to audit event details.

<a id="extraction-materialization-governed-abandonment"></a>
#### Governed abandonment

A permanently failed or revoked plan need not reserve a namespace forever.
`abandon_write` / `aabandon_write` require an explicit current host
`graph_plan_abandon` authorizer. They reconcile every readable graph marker,
persist an immutable administrative decision bound to the exact manifest, retain
observed-prefix receipts and unobserved operation IDs, and release only that plan's
reservation. They never delete graph data, approve a claim, or run on a timer.
Future SDK resume of an abandoned plan is prohibited.

```python
from entity_extract.writing import abandon_write, reconcile_write

decision = abandon_write(
    client,
    plan_id,
    plan_store=plans,
    context=current_admin_context,
    reason_code="approval_revoked",
)
status = reconcile_write(
    client,
    plan_id,
    plan_store=plans,
    context=current_read_context,
)
```

If marker lookup itself fails, abandonment fails and retains recovery state.
An absent marker remains unobserved, not a fabricated failure. Already-dispatched
external requests may finish later; read-only reconciliation remains available
after abandonment and records the authoritative late receipt in its returned
observation. A later writer retains graph revision checks. The host must account
for unresolved external writes when choosing to abandon; abandonment is not a
distributed cancellation or a graph rollback.

<a id="extraction-projections"></a>
### Portable projections and evidence neighborhoods

<a id="extraction-projections-portable-evidence-projections"></a>

`entity_extract.projections` is a downstream module. It imports no GraphRAG,
network, model, tokenizer, RDF, graph engine, or dataframe implementation. Canonical
entity/assertion IDs, original source spans, source versions, metadata, and producer
provenance remain in a typed `EvidenceProjection` sidecar. Its digest pins the
entire serialized result; its source digest independently pins document content,
structure, native evidence, and generation identity. Neither digest grants access
or authenticates an untrusted producer.

```python
from entity_extract.projections import GraphRAGExport, ProjectionClient

projection_client = ProjectionClient(authorize=host_current_permission_check)
projection = projection_client.project(result, context=current_context)

# Consumer 1: the candidate/evidence compatibility DTO.
candidate = projection_client.to_candidate_set(projection, context=current_context)

# Consumer 2: a typed GraphRAG BYOG table interchange.
exported = projection_client.export_graphrag(projection, context=current_context)
wire = exported.model_dump_json()
parsed = GraphRAGExport.model_validate_json(wire)
restored = projection_client.import_graphrag(
    parsed, source=trusted_original_document, context=current_context
)

status = projection_client.status(
    projection, source=current_document, result=current_result, context=current_context
)
```

`to_candidate_set` delegates to `ExtractionResult.as_candidate_set`; it preserves
all mention and relationship support spans. Import reconstructs no claims from
lossy tables: it checks the full sidecar, source binding, canonical IDs, exact
quote ranges, qualifier support, and deterministic table/mapping reconstruction.
A changed source raises `ConflictError`; inconsistent tables or source grounding
raise `ValidationFailure`. Call `status` with the current extraction to detect a
new model, prompt, ontology, reference data, or strategy fingerprint even when the
source text has not changed. The host decides which result revision is current.

<a id="extraction-projections-supported-interchange"></a>
#### Supported interchange

The explicit scope is `graphrag_byog_structural_claims_v1`. Official Microsoft
GraphRAG documents BYOG entity/relationship tables plus optional text units,
normally stored as Parquet. Its minimum graph table fields are reproduced here.
[GraphRAG BYOG documentation](https://microsoft.github.io/graphrag/index/byog/)

Each canonical entity becomes an entity row. Each assertion becomes an additional
`source_claim` entity row retaining its exact semantic JSON and source quotations.
Relationship rows connect that claim to its subject and, for resource-valued
claims, object. They express structural roles. A negative, conditional, attributed,
temporal, uncertain, or literal claim therefore cannot silently become a positive
entity-to-entity relationship. Literal values and datatype/language stay on the
claim and in the full sidecar; they are not invented resource identities. Source
support assessments and candidate/publication state remain separate fields.

Canonical mappings identify every table row and assertion role. Entity titles use
collision-safe canonical aliases because GraphRAG relationships identify endpoints
by their titles. Table IDs remain canonical IDs or deterministically derived role
IDs; the implementation does not invent UUIDs. Text-unit rows are exact original
support excerpts, with separate mappings for their document, generation, source
version, block, offsets, and native evidence references.
[GraphRAG output schema](https://microsoft.github.io/graphrag/index/outputs/)

All weights are explicitly **structural unit weights of 1.0**, never confidence or
model strength. Human-readable numeric IDs are deterministic per-table ordinals.
No token count, generated description, embedding, community, report, approval,
model call, or storage receipt is invented. No GraphRAG runtime is initialized.
JSON export is a portable typed interchange, **not a complete runnable GraphRAG
index**. A host may convert these rows to Parquet using its own dataframe adapter.
Local/DRIFT retrieval additionally needs the framework's configured embeddings and
workflows; community summaries and answers remain downstream.
[GraphRAG local search](https://microsoft.github.io/graphrag/query/local_search/)
The SDK versions its structural interchange contract; no general framework/version
compatibility is claimed.

<a id="extraction-projections-permissions-and-bounded-neighborhoods"></a>
#### Permissions and bounded neighborhoods

The optional host callback receives `phase`, `context`, and `inputs` as keyword
arguments and must return exactly `True`. Every operation rechecks the current
source, native evidence, individual spans, entities/assertions, provenance, and
protected metadata references. Cross-tenant reads fail. Omitted callbacks support
local in-memory use only; production hosts supply their authority. Failures expose
no partial result. Exported files contain protected source text and belong in the
host's authorized artifact storage; this module does not create a competing store.

```python
context = projection_client.neighborhood(
    projection,
    root_ids=(entity_id,),
    max_hops=1,
    max_entities=20,
    max_assertions=30,
    max_evidence_chars=10000,
    max_evidence_bytes=40000,
    context=current_context,
)
```

Neighborhoods contain selected canonical entities, mentions, claims, all supporting
spans, and support assessments. They do not include the full-result sidecar or
full document. Counts/hops and quote codepoint/UTF-8 budgets are enforced; quote
budgets count every returned quote, including repetitions. A claim and all support
spans enter together or are omitted, and `truncated` reports omitted reachable
context. These are evidence quote budgets, not token or complete JSON size claims.
The source and result digests permit later stale checks. They are retrieval
structures and cannot establish truth or approve a claim.

Run the offline mechanical example:

```shell
python packages/entity-extract/examples/projections.py --output /tmp/projection-example
```

<a id="evaluation"></a>
## 25. Independent knowledge evaluation


<a id="evaluation-guide"></a>
### Metrics, judges, provenance and comparison

<a id="evaluation-guide-evaluation-guide"></a>

An independently installable, offline-first Python SDK for evaluating saved
entities, relationships, source claims and their cited evidence. Custom metrics,
optional semantic judges and built-ins share versioned reports and detailed
provenance. Python 3.11+; the core needs only Pydantic and monitoring-audit.

```sh
uv pip install knowledge-eval
# Optional explicit HTTP completion provider:
uv pip install 'knowledge-eval[http]'
```

In this checkout install local dependencies instead:

```sh
uv pip install -e packages/monitoring-audit -e 'packages/knowledge-eval[http]'
```

<a id="evaluation-guide-external-knowledge-and-custom-metrics"></a>
#### External knowledge and custom metrics

```python
from knowledge_eval import (
    EvaluationCase,
    EvaluationSuite,
    FunctionMetric,
    KnowledgeEvaluator,
    KnowledgeSnapshot,
    MetricDefinition,
)
from knowledge_eval.builtin import reference_integrity, source_span_fidelity

snapshot = KnowledgeSnapshot(
    id="invoice-knowledge",
    revision="1",
    producer={"name": "my-extractor", "revision": "2026-11"},
    sources=({"id": "block-1", "version": "1", "text": "Zoë paid €5."},),
    entities=({"id": "zoe", "label": "Zoë"},),
    claims=(
        {
            "id": "payment",
            "subject_id": "zoe",
            "predicate": "paid",
            "literal": "€5",
            "evidence_ids": ("span-1",),
        },
    ),
    evidence=(
        {"id": "span-1", "source_id": "block-1", "start": 0, "end": 12, "quote": "Zoë paid €5."},
    ),
)


def currency_retained(case, context):
    return [
        {
            "value": float("€" in (claim.literal or "")),
            "denominator": 1,
            "subject_refs": (claim.id,),
        }
        for claim in case.snapshot.claims
    ]


currency = FunctionMetric(
    MetricDefinition(
        id="finance:currency-retained",
        revision="1",
        meaning="Payment amounts retain their euro currency",
    ),
    currency_retained,
)
evaluator = KnowledgeEvaluator(
    EvaluationSuite(
        metrics=(reference_integrity(), source_span_fidelity(), currency),
    )
)
report = evaluator.evaluate([EvaluationCase(id="invoice", snapshot=snapshot)])
assert all(score.value == 1 for score in report.aggregates)
```

Run the complete [external/custom/baseline example](packages/knowledge-eval/examples/external.py):

```sh
python packages/knowledge-eval/examples/external.py
python packages/knowledge-eval/examples/external.py --output /authorized/path/report.json
```

Functions receive `(EvaluationCase, MetricContext)` and may be sync or async.
They return a `MetricObservation`, a matching mapping, or a sequence of either.
Objects implementing `Metric.definition` and `Metric.evaluate(case, context)`
work too. `await evaluator.aevaluate(...)` is required inside an event loop.

Define units, direction, config, requirements and reducer revision explicitly.
Requirements currently expose `labels`, `sources`, `coverage` and `ontology`.
Custom checks can return their own unmet-precondition observations. Choose
`aggregation="custom"` with a versioned `reducer_revision` and a `FunctionMetric`
reducer for domain aggregation. Built-in precision/recall/F1 use sufficient counts,
not averages of case F1. Reducers may be synchronous or awaitable and run under
the metric deadline. Each metric is invoked once per case, in suite order.
No plugin is imported or executed from a serialized report/configuration.

Extensions are trusted Python, not sandboxed. Async code must cooperate with
cancellation. Synchronous callbacks must return promptly: Python cannot preempt
arbitrary synchronous Python code. Use async metrics for bounded I/O. A metric can
call `context.checkpoint(observation)` to retain completed item findings if later
work fails. `context.source(id)` resolves inline or explicitly authorized host
sources and checks a declared content hash.

<a id="evaluation-guide-built-in-measurements"></a>
#### Built-in measurements

- `reference_integrity()`: endpoint/evidence references and source-span bounds.
- `source_span_fidelity()`: exact Unicode character offsets and quoted source text.
- `duplicate_rate(kind="claim" | "entity")`: exact claim duplicates; entities
  require the same explicit `attributes.canonical_id` to count as duplicates
  across different IDs. Identical names alone do not establish identity.
- `processing_coverage()`: accepted units from an explicit coverage manifest.
- `label_score(kind="claim" | "entity", score="precision" | "recall" | "f1")`:
  exact aligned, qualifier-sensitive comparison with `ReferenceKnowledge`.
- `ontology_conformance()`: explicit type/predicate membership and domain/range
  constraints, not a general RDF reasoner.

Reference labels carry their revision, entity alignment, reviewed scope,
annotation schema, completeness and optional adjudication references. Predicted
IDs map to reference IDs through `entity_alignment`. `scope_entity_ids` and
`scope_claim_ids` restrict the **predicted** items being evaluated; `None` means
all items, while an empty tuple means none. The provided label collections must
describe that same reviewed scope. Precision/F1 require `exhaustive=True`.
Positive-only labels support recall over known reviewed items. Missing labels,
unknown source content and zero denominators stay unassessed. Processing coverage
does not establish semantic completeness or recall.

<a id="evaluation-guide-detailed-provenance"></a>
#### Detailed provenance

Every report returns immutable `EvaluationProvenance` containing typed records:

| Record | Retained metadata |
| --- | --- |
| Evaluation execution | Run/operation/attempt/parent/rerun IDs, actor/policy/scope, UTC times, monotonic duration, status/stopping reason, suite and budget configuration, SDK/Python revisions. |
| Input manifest and items | Dataset/case/snapshot/source identities and revisions, hashes, producer configuration, coverage, ontology digest, upstream manifests, original item IDs and evidence offsets. |
| Label manifest and items | Label digest/revision, reviewed scope, exhaustiveness, entity alignment revision, schema, review status/references, individually navigable reference entities/claims. |
| Metric definition/execution | Versioned definition/configuration, meaning, implementation, units, direction, requirements, reducer, consumed inputs, item findings, timings, call references and issue reasons. |
| Judge call | Actual attempt and retry identities, configured/reported model revision status, request/context hashes, exact context selection, rubric/prompt/schema revisions, settings, request ID, response artifacts, timing/outcome and reported usage. |
| Observation and aggregate | Evaluated item/evidence/label references, verdict/score/reason, protected explanation, sufficient counts, contributing findings, slice and reducer. |
| Comparison | Baseline/candidate IDs, scoring fingerprint, incompatibility reasons, threshold digest and metric deltas. |
| Artifact | Content hash/size/schema, protected reference, observed persistence status and actual receipt where available. |

Execution identity differs from content identity: identical reruns have equal
input fingerprints and independent executions. Explicit `used`, `generated_by`,
`derived_from`, `evaluates` and `compared_with` edges connect records.
Pass `code_revision=` to `KnowledgeEvaluator` to record a host-supplied execution
code revision; absent revisions remain unknown and no Git lookup is performed.

```python
lineage = report.provenance.lineage(report.aggregates[0].id, max_depth=12, max_nodes=1000)
assert not lineage.truncated
source_records = [r for r in lineage.records if r.record_type == "source"]
```

The traversal reports missing references and bounds. Composition
`consumer.provenance.compose(upstream.provenance)` returns a new bundle atomically;
conflicting immutable IDs and unauthorized tenant/workspace/corpus scopes fail.
Completeness (`complete`, `partial`, `unknown`), execution status and durability
are independent. Declared external history is not SDK verification. Known gaps
remain partial and unknown history never becomes complete through composition.

Source text, original producer bundles, judge requests/responses and explanations
remain protected content in the report/artifacts. Do not put full reports in
logs. Inject `monitor=` and optionally the host's existing `audit=AuditClient(...)`
to emit content-free execution facts. The evaluator creates no second audit store.

<a id="evaluation-guide-optional-semantic-judges"></a>
#### Optional semantic judges

`source_support(provider)` and `meaning_preservation(provider)` evaluate each
claim against **its citations**, not outside knowledge. `JudgeProvider` receives
an explicit request/context and returns a `JudgeResponse`. Local providers declare
`identity.remote=False`; remote use needs both opt-in and current host authority.

```python
from knowledge_eval.judges import HTTPJudgeProvider, JudgePolicy, source_support

judge = HTTPJudgeProvider(
    model="your-model", base_url="https://your-gateway/v1", api_key_env="JUDGE_API_KEY"
)
support = source_support(
    judge,
    policy=JudgePolicy(
        allow_remote=True,
        surrounding_chars=0,
        max_context_chars=16000,
    ),
)
# Supply your application's real current authorizer:
# evaluator = KnowledgeEvaluator(EvaluationSuite(metrics=(support,)), authorize=host_authorizer)
```

Authority is checked for evaluation, source resolution, each remote call, and
response acceptance. Judge identity is captured when the suite is constructed and must remain stable
on the provider. Actual reported response model/revision is retained in call
provenance, including when it differs from the requested model; the evaluator
does not share extraction's response-model alias allowlist. Pin and review your
gateway routing when reproducible comparisons matter.

Default budgets: sequential execution, 60 seconds per async
metric, 30 seconds per judge attempt, 100 judge attempts per run, zero retries.
Configure budgets on `EvaluationSuite`. Opt-in retries apply only to explicitly
retryable transport failures, with a separate provenance record for every attempt.
Too much cited context is unassessed rather than silently truncated. Insufficient
evidence stays distinct from contradiction. Existing extraction verdicts remain
producer observations, not independent judge findings. No provider/model discovery
or remote calls occur on import, construction or deterministic evaluation.

<a id="evaluation-guide-baseline-comparisons-ci-and-export"></a>
#### Baseline comparisons, CI and export

```python
from knowledge_eval import Threshold, compare, export_report

comparison = compare(
    report,
    report,
    thresholds=(
        Threshold(metric_id="finance:currency-retained", minimum=0.95, maximum_regression=0.02),
    ),
)
assert comparison.passed
# An explicit destination is required. Existing files are preserved by default.
# receipt = export_report(report, "/authorized/path/report.json")
```

Comparisons pin case IDs, dataset/source/label versions, slices, ontology and
scoring/judge configuration, including observed model identities. Extraction
producers may differ. Missing model revisions stay unknown: comparable does not
mean a stochastic or unpinned model run is reproducible. Unknown/unassessed/failed
required scores never pass thresholds. There is no default overall quality score
or production qualification certificate.

`export_report(..., format="jsonl")` emits two versioned envelope lines: report
and provenance. `load_report(path)` reads both formats. A separate export receipt
hashes the final bytes after an explicit atomic local write; the original report
remains `returned_only`. The receipt proves the observed local write, not remote
replication or approval. Host persistence is explicit and remains host-owned.

<a id="evaluation-guide-sdk-integration"></a>
#### SDK integration

Install `entity-extract[eval]`. Import
`entity_extract.knowledge_evaluation.from_extraction(result)`. Supply an independent `EvaluationContext`
matching the producer's tenant/workspace/corpus when the result is scoped.
The adapter preserves original IDs, evidence/qualifiers/coverage, upstream
manifests, typed original records and the full producer metadata/provenance.

Run [sdk_adapter.py](packages/knowledge-eval/examples/sdk_adapter.py) against a saved `ExtractionResult`
JSON file. No extraction rerun is performed.

`adapt_legacy_metric(definition, scorer, predicted_adapter=..., labeled_adapter=...)`
explicitly adapts tuple/`ScoredObservation` scorers. Missing labels never receive
invented gold. `project_legacy(report, artifact_ref=..., authorize=..., store=...)`
exports authorized, loss-aware aggregate summaries. Full provenance remains in
the referenced report; legacy summaries must not be reaggregated. A report
reference alone is not a materialization receipt. Existing legacy evaluator and
experiment APIs remain unchanged.

<a id="evaluation-guide-validation-and-limits"></a>
#### Validation and limits

```sh
python -m pytest -c pyproject.toml packages/knowledge-eval/tests
python -m build packages/knowledge-eval
```

Versioned structural schemas live in [schemas/](packages/knowledge-eval/schemas). Fixture tests demonstrate
mechanics, not real-world model quality. No extraction execution, retrieval or
answer evaluation, graph mutation, automatic publication gate, general reasoning,
autonomous repair, implicit caching or durable scheduler is provided.

<a id="evaluation-api"></a>
### Input contracts, references and operations

<a id="evaluation-api-api-and-operations-reference"></a>

This reference complements the [guide](#evaluation-guide). Public root imports are the
contracts, evaluator, suite/metric abstractions, context/provenance, report,
comparison and export functions. Built-ins live in `knowledge_eval.builtin`;
judge types live in `knowledge_eval.judges`. Models support Pydantic
`model_validate`, `model_dump(mode="json")`, `model_dump_json` and
`model_validate_json`. Versioned schemas describe serialized structure; they do
not execute an evaluation or establish factual quality.

<a id="evaluation-api-input-contracts-and-source-identity"></a>
#### Input contracts and source identity

`KnowledgeSnapshot(id, revision, ...)` groups `SourceBlock`, `Entity`, `Claim`
and `EvidenceSpan` records. IDs must be unique across all four collections and
upstream producer records, even across different item types. `Claim` requires
exactly one `object_id` or `literal`; optional datatype, language and JSON
qualifiers preserve its meaning. A predicate is an explicit string. No implicit
vocabulary, entity resolution or text normalization runs on ingestion.

A source requires `id` and `version`; provide inline `text`, a declared SHA-256,
and/or a protected `artifact_ref`. `source_resolver(source)` may return text or
an awaitable text value. It is invoked only for sources without inline text,
with explicit `resolve_evaluation_source` authority. The returned text is checked
against `content_sha256` when declared. Missing content stays unresolved; a
reference does not prove content is available or persisted.

Spans index the exact source using half-open Python Unicode codepoint offsets:
`text[start:end]`. UTF-8 byte offsets and JavaScript UTF-16 offsets differ for
some characters. No normalization, quote search or offset repair occurs. The
input deliberately permits dangling references and malformed ranges so integrity
metrics can report their defects; duplicate IDs and ambiguous claim object forms
are construction errors. Supply `quote` for source-span fidelity. A correct
quotation can still cite text that does not entail the proposed claim.

`ProcessingCoverage(expected, accepted, failed=0, pending=0)` requires the counts
to sum exactly to expected units. `OntologyConstraints(id, revision, ...)` accepts
explicit types, predicates, domains and ranges. These are neutral constraints;
there is no RDF loader or general OWL inference inside this SDK.

`EvaluationCase(id, snapshot, dataset_id="inline", dataset_revision="1",
reference=None, slices=())` binds predictions, reviewed labels and optional slices.
Evaluation requires a nonempty collection of cases with unique case IDs. It
materializes that collection before scoring; there is no streaming report API or
async-input iterator. Use bounded host batches for a very large dataset and
retain sufficient counts if combining results independently.

<a id="evaluation-api-reviewed-references"></a>
#### Reviewed references

`ReferenceKnowledge` requires an ID and revision. Its `entities` and `claims`
represent reviewed targets; `entity_alignment` maps predicted entity IDs to
reference IDs, with `alignment_revision="1"` by default. Matching compares exact
predicate, aligned endpoints, literal, datatype, language and qualifiers. Entity
matching uses aligned identity and types, rather than approximate label similarity.

Set `exhaustive=True` only for a completely reviewed scope. Precision and F1
otherwise return `nonexhaustive_labels`; recall can measure known positive labels.
`scope_entity_ids` and `scope_claim_ids` select predicted IDs: `None` means all,
`()` means none. The supplied reference collections must describe the same
reviewed scope. An adjudicated reference requires `review_refs`; the default
review status is `reviewable`, with annotation schema
`knowledge-eval:references:1.0`. A label revision is a host assertion, not an
SDK review decision.

For example, extend the README's `snapshot` with a reviewed exact target:

```python
from knowledge_eval import EvaluationCase, EvaluationSuite, KnowledgeEvaluator, ReferenceKnowledge
from knowledge_eval.builtin import label_score

reference = ReferenceKnowledge(
    id="reviewed-payment",
    revision="2",
    exhaustive=True,
    entities=snapshot.entities,
    claims=snapshot.claims,
    entity_alignment={"zoe": "zoe"},
)
report = KnowledgeEvaluator(
    EvaluationSuite(
        metrics=(label_score(kind="claim", score="f1"),),
    )
).evaluate([EvaluationCase(id="payment-case", snapshot=snapshot, reference=reference)])
assert report.aggregates[0].value == 1
```

<a id="evaluation-api-metric-extension-contract"></a>
#### Metric extension contract

`FunctionMetric(definition, scorer, reducer=None)` wraps a trusted callback.
`MetricDefinition` requires `id`, `revision` and human-readable `meaning`.
Defaults are unit `ratio`, direction `higher`, aggregation `mean`, item scope
`case`, empty requirements/config, and normalization policy `none`. Record
`implementation`, `package_version`, `code_revision` and `matching_policy` when
known. IDs must be unique within a suite. Configuration records describe supplied
code; deserializing configuration never imports arbitrary extensions.

Return one `MetricObservation`, a compatible mapping, or a list/tuple of either.
The default observation is `assessed`, denominator 1. Set a finite numeric value
or sufficient counts appropriate to the reducer. Missing required labels,
sources, coverage or ontology prevent invocation and yield `unassessed`.
Other domain preconditions belong in the scorer. Empty findings produce
`no_eligible_items`. An unassessed/failed finding cannot carry a numeric value.
Zero denominators and missing necessary scores become unassessed.

`mean` averages assessed observation values equally; `ratio` weights by
observation denominators, using `numerator` where supplied. `sum` sums values.
Precision, recall and F1 sum `tp`, `fp`, `fn` across observations before deriving
the score. They do not average per-case F1. A `custom` aggregation requires a
`reducer_revision` and callable reducer. It receives only assessed observations
and may return a value, `None`, or an awaitable of either.

```python
from knowledge_eval import FunctionMetric, MetricDefinition, MetricObservation


async def source_count(case, context):
    return MetricObservation(value=len(case.snapshot.sources), denominator=1)


async def total(observations):
    return sum(item.value for item in observations if item.value is not None)


metric = FunctionMetric(
    MetricDefinition(
        id="domain:source-count",
        revision="1",
        meaning="Sources per case",
        unit="count",
        direction="neutral",
        aggregation="custom",
        reducer_revision="sum-v1",
    ),
    source_count,
    reducer=total,
)
```

`MetricContext.source(id)` is async and records consumption. `checkpoint(finding)`
retains completed findings if subsequent work fails. On success return each
finding once, including checkpointed findings; the saved list is used on failure. `artifact(kind, content)` records protected in-memory
content and a content fingerprint, without claiming external persistence.
Extensions run in process with host privileges. An async timeout cannot preempt
blocking synchronous Python; use cooperative async I/O for work that needs bounds.

<a id="evaluation-api-execution-failures-and-thresholds"></a>
#### Execution, failures and thresholds

`KnowledgeEvaluator(suite, authorize=None, source_resolver=None, monitor=None,
audit=None, code_revision=None)` supports `evaluate(cases, context=...)` and
`await aevaluate(...)`. The sync entry point raises inside an active event loop.
Execution is sequential in case and suite order. Every run gets independent
execution identity even when its input digest matches a prior run.

`EvaluationSuite` defaults are `metric_timeout_seconds=60`,
`judge_timeout_seconds=30`, `max_judge_calls=100`, `judge_retries=0`, and no
thresholds. Timeouts must be finite and positive; judge budgets nonnegative.
Metric and reducer failures produce failed observations/issues and a partial
report while retaining completed findings. Denial and cancellation stop work and
raise `EvaluationDenied` or `EvaluationCancelled`; their `.report` contains the
captured report. Scope errors detected before execution can raise ordinary
`PermissionError`. Do not catch cancellation as successful completion.

Aggregates exist for the whole dataset and each declared slice. They expose
`value`, `denominator`, sufficient `counts`, assessed/unassessed/failed totals,
contributing references and reducer identity. Inspect these alongside
`report.status`; a high value can have incomplete coverage.

`Threshold(metric_id, slice=None, minimum=None, maximum=None,
maximum_regression=None)` requires at least one explicit bound. Required missing,
failed or unassessed findings cannot pass. Regression requires `compare` with a
baseline; neutral direction cannot define regression. `report.passed` and
`comparison.passed` are false without explicit threshold results. Passing a host's
chosen thresholds does not grant graph approval or publish anything.

<a id="evaluation-api-permission-and-persistence-boundaries"></a>
#### Permission and persistence boundaries

`EvaluationContext` records run/operation/attempt, parent/rerun, actor, policy and
scope identities. Snapshot tenant/workspace/corpus values must match the current
context wherever declared. Host authorization uses `authorize(action, target)`
and must return exactly `True`. Evaluation checks `evaluate` on each case;
remote judges additionally require `judge_remote` and `accept_judge_response`.
Source resolution and export have their own checks. Local deterministic evaluation
can omit an authorizer. A remote judge requires one plus `JudgePolicy.allow_remote`.

The report includes protected source text, original producer artifacts and judge
artifacts. Monitoring/audit emit content-free operational facts through supplied
sinks. Report provenance defaults to `returned_only`; completeness, execution
status and durability are independent. `export_report` requires an explicit
existing parent directory and preserves an existing file unless `overwrite=True`.
It writes JSON or two-envelope JSONL atomically locally, returns a receipt hashing
the bytes, and does not mutate the original report's durability. `load_report`
validates either format. There is no built-in database or report-retention service.

<a id="evaluation-api-troubleshooting"></a>
#### Troubleshooting

| Observation | What to inspect |
| --- | --- |
| `unresolved_source` | Inline text, authorized resolver, source ID and content hash. |
| `quote_mismatch` / `invalid_span` | Original Unicode text and codepoint ranges; avoid normalization. |
| `missing_labels` / `nonexhaustive_labels` | Reference presence, reviewed scope and exhaustiveness. |
| `metric_failed` / `metric_timeout` | Callback contracts, checkpointed observations and async cooperation; errors are summarized. |
| `context_budget_exceeded` | Judge citations plus surrounding context; excess is not silently truncated. |
| Incomparable baseline | Case/dataset/source/label versions, slices, ontology and scoring/judge identities. |
| Unknown usage or model revision | Preserve unknown state; absent telemetry is not zero cost or a reproducibility guarantee. |

Run representative reviewed datasets separately from fixture checks. An exact
reference check, ontology membership check, judge verdict and production approval
each answer a different question; none subsumes all the others.

<a id="orchestration"></a>
## 26. Workflows and knowledge products


<a id="orchestration-api"></a>
### Core API, configuration and recovery

<a id="orchestration-api-core-api-and-configuration-reference"></a>

Use [the SDK guide](#orchestration) for the end-to-end execution, evidence and recovery model. This reference describes the public Python contracts. Import core classes from `knowledge_orchestrator`; Temporal is explicitly imported from `knowledge_orchestrator.temporal`. The optional directory-to-product API has its own [product guide](#orchestration-products) and [semantic amendment guide](#orchestration-semantic-review).

<a id="orchestration-api-constructing-an-orchestrator"></a>
#### Constructing an orchestrator

`Orchestrator(config, **dependencies)` validates an `OrchestratorConfig`, mapping, JSON file or YAML file before running work. `Orchestrator.from_config(value, **dependencies)` is equivalent. YAML requires the `yaml` extra. Configuration models are frozen Pydantic models with extra fields forbidden, schema version `1.0`, and nonfinite numbers rejected. Use `model_copy` to derive configurations; pass the derived value through `Orchestrator` to revalidate it.

| Dependency | Default and purpose |
| --- | --- |
| `registry` | `builtin_registry()` with native parsing/chunking and structural assessment |
| `run_store`, `artifact_store` | `MemoryRunStore()` and `MemoryArtifactStore()`; process-local |
| `policy` | `ExecutionPolicy()`; remote processing consent is false |
| `authorizer` | Explicit callback, otherwise `policy.authorizer`; trusted local execution when omitted |
| `evaluator` | Use the workflow's `.evaluation` output when present, otherwise an empty assessment |
| `planner` | Stop when goals pass; otherwise try the next configured recipe, then request review |
| `selector` | Rank existing eligible candidates by satisfaction, unmet required gates, diagnostic count, attempts and recipe order |
| `sinks` | Empty tuple; explicit candidate staging adapters only |
| `monitor` | Active monitoring scope or SDK default |
| `batch_evaluator` | No corpus-level remediation callback |
| `sources`, `dependencies`, `withdrawal_handler` | Optional source synchronization integration |
| `attempt_authorizer` | Optional host callback reevaluated before every provider attempt |

Injected evaluator, planner, selector and batch evaluator callbacks have corresponding `*_revision` parameters. For durable stores, give each callback a stable revision or a `.revision` attribute. A callback may expose `.configuration_digest` as well. Unversioned local callbacks receive instance-specific pins; replacing the instance cannot establish resume equivalence. Each sink needs an `id` and `revision` and may expose a configuration digest.

`builtin_registry(parser=None, chunking=None, embeddings=None, extraction=None, evaluator=None)` accepts already configured SDK clients. Merely injecting an embedding/extraction client does not add a workflow step. Use `default_workflow(include_embeddings=True, include_extraction=True)` to request those steps explicitly. In particular, an embedding client cannot be inferred from a model name in orchestration JSON. Keep credentials in injected clients and protected host configuration; `from_config` rejects common credential keys recursively.

<a id="orchestration-api-workflow-and-recipe-contracts"></a>
#### Workflow and recipe contracts

`WorkflowDefinition(id, revision='1', steps=())` validates the DAG and provides `order()`. Each `StepSpec` has a nonempty identifier containing letters, digits, underscores or hyphens; `plugin`; `inputs`; `outputs`; `config`; `after=()`; `when=None`; and `optional_inputs=()`.

Input reference `$source` supplies bytes. Other references use `step_id.port`; only declared output ports are valid. `after` adds ordering without passing a value. `Condition(source=..., path=(), equals=True)` compares a referenced value, optionally traversing mapping keys. A skipped conditional step contributes no output. A downstream branch join must list a potentially missing port in `optional_inputs`; its value is `None`. Neither YAML nor JSON imports plugin code.

`Recipe(id, revision='1', parameters={})` overrides configuration by step ID. Unknown step IDs fail construction. `ProductSpec` defaults to retrieval and extraction goals, one `baseline` recipe, no required gates, no dataset/ontology references, and `allow_partial_outputs=False`. Recipes must have unique identities and goals/recipes cannot be empty. The controller chooses only from this catalog; it does not generate new configurations.

The following small workflow is entirely local and exercises both a registered plugin and two configured recipes:

```python
from knowledge_orchestrator import (
    Evaluation,
    GateResult,
    Orchestrator,
    OrchestratorConfig,
    PluginRegistry,
    ProductSpec,
    Recipe,
    StepPlugin,
    StepSpec,
    WorkflowDefinition,
)


async def transform(inputs, context, config):
    context.remaining_seconds()
    text = inputs["source"].decode("utf-8")
    return {"text": text.upper() if config.get("uppercase") else text}


async def assess(outputs, context):
    return Evaluation(
        gates=(
            GateResult(
                id="uppercase",
                category="retrieval",
                passed=outputs["transform.text"].isupper(),
                basis="heuristic",
            ),
        )
    )


registry = PluginRegistry().register(
    StepPlugin(
        id="transform",
        revision="1",
        execute=transform,
        inputs={"source": "bytes"},
        outputs={"text": "text"},
    )
)
workflow = WorkflowDefinition(
    id="local",
    steps=(
        StepSpec(
            id="transform",
            plugin="transform",
            inputs={"source": "$source"},
            outputs={"text": "text"},
        ),
    ),
)
config = OrchestratorConfig(
    workflow=workflow,
    product=ProductSpec(
        id="local-product",
        goals=("retrieval",),
        recipes=(
            Recipe(id="baseline"),
            Recipe(id="uppercase", parameters={"transform": {"uppercase": True}}),
        ),
    ),
)
engine = Orchestrator(
    config, registry=registry, evaluator=assess, evaluator_revision="uppercase-v1"
)
report = engine.run(b"Local synthetic source.")
assert report.selected.recipe_id == "uppercase"
assert report.quality_status == "assessed"
assert engine.result_outputs(report)["transform.text"] == "LOCAL SYNTHETIC SOURCE."
```

A heuristic gate makes this demonstration assessed, never benchmark qualified. The fuller [offline example](packages/knowledge-orchestrator/examples/offline.py) demonstrates a conditional branch, join and Pydantic-backed schema. `register_schema(name, validator)` requires an unused schema name and a validator that returns exactly `True` or raises; use serializable mappings when recovered values must preserve that schema meaning.

<a id="orchestration-api-resource-budgets-and-units"></a>
#### Resource budgets and units

`RunBudget` applies to the entire run. Batch parents additionally reserve shared provider attempts/spend and bound child deadlines.

| Field | Default | Meaning and admitted range |
| --- | --- | --- |
| `max_recipes` | `3` | At most 1–100 configured alternatives |
| `concurrency` | `2` | 1–128 batch documents; does not parallelize each DAG node |
| `max_remediation_waves` | `1` | Zero or one targeted batch remediation wave |
| `deadline_seconds` | `900` | Positive wall-clock deadline in seconds |
| `max_provider_attempts` | `256` | Nonnegative count of actual invocations, including retries |
| `max_spend` | `None` | Positive monetary reservation ceiling in the host's consistent units |
| `batch_max_documents` | `1000` | Positive finite manifest document bound |
| `batch_max_bytes` | `268435456` | Positive input bytes bound, 256 MiB |

`ExecutionPolicy` defaults to revision `local-v1`, no remote consent, empty exact-match provider/model allowlists, no authorizer and no cost estimator. Its `attributes` are host metadata. An authorizer receives keyword arguments `action`, `target`, `tenant_id` and must return exactly `True`. An `attempt_authorizer(info)` may be synchronous or asynchronous and must also return exactly `True`.

For a spend ceiling, supply `cost_estimator(info)` returning a finite nonnegative conservative reservation per invocation. Reservations accumulate conservatively; do not interpret them as reconciled invoices. The report's `usage` aggregates exposed nonnegative normalized provider usage; `cost` may be `None`. The core never fabricates token counts or prices.

<a id="orchestration-api-lifecycle-and-return-values"></a>
#### Lifecycle and return values

| Method | Result and boundary |
| --- | --- |
| `plan(source, tenant_id='local', context=None)` | `ExecutionPlan` containing config/source hashes and plugin/policy pins; no provider calls |
| `start(source, run_id=None, tenant_id='local', context=None)` | Run ID after source/config capture and initial state acceptance |
| `advance(run_id, tenant_id='local')` / `aadvance` | One accepted phase; mapping with `run_id`, `done`, `next_resource` |
| `run(source, **kwargs)` / `arun` | Start and advance until a `RunReport` |
| `resume(run_id, tenant_id='local')` / `aresume` | Continue accepted state and preserve earlier accepted work |
| `cancel(run_id, tenant_id='local')` | Fence the run against further result acceptance |
| `get_report(run_id, tenant_id='local')` | `None` while active; otherwise current report with projected capture availability |
| `result_outputs(report_or_candidate, run_id=None, tenant_id='local')` | Selected output port mapping; a candidate requires its run ID |
| `next_resource(run_id, tenant_id='local')` | Scheduling class for the next core phase |

Sources are bytes, filesystem paths (`str`/`Path`), or readable binary streams. A string is a path, not document text. Seekable streams have their initial position restored. Reads are bounded by `capture.max_artifact_bytes`; text streams fail. The host owns supplied streams, clients, database engines, executors and stores. `Orchestrator` does not expose a resource-closing context manager; manage injected clients using their SDK lifecycle APIs.

Synchronous facades use an event-loop runner and reject calls from a running event loop; use `await arun`, `await aresume` and `await aadvance` there. A phase can accept a step, evaluation, decision, decision application or staging effect. An `advance` call does not imply the full workflow completed. Leases default to 60 seconds and the active executor renews them. Cancellation of async work propagates `CancelledError`; core cancellation prevents stale acceptance but cannot undo a provider request or stop arbitrary synchronous code already executing in a thread.

`RunReport` exposes independent execution, quality, capture and durability statuses, selected/candidate records, stopping reason, attempt counts, usage, receipts, provenance, captures and `uncertain_effects`. A prior eligible candidate survives a later recipe failure; the result can therefore be partial execution with usable outputs. Inspect all statuses instead of treating presence of `selected` as publication approval.

<a id="orchestration-api-protected-artifacts-and-lineage-api"></a>
#### Protected artifacts and lineage API

`CapturePolicy` defaults to `mode='full'`, empty `exclude`, `required` and `redact_fields`, no retention expiry, and `max_artifact_bytes=67108864` (64 MiB per artifact). Exclusion/required entries support capture-kind patterns. Metadata mode records observations and references without retaining bodies. Required captures block acceptance when excluded, absent or otherwise unavailable. Durable construction requires full mode, a durable artifact store and explicit positive `retention_seconds`.

`MemoryArtifactStore` and `FileArtifactStore(directory)` implement tenant-scoped `put`, `get` and `delete`. Artifact references include SHA-256, byte size, kind, media type, expiry and redaction facts. Load through `orchestrator.load_artifact(ref, tenant_id=...)` to apply host authorization. Retention expiry denies reads; hosts must initiate physical deletion and manage backups. File artifacts and PostgreSQL metadata do not share a distributed transaction.

`capture_manifest` reports current availability. `purge_captures(..., expired_only=True, kinds=None)` deletes eligible artifact objects and appends tombstones after acknowledgement. `lineage(run_id, target=None, tenant_id='local', direction='upstream', max_nodes=1000, max_depth=8)` exposes bounded traversal with explicit truncation. `export_run(..., include_payloads=False)` returns JSON-compatible metadata; payload exports require distinct authorization. References/hashes are not an authorization mechanism.

<a id="orchestration-api-extension-and-recovery-seams"></a>
#### Extension and recovery seams

`StepPlugin` declares `id`, required stable `revision`, `execute(inputs, context, config)`, input/output schemas, `resource='native'`, `captures=('step_input', 'step_output')`, `effect='read'`, optional `reconcile`, `configuration_digest=''` and `dependencies_complete=False`. Synchronous execution runs in a worker thread; async functions are awaited. Configuration, schema, provider identity or implementation changes require new pins. `effect='idempotent'` or `'external'` must describe the actual effect and recovery behavior; an unacknowledged external effect without safe reconciliation suspends for review.

`StepContext` supplies `run_id`, `tenant_id`, `step_id`, `recipe_id`, `attempt_id`, `idempotency_key`, SDK producer context, `remaining_seconds()`, protected `capture`, and provenance `record`/`edge`. Use the admission/capture hooks in `monitoring_audit.attempts` for a custom provider; bypassing them forfeits attempt/deadline/capture accounting. Capture declarations advertise capability and do not prove arbitrary trusted code actually used it.

The core evaluator callback receives `(outputs, context)` and returns `Evaluation`; the planner receives `(candidates, available_recipes, context)` and returns `Decision`; the selector receives `(eligible_candidates, product_spec)` and must return an existing eligible candidate. Evaluation/planner execution can be repeated after interruption before acceptance; accepted decisions and candidate allowance are committed together. Version callback behavior and make any external effects recoverable.

`iter_batch(sources=None, tenant_id='local', batch_id=None)` and `aiter_batch` execute finite manifests. Async yields completed document reports; the sync facade collects before yielding. Recover a sealed batch using `sources=None` and the existing batch ID. This does not admit a replacement generator under the same identity. A batch evaluator receives `(reports, batch_context)`, where the context mapping contains `batch_id`, `tenant_id` and `execution_context`. Return a diagnostic mapping with `document_ids` containing existing child run IDs and optional `diagnostics`. Each targeted child may try its next unused configured recipe, within the original budget, for at most one remediation wave. Unknown targets fail validation; no unused recipe means no additional work. See [batch recovery tests](packages/knowledge-orchestrator/tests/test_batch_recovery.py) for interruption and failure boundaries.

Source integration uses a `knowledge_sources.SyncClient`, `SyncContext`, and emitted source event: `plan_update(event, context=..., max_nodes=1000)` returns `UpdatePlan`; `execute_update(plan, context=...)` returns `UpdateReport`. Async execution/planning/resume APIs have an `a` prefix; reporting and cancellation remain synchronous. Plans pin source/configuration/dependency revisions and become stale after incompatible changes. `DependencyIndex.record_many(..., expected_revision=...)` atomically accepts immutable records; `impact` traverses at most 1–10000 nodes and marks incomplete dependencies. The update controller blocks incomplete impact instead of silently rebuilding a subset. External downstream records still require a host rebuilder; withdrawal needs an actual serving-denial receipt. See the [source SDK guide](#sources).

`PostgresRunStore(engine, table_name='ko_runs', schema=None).initialize()` explicitly creates schema state. Construction performs no DDL. `MemoryRunStore` is useful for local execution and is never restart durable. `GraphStagingSink` writes candidate namespaces and reconciles markers using an injected extraction client; durable graph storage alone does not retain its default process-local idempotency bindings and write plans.

`TemporalExecutor(client, orchestrator, task_queue='ko', resource_queues=None)` requires durable core stores. `submit` returns an async handle supporting `status()`, `result()` and `cancel()`. `build_workers(client, orchestrator_factory, authorize=None, shared=True, task_queue='ko', resource_queues=None, max_concurrent_activities=2)` returns unstarted workflow/resource workers. Hosts own client/worker startup and shutdown; workflow and resource queues must differ. Shared workers need explicit host authorization. Protected bodies stay outside workflow history. Temporal retries reuse the core acceptance state and cannot create exactly-once provider effects.

<a id="orchestration-api-verification-from-a-checkout"></a>
#### Verification from a checkout

Install the seven local SDKs or set `PYTHONPATH` to their `src` directories. From the repository root:

```sh
export PYTHONPATH="packages/document-parser/src:packages/chunk-embed/src:packages/entity-extract/src:packages/monitoring-audit/src:packages/knowledge-orchestrator/src:packages/knowledge-sources/src:packages/knowledge-eval/src"
python packages/knowledge-orchestrator/examples/offline.py
python -m pytest -c pyproject.toml packages/knowledge-orchestrator/tests
```

From the package directory, use `python -m pytest -c ../../pyproject.toml tests`. Optional integrations need explicitly configured disposable PostgreSQL/Temporal services. Check the skipped test reasons. For a resume mismatch, compare workflow, policy, callback and plugin pins before changing data. For missing outputs, inspect selection and capture availability. For provisional quality, supply relevant evaluation evidence rather than relabeling structural success. These checks validate implementation behavior; they do not establish representative semantic quality or production recovery capacity.

Process-local run metadata is normalized JSON. Memory store snapshots use JSON round-trip copies to preserve independent mutable state efficiently as capture/provenance graphs grow. Mutation callbacks still run under the store lock, preserve reserved fields and fencing, and roll back on callback or serialization failure. Provider bodies remain in the artifact/capture store.

<a id="orchestration-products"></a>
### Directory-to-product API and bundle contract

<a id="orchestration-products-creating-and-verifying-knowledge-products"></a>

The optional `knowledge_orchestrator.products` module composes all seven SDKs behind two operations: `create_product` and `verify_product`. Its output is a portable, source-grounded candidate knowledge bundle. Processing, source capture, extraction and evaluation still use the independent SDK clients; the product module supplies the filesystem host composition and export contract. Core `knowledge_orchestrator` imports do not import the optional product integration.

<a id="orchestration-products-installation-and-dependency-ownership"></a>
#### Installation and dependency ownership

Install `knowledge-orchestrator[product]` from your wheel directory or package index. The extra selects `knowledge-sources`, `knowledge-eval`, layout/PDF support, HTTP embedding/completion providers, and `python-dotenv`, in addition to the orchestrator's core processing dependencies. It adds no database, graph server, model framework, tokenizer, application server or eighth distribution.

For repository development run `uv sync --python 3.12 --group dev` at the repository root. The root has no `[project]` distribution: local package source mappings install the seven packages. `make build` creates independent wheels under each package's `dist/`.

<a id="orchestration-products-minimal-imported-journey"></a>
#### Minimal imported journey

```python
from knowledge_orchestrator.products import (
    KnowledgeProductConfig,
    create_product,
    verify_product,
)

config = KnowledgeProductConfig.from_env(".env")
manifest = create_product(
    "test data",
    ".products/research",
    config=config,
    allow_remote=True,
    product_id="research",
)
report = verify_product(".products/research", source_dir="test data")
print(report["status"], report["documents"])
```

`from_env` reads the selected file as dotenv data and never executes shell commands or changes the file. Existing process variables take precedence. It reads `OPENROUTER_MODEL`, `OPENROUTER_EMBEDDING_MODEL`, optional `OPENROUTER_EMBEDDING_DIMENSIONS`, and the credential variable `OPENROUTER_API_KEY`. Only that credential is installed into the process environment, when absent, for the existing HTTP providers. Credentials are absent from the returned configuration. Calling `from_env()` without a file uses process variables only.

The two model names must be explicit. The product profile recognizes the observed OpenRouter embedding response identity `text-embedding-3-small` for a request to `openai/text-embedding-3-small`; other aliases must be supplied explicitly in embedding configuration. Alias acceptance does not silently select another requested model.

`allow_remote=True` is required when the product factory constructs HTTP clients or injected providers declare remote execution. Consent and model admission are enforced again at SDK provider attempts. A successful configuration parse alone does not start a request, prove credentials work, or qualify a model's quality. Live requests can incur provider charges, including failed or repeated attempts.

<a id="orchestration-products-the-public-interface"></a>
#### The public interface

<a id="orchestration-products-knowledgeproductconfig"></a>
##### `KnowledgeProductConfig`

A Pydantic model with forbidden extra top-level fields:

| Field | Meaning |
| --- | --- |
| `completion` | `CompletionConfig`: provider, exact model, optional gateway base URL, credential environment variable name and maximum output tokens |
| `embedding` | Flat `EmbeddingConfig` field mapping; explicit `model` and `api_key_env` are required; literal `api_key` and nested embedding wrappers are rejected |
| `extraction` | Explicit `ExtractionConfig` overrides; provider/model identity still must match the injected completion provider |
| `quote_grounding` | Default `True`: use source-catalog grounding for HTTP product extraction |
| `max_provider_attempts` / `deadline_seconds` | Outer workflow bounds; defaults 256 attempts/1800 seconds, recommended profile 1024/2400. Extraction retains its own per-document bounds. |
| `semantic_reference` | Optional source-SHA256-keyed required structured references; every case must pass before acknowledgement. |
| `product_schema` | `ProductSchema` configuration for additive domain ontology/shapes and explicit bindings; the bundled base contract always applies. |
| `invalid_candidates` | Default `"omit"`: record unsupported model candidates in grounding capture diagnostics and export the strictly grounded subset; `"raise"` rejects the window instead |

`CompletionConfig` selects `openrouter` or `gateway`, requires `model`, defaults `api_key_env` to `OPENROUTER_API_KEY`, and defaults `max_output_tokens` to 12,000. Gateway endpoints are validated by the existing SDK. Credentials belong in environment variables, not URLs or JSON.

The `from_env` profile uses structured extraction with 6,000-character/24,000-byte windows, 180-second request timeouts, a 1,800-second extraction deadline, at most 768 calls, four concurrent windows, a 128,000-character/512,000-byte serialized request cap, two attempts, and at most two semantic repair rounds. It disables the legacy quote-grounding adapter and source-report review. Embeddings use two attempts and a 180-second deadline. These are per-operation bounds, not pricing estimates. See [structured extraction](#extraction-structured).

You may construct the model directly or validate a JSON mapping. Configuration is data: it never imports arbitrary plugins or chooses credentials from a serialized secret. To use a trusted OpenAI-compatible gateway, configure both providers explicitly and their matching credential-variable names. The factory uses direct embedding construction; it does not silently run model discovery.

<a id="orchestration-products-create_productsource_dir-output--"></a>
##### `create_product(source_dir, output, *, ...)`

| Keyword | Behavior |
| --- | --- |
| `config` | A `KnowledgeProductConfig` or matching mapping, required for factory-created live clients |
| `allow_remote=False` | Explicit remote-processing admission |
| `clients=None` | Optional `ProductClients` containing trusted parser, chunker, embedding and extraction clients |
| `product_id='knowledge-product'` | Product identity stored in the workflow configuration and manifest |
| `context=None` | Optional `knowledge_sources.SyncContext`; defaults to the example tenant/actor and `knowledge-product` corpus |
| `product_schema=None` | Optional `ProductSchema` or mapping; bundled base schemas always apply, and local domain schemas extend them |
| `on_event=None` | Optional metadata-only monitor event callback; never receives protected source bodies through monitoring |

The return value is the JSON-compatible mapping written to `manifest.json`. The source directory must exist. Output must be outside that directory and absent or empty. A sibling `.<output-name>.lock` file reserves the destination exclusively. Concurrent writers fail before exporting. Normal completion and exceptions release the reservation. After a forced process termination, verify no writer remains before removing a stale reservation file. No successful output is overwritten.

`ProductClients` is a frozen dataclass with `parser`, `chunking`, `embeddings`, and `extraction`. Injected clients and providers are trusted host code. Custom providers must declare truthful `capabilities`, particularly `model`, `provider` and `remote`; unknown remote capabilities are treated conservatively. The builder does not mutate the client's selected policies or take ownership of external database engines and services. The checked-in offline example shows explicit deterministic providers with `remote=False`.

The high-level function is synchronous. In an async application, either run this bounded host operation in an owned worker thread or compose `SyncClient.async_once`, `Orchestrator`'s async update operations, and `KnowledgeEvaluator.aevaluate` directly. Do not call sync SDK bridges inside an active event loop. The lower-level orchestrator exposes durable run stores, Temporal dispatch, cancellation and recovery that this filesystem convenience host does not automatically provision.

<a id="orchestration-products-processing-and-data-flow"></a>
#### Processing and data flow

1. `SyncClient` registers the resolved filesystem root, performs one bounded inventory and captures immutable bytes with source/version identities. A scan with a continuation, uncertain capture or failures is rejected. This convenience path admits at most 1,000 inventory entries; partition larger sources or implement bounded scan/outbox scheduling with the standalone source SDK.
2. `builtin_registry` adapts explicitly constructed `ParserClient`, `ChunkingClient`, `EmbeddingClient`, and `ExtractionClient`. The workflow includes parse, chunk, embed, extract and structural evaluation steps. One recipe and no remediation wave keep the journey explicit; the recommended profile gives the outer workflow 1,024 provider attempts and a 2,400-second deadline.
3. `plan_update` previews work without provider calls. `execute_update` processes each captured source through the fenced orchestration state machine. Preparation and extraction consume the captured source and source-preserving canonical document, rather than reopening the upstream file or reparsing after extraction.
4. The builder reads selected outputs with `result_outputs`. Incomplete processing, capture, extraction, empty entities or empty claims prevent a completed product. Selection means a candidate was retained, not that a claim was approved.
5. `entity_extract.knowledge_evaluation.from_extraction` adapts the actual selected result into `knowledge-eval`. Reference integrity, source-span fidelity and processing coverage must each be fully assessed and score 1.0. Evaluation has its own run identity parented to the extraction producer.
6. `ProjectionClient` exports GraphRAG tables and their lossless sidecar. Original sources, SDK outputs, source events, update receipts, full protected captures, lineage, observations and audit events are written as relative product artifacts.
7. The assembled effective knowledge graph retains qualified claims and exact evidence. Full SHACL Core validation through pySHACL must conform to the bundled base plus configured domain shapes; the `schema/` artifacts and `schema_validation` receipt record the inputs and outcome. Failed validation retains diagnostics without acknowledgements or a success manifest.
8. After all documents export successfully, the builder records actual source-event acknowledgement receipts and installs the final manifest as the last success marker. Failed processing is not acknowledged. A failed evaluation can leave its report; a failed workflow retains protected diagnostic captures under `failed-runs/`.

The example's source/outbox and run state are process-local. Exported files preserve observed results and histories but do not establish a durable orchestration recovery service. Use the packages' PostgreSQL state/checkpoint stores and a durable artifact store when recovery across processes is required. No relational fallback or database connection is implicit here.

<a id="orchestration-products-pdf-grounding-and-rejected-candidates"></a>
#### PDF grounding and rejected candidates

This section describes the optional legacy grounding wrapper, enabled when `KnowledgeProductConfig.quote_grounding=True`. The current `from_env` structured profile disables it and uses the structured strategy's own source catalogs and field assessment. LLMs often fail to count exact Unicode character offsets or copy PDF line wrapping, so the wrapper uses `QuoteGroundingProvider(..., quote_catalog=True)`. The adapter constructs deterministic, bounded source excerpts from the admitted window and supplies them as an evidence catalog. The wire evidence schema asks the model for catalog IDs; the SDK restores original block IDs, character offsets and exact source quotes. Original source bytes are never changed.

The standalone adapter's default mode instead accepts quoted strings and aligns unique source occurrences after per-character Unicode NFKC/whitespace normalization. It rejects absent or ambiguous support. Both modes end at the same strict `ExtractionClient` validation. Label surfaces, literal values and copied qualifiers must occur in the retained original evidence. Formatting alignment can restore an original surface; it cannot invent or paraphrase a source value.

The product default `invalid_candidates='omit'` explicitly filters ungrounded proposals and claims depending on their rejected entities. Counts and identifiers are recorded in protected `grounding.alignment` captures. Choose `"raise"` for all-or-nothing model candidates, or `quote_grounding=False` for the provider's original exact-offset protocol. The core extraction SDK's default strict behavior is unchanged. Filtering affects recall: a structurally complete product does not assert that every possible entity or claim was extracted.

Raw provider HTTP captures retain the actual model response. The normalized SDK response contains aligned, retained candidates. This distinction makes transformations reviewable. Adapter revisions/options participate in provider identity and orchestration configuration pins. The adapter hides no additional model call or retry. OpenRouter's known structured billing fields are retained in raw captures and excluded from numeric usage mappings; real numeric token/cost measurements remain available.

<a id="orchestration-products-bundle-format"></a>
#### Bundle format

| Path | Contents |
| --- | --- |
| `manifest.json` | Schema/product/mode/package identities, document and run identities, source receipts, evaluation status, relative artifact paths and SHA-256 checksums |
| `semantic-reference.json` | Optional frozen source-bound reference registry and explicit expected dispositions |
| `documents/<id>/semantic-validation.json` | Structured decisions, native cell accounting, rejected candidates and source issues |
| `validated-extraction.json` / `unresolved-extraction.json` | Supported effective view and unresolved structured candidates with field evidence |
| `validated-graphrag.json` / `validated-evaluation.json` | Effective projection and structural evaluation |
| `semantic-reference-results.json` / `semantic-reference-evaluation.json` | Optional required tuple/context/polarity/modality checks and knowledge-eval report |
| `documents/<id>/source.bin` | Exact captured input bytes |
| `source-event.json` | Immutable capture/version identity and original source key |
| `parsed.json` | Original parser result, canonical blocks, pages, sections and provenance |
| `chunks.json` | Source-rich chunking result with spans and resolved configuration |
| `embeddings.json` | Ordered vectors, item-to-chunk mappings, representation profile, model, usage and provenance |
| `extraction.json` | Selected entities, claims, mentions, exact evidence, coverage, metadata, configuration and producer history |
| `graphrag.json` | Portable structural tables and sidecar sufficient for an exact extraction round trip |
| `evaluation.json` | Detailed observations, aggregates, thresholds, scope and producer references |
| `update.json` | Staging state and update/run identities |
| `orchestration.json` | Full run report, provenance, capture records and captured payloads |
| `lineage.json` | Bounded lineage view in both directions; full workflow provenance also remains in the run export |
| `audit.json`, `observations.json` | Audit records and metadata-only monitoring events |

Document-relative filenames above live under their document directory. Captured IDs resolve through `orchestration.json`'s `payloads` mapping. Binary bodies use the SDK's `$bytes` base64 representation; raw HTTP can retain compressed response bytes. Source artifact identity resolves to `source.bin`. External locations recorded as provenance are not dependencies for reloading the exported source and outputs.

The final manifest is a completeness marker and checksum index, not a cryptographic signature or authorization grant. Captures contain document text and provider responses. Choose host-controlled output access and retention appropriate for that data. The product does not copy environment credentials into its configuration or HTTP body captures.

<a id="orchestration-products-independent-verification"></a>
#### Independent verification

`verify_product(bundle, source_dir=None)` performs no provider request. It reloads the final manifest, rejects escaping/symlink artifact paths and duplicates, checks the complete declared file inventory and hashes, and validates each document's SDK contracts. When a source directory is supplied it also requires every current original input key and byte hash to match the exported capture. A changed input therefore fails original-input comparison even if its historical exported source remains valid.

Verification checks source-event identities, parsed-to-chunk source consistency, SDK chunk conformance, vector cardinality/order/dimensions/finite numbers, strict entity/claim grounding, exact GraphRAG round trips, evaluation snapshot and producer identity, and a newly recomputed structural evaluation. It also verifies captured payload hashes and sizes, selected-output correspondence, staging/acknowledgement identities, and the presence of audit/monitoring evidence.

The return mapping includes document/artifact counts and per-document pages, chunks, vectors, dimensions, entities, claims, windows, requested models, provider attempts, reported usage and source hashes. A bounded lineage view can be truncated; its status is explicit. These checks establish correspondence and reproducible structural metrics. They do not prove factual truth, exhaustive extraction, scientific correctness, model neutrality, useful semantic retrieval, approval, or publication. Evaluate those separately using representative reviewed datasets and host policy.

Store verification reports outside the immutable product directory so they do not become undeclared extra files.

<a id="orchestration-products-failures-and-operating-guidance"></a>
#### Failures and operating guidance

- Missing configuration, model identities, credentials, or remote consent must be resolved before live processing. The input `.env` is not edited.
- Output reservations and nonempty destinations are explicit failures. Use a fresh directory for a new run; this convenience function is not an in-place resume API.
- Inspect failed workflow captures and evaluation reports through authorized local access. Console output intentionally avoids raw provider bodies and arbitrary exception messages.
- Partial extraction never masquerades as complete. Grounding omissions are proposal filtering, recorded separately from execution/window coverage.
- Native parser format support and installed extras determine accepted files. Governed subprocess bridges currently require a qualified capture protocol; the product uses native routes.
- Embedding dimensions/model identity must match downstream representation requirements. The bundle exports vectors but does not create a search index or serving service.
- PostgreSQL, graph writes, authorization, release publication, background scheduling and ongoing source withdrawal handling are explicit lower-level host integrations.

Run product acceptance tests with `python -m pytest -c pyproject.toml packages/knowledge-orchestrator/tests/test_products.py packages/knowledge-orchestrator/tests/test_product_example.py`. They cover offline/no-network execution, real HTTP provider wiring with mocked transports, configuration gates, failed processing without acknowledgements, corrupt and escaping artifacts, original-input completeness and concurrent output writers. The separate [live verification record](#historical-verification) records real runs against the supplied PDFs without committing credentials or product payloads.

<a id="orchestration-products-semantic-review-and-corrections"></a>
#### Semantic review and corrections

Use `ProductReview`, `apply_product_review` and `load_product_extractions` from
`knowledge_orchestrator.products` to export explicit source-bound corrections in a
new bundle while retaining immutable processing outputs. The [semantic review
guide](semantic-review.md) covers the decision schema, provenance, effective-view
loading, source contradictions, verification and qualification limits.

<a id="orchestration-products-recommended-structured-profile"></a>
#### Recommended structured profile

`KnowledgeProductConfig.from_env` enables layout parsing, geometric math scripts,
local image OCR and structured extraction. Install local Tesseract traineddata for
image OCR. Manually constructed configs retain compatibility defaults. See the
[structured guide](#extraction-structured) for field evidence,
bounded repairs, required reference gates and supported/unresolved views.

Set `semantic_reference` to a source-SHA256-keyed reference registry to require
annotated tuple/context recall before acknowledgement. A missing required fact
prevents the final manifest. The bundle records `passed_for_required_reference_scope`
when these checks pass; without a registry it records `model_assessed`. Neither
status is human or publication approval. Use `view="candidates"` or
`view="needs_review"` with `load_product_extractions` to inspect diagnostics.

The [automatic source-review guide](#automatic-source-review) documents the retained
historical `source_reports` profile. Its attributed paragraphs are distinct from
the recommended structured relations and are never relabeled during replay.

A failed required semantic reference retains diagnostic exports for every successfully processed document, then fails the product before any source acknowledgement or manifest. Provider and processing failures still stop immediately. This makes omissions visible across the complete input set.

The recommended completion output ceiling is 8,192 tokens; this is a bound, not a
billing estimate or a requested response length. Model identities remain explicit.
The structured profile uses native section assumptions and source-focused coverage,
with the same captured execution/repair budget. A completed structural run can still
fail required semantic references; in that case diagnostic artifacts are retained
and source events remain unacknowledged. Never infer a product success from the
presence of an individual document export without its final success manifest.


The supported view follows a conservative formal-content policy: uniquely selected
native conditional conclusions retain their complete local and section premises;
model-interpreted symbolic definitions, maps and categorical relations remain
unresolved for domain review. See [admission and evidence](#extraction-structured).
This improves precision by reducing automatic recall. A successful required-reference
gate covers only its declared cases; inspect unresolved candidates and perform an
independent source audit for broader completeness.

<a id="orchestration-products-ontology-and-full-core-schema-validation"></a>
#### Ontology and full Core schema validation

New local and live products enable this gate by default. Pass `product_schema=ProductSchema(...)` to `create_product`, or set `KnowledgeProductConfig.product_schema`. Explicit arguments take precedence over config. Domain terms require declared class/property bindings; schema resources are local and immutable. The [ontology/SHACL guide](#extraction-ontology) documents the complete API, qualified RDF representation, additive rules and report format. `verify_product` returns a `shacl` result: new products rerun the pinned engine against reconstructed bundled inputs; historical bundles report `not_performed`.

<a id="orchestration-semantic-review"></a>
### Source-bound review and amendments

<a id="orchestration-semantic-review-reviewing-and-correcting-a-knowledge-product"></a>

An exact quotation proves that some text was copied. It does not prove that the
entity boundary, subject, relation, polarity, theorem scope, or reported quantity
is correct. `verify_product` checks source fidelity and reproducible mechanics;
semantic review adds explicit source-bound decisions and a separate candidate
knowledge view. Install `knowledge-orchestrator[product]` for these interfaces.

<a id="orchestration-semantic-review-review-workflow"></a>
#### Review workflow

1. Verify the original product against its original source directory.
2. Read the original PDFs, including table headers, surrounding paragraphs,
   theorem hypotheses, figures, appendices and limitations. Inspect a rendered
   page when text extraction loses layout or mathematical notation.
3. Decide **every original entity and assertion**. Retain well-supported local
   mentions and statements. Exclude malformed surfaces, wrong types, reversed
   relations, unsupported comparisons and statements that lose essential scope.
   Exclude dependent claims when an endpoint is excluded.
4. Check each page for missing important facts. Add complete source statements
   with exact spans and reasons. Preserve reported attribution and conditions;
   do not invent a corrected value when two parts of the source disagree.
5. Export amendments to a new destination, verify them, and consume the effective
   knowledge view. Keep the original capture and source-processing receipts.

`apply_product_review` applies **host-supplied decisions**. It makes no
model requests, reads no `.env`, and does not automatically adjudicate semantics.
An automated reviewer can suggest decisions, but a same-model support verdict
alone is a poor safeguard against the extraction model's errors.

```python
import json
from pathlib import Path

from knowledge_orchestrator.products import (
    ProductReview,
    apply_product_review,
    load_product_extractions,
    verify_product,
)

review = ProductReview.model_validate_json(Path("review.json").read_text())
manifest = apply_product_review(
    ".products/original",
    ".products/reviewed",
    review=review,
)
report = verify_product(".products/reviewed", source_dir="documents")
for extraction in load_product_extractions(".products/reviewed"):
    print(extraction.document.document_id, len(extraction.assertions))
print(json.dumps(report["review"], indent=2))
```

`load_product_extractions` verifies the bundle before loading it. On a reviewed
bundle it returns `knowledge_view.extraction`; on an ordinary bundle it returns
the original extraction. This avoids accidentally consuming the uncorrected
execution result after amendments have been applied.

<a id="orchestration-semantic-review-review-document"></a>
#### Review document

`ProductReview` is a Pydantic model. Use `ProductReview.model_json_schema()` to
obtain its complete wire schema. Unknown fields are rejected.

| Field | Contract |
| --- | --- |
| `id`, `reviewer` | Explicit review execution and actor identities. The reviewer must satisfy the audit SDK's opaque actor identifier contract. |
| `reviewed_at` | Timestamp with an explicit timezone. |
| `method` | `model_assisted_source_review`; this is not a human-verification or publication-approval assertion. |
| `model` | Identity of the model used to assist the review. The amendment producer itself is `host/source-review`. |
| `limitations` | Nonempty list stating reviewed scope and remaining uncertainty. |
| `documents` | Exactly one review per original document; duplicates, omissions and extras fail. |

Each document binds `document_id`, `original_result_id`, and `original_sha256`
(the hash of the original `extraction.json` bytes). This prevents stale decisions
from being applied to another extraction. `reviewed_pages` must list every
page represented by the original source blocks once. Unpaginated text documents
use an empty page list, with complete entity/assertion decisions still required.

`entities` and `claims` each contain one `{id, action, reason}` decision per
original item. `action` is `retain` or `exclude`. A reason is mandatory. Entity
exclusion does not silently remove claims: the host must exclude dependent
claims explicitly so the review records that decision.

`entity_additions` add or replace entity records using `label`, `kind`, exact
`evidence` spans and `reason`. Labels must appear verbatim in their evidence.
Retagging produces new content-bound identities; original identities are never
rewritten. Repeated labels in distinct mathematical scopes are not automatically
merged. Existing SDK identity semantics remain mention-based.

`additions` contain `subject`, optional `subject_kind` (default `source-topic`),
`predicate`, `literal`, optional `attribution`, exact `evidence`, and `reason`.
Predicates use `urn:knowledge-docs:open:property:<slug>`. Each evidence span has
`block_id`, `start`, `end`, `quote`, and the original block's `evidence_refs`.

Subject surfaces, literals and attribution must occur in the supplied original
spans. Include a separate title or author span when a statement on another page
needs that subject. Prefer a complete theorem or a table with its headers over
an isolated conclusion or number. Source-reported claims can use an explicit
source title as attribution and a `reports-*` predicate. They remain candidate
assertions and do not independently establish the source's scientific truth.

`source_issues` contain `{page, description}` observations. Use these for source
contradictions, missing aggregation details, text/visual differences, and image
content the parser cannot represent. They document uncertainty rather than
silently correcting the author's source or asserting an unsupported graph fact.

<a id="orchestration-semantic-review-export-and-provenance"></a>
#### Export and provenance

The exporter copies the verified original bundle and preserves the original
`extraction.json`, `graphrag.json`, evaluation, orchestration captures, lineage,
source bytes and acknowledgement receipts. It adds:

- `semantic-review.json`: the complete review, decisions, reasons and additions.
- `review-audit.json`: evaluation audit records for amended results.
- Per-document `reviewed-extraction.json`, `reviewed-graphrag.json`, and
  `reviewed-evaluation.json`.
- Per-document manifest `knowledge_view` paths and a root `semantic_review` path.

Amended result identities bind the original result, full review and new content.
Their provenance identifies the review run and points to the original run and
provenance manifest. New `KGRun` metadata names the original extraction as input
and the reviewed extraction as output. Original graph-node/edge metadata stays
in the original result. The review does not fabricate another remote extraction
or a new source acknowledgement.

`verify_product` reconstructs each amended result from the original and review,
checks exact source spans, GraphRAG round trips, evaluation snapshots, evaluation
scores and review lineage. Rehashing a substituted amended result or score is
insufficient to pass. Its original `documents` counts still describe the recorded
processing run; `review.documents` reports effective counts and amendment totals.

A reviewed bundle returns `semantic_quality='model_assisted_review_with_known_limits'`,
`recall='not_exhaustive'`, and `publication_approval='unassessed'`. These labels
record review work without inventing a gold-dataset precision/recall score.
Window processing coverage remains a processing metric, not semantic completeness.

<a id="orchestration-semantic-review-failures-and-limits"></a>
#### Failures and limits

Nonempty destinations, overlapping source/output trees, previously reviewed input
bundles, stale source bindings, incomplete decisions, missing pages, dangling
endpoints and ungrounded additions fail. Validation runs before copying the
product where possible. A failed export has no success manifest; preserve or
remove that partial destination before retrying. The source bundle is untouched.
Apply a revised review to the original bundle in another destination rather than
stacking amendments whose original semantics are unclear.

This filesystem helper inherits the product export's process-local and local-file
trust boundaries. It does not supply durable review queues, publication,
canonical entity resolution, a human annotation service, or formal verification
of mathematical proofs. Use representative expert-reviewed reference datasets
with `knowledge-eval` when precision/recall estimates are required.

<a id="orchestration-semantic-review-automatic-generation-of-reviews"></a>
#### Automatic generation of reviews

The [automatic quality profile](#automatic-source-review) generates source-bound
decisions and coverage additions inside `create_product`. It performs provider
calls with explicit consent, records their responses, and applies the same
amendment contracts before acknowledgement. The explicit amendment API above
remains available for separately supplied reviews.

<a id="monitoring"></a>
## 27. Monitoring, audit and telemetry operations


<a id="monitoring-guide"></a>
### Instrumentation, ownership and durable audit

<a id="monitoring-guide-monitoring-audit"></a>

An independent Python 3.11+ SDK for metadata-only monitoring and transactional audit.
Core installation requires only Pydantic. OpenTelemetry, exporters, SQLAlchemy and
YAML are optional. Imports and ordinary construction start no network connections,
HTTP listeners, exporter workers or schema migrations.

```sh
python -m pip install monitoring-audit
# Select only the adapters you use:
python -m pip install 'monitoring-audit[otlp-http,prometheus,postgres,yaml]'
```

The [API and measurement reference](#monitoring-api) lists defaults, exported metrics, event fields and extension hooks. [Collector deployment assets](#monitoring-deployment) belong to this SDK. For a composed knowledge product, see the orchestrator's [product guide](#orchestration-products).

<a id="monitoring-guide-native-instrumentation"></a>
#### Native instrumentation

```python
from chunk_embed import ChunkingClient
from monitoring_audit import Monitor, MonitoringAuditConfig, RuleConfig

monitor = Monitor(
    MonitoringAuditConfig(
        page_span_limit=1000,
        chunk_span_limit=1000,
        rules=(RuleConfig(name="slow-stage", measurement="duration_seconds", threshold=2),),
    )
)
result = ChunkingClient(monitor=monitor).chunk("Public synthetic example.")
```

`ParserClient`, `EmbeddingClient`, `ChunkEmbeddingPipeline`, `DocumentPipeline`,
and the extraction, orchestration, source, and evaluation clients accept `monitor=`. Nested stages
inherit the active monitor without mutating injected clients. Monitoring settings
never enter content fingerprints, embedding representations or cache identities.

Use `with monitor.operation('custom.stage', component='runtime', context=...)` or
`async with ...` for custom work. Call `operation.record(count=..., size_bytes=...)`
for measured numeric facts. Use `monitor.item('page', item_id=..., ordinal=...)` for
item observations. Page/chunk detail is on by default and capped per logical root,
including retries and concurrent fan-out. The root completion records observed,
emitted and suppressed counts. Item spans named `.observe` measure observation,
not hidden parser execution. An opaque parser's missing page timing stays unknown.

<a id="monitoring-guide-opentelemetry-ownership-and-export"></a>
#### OpenTelemetry ownership and export

```python
from monitoring_audit import MonitoringAuditConfig
from monitoring_audit.telemetry import bootstrap

config = MonitoringAuditConfig.from_file("monitoring.json")
with bootstrap(config) as telemetry:
    with telemetry.monitor.operation("custom.stage", component="runtime"):
        pass
    telemetry.flush(timeout_seconds=2)
```

Example `monitoring.json`:

```json
{
  "service_name": "document-worker",
  "tracing": true,
  "metrics": true,
  "logs": true,
  "otlp": {
    "protocol": "http/protobuf",
    "endpoint": "http://localhost:4318",
    "headers_env": "OTEL_AUTH_HEADERS"
  },
  "page_span_limit": 1000,
  "chunk_span_limit": 1000
}
```

Explicit bootstrap starts standard SDK batch processors and metric readers. It
owns the providers it creates and never replaces process-global providers. Direct
`Monitor(tracer_provider=..., meter_provider=..., logger_provider=...)` uses host
providers; its flush/shutdown do not manage those resources. Without injections,
the optional adapter uses existing global providers, which default to no-op.

Configuration resolution is explicit overrides > JSON/TOML/YAML file > `MA_*`
environment > defaults. `MA_TRACING=false`, `MA_PAGE_SPAN_LIMIT=100` and JSON-valued
`MA_RULES` are examples. Ordinary `MonitoringAuditConfig()` and `Monitor()` construction uses explicit values and defaults; it does not implicitly load a configuration file or environment settings. Call `from_env` or `from_file` deliberately.

Official exporters handle applicable `OTEL_*` TLS, authentication, endpoint,
compression and timeout settings. Per-signal endpoint/protocol settings take
precedence over common settings. Explicit bootstrap settings override defaults;
`otlp.traces_endpoint`, `metrics_endpoint` and `logs_endpoint` are complete URLs,
whereas the common HTTP endpoint receives `/v1/traces`, `/v1/metrics` or `/v1/logs`.
Credentials belong in environment/secret management, not config files. The default
owned trace sampler follows standard `OTEL_TRACES_SAMPLER` configuration.

For Prometheus, set `metrics_transport='prometheus'` or pass `prometheus=True` to
bootstrap and supply a `prometheus_client.CollectorRegistry`. The host registers
that registry on its HTTP endpoint; the SDK never starts a listener. Prometheus
scrape export has the upstream Python exporter's process-model limitations; use
a Collector or per-worker endpoints instead of sharing an in-process registry
across independent worker processes.

See [deployment](#monitoring-deployment) for Collector configurations covering
Prometheus, Grafana Loki/Tempo and Elastic OTLP ingestion. `JSONEventWriter(stream,
ecs=True)` produces JSON lines for host-managed Logstash shippers. OTLP protobuf
must not be sent to a Logstash JSON input. Backend routing is deployment config.

<a id="monitoring-guide-durable-audit"></a>
#### Durable audit

```python
from monitoring_audit import AuditClient, AuditContext, AuditRecord, PostgresAuditSink

# db_engine and authorize are trusted application-owned dependencies.
sink = PostgresAuditSink(db_engine, tenant_id="tenant-a", authorize=authorize)
sink.initialize()  # Explicit deployment migration; never done by construction.
context = AuditContext(tenant_id="tenant-a", actor_id="service-a")
client = AuditClient(sink, context=context, required=True)
record = AuditRecord(
    event_name="release.accepted",
    action="accept",
    outcome="success",
    context=context,
    target_ref="release-1",
)
client.append(record)  # Returns only after the standalone transaction commits.

with db_engine.begin() as connection:
    # Write application state through this same connection.
    client.append_in_transaction(connection, [record])
    # Only the host's successful transaction exit establishes commitment.
```

Identical stable event IDs are retry-safe; changed payloads under the same ID fail
atomically. Preserve the record (including timestamps) when retrying. Corrections
are new records. Required audit rejects missing/non-durable sinks and never falls
back to sampled telemetry. `MemoryAuditSink` is for local inspection only. Relational audit persistence
requires PostgreSQL, including all persistence tests; no embedded database fallback
is supported. Tests use isolated schemas in an explicitly configured disposable database.

`aappend` bounds the caller's wait; timeout explicitly leaves persistence outcome
unknown because an in-flight driver/thread may still complete. PostgreSQL uses
transaction-local statement/lock timeouts and preserves stricter host settings.
Hosts must also bound pool acquisition, connection and commit behavior. A timeout
following external disclosure does not prove that the provider stopped processing.

History requires a trusted `(tenant_id, 'audit.history', actor_id) -> bool`
authorizer. It is tenant-bound, filtered and keyset-paginated; cursor scope binds
tenant/filters. Successful and denied reads are themselves audited. Ordinary pages
are not a frozen export snapshot. Keep retention, backup, legal holds and writer/
reader/retention-administrator privileges in deployment policy.

The chunk SDK's PostgreSQL provenance sink projects newly observed producer events to `ma_audit_events` in the same transaction as its existing provenance/state. Replayed checkpoints preserve original attribution;
imported historical events remain references. Wider legacy IDs become deterministic
opaque references in the neutral projection. Authorization for a provenance adapter's history API is defined by that owning SDK; the neutral sink's `history` contract is described below.

<a id="monitoring-guide-privacy-context-and-delivery-limits"></a>
#### Privacy, context and delivery limits

Events contain opaque references, counts, decisions, safe codes and measured usage.
Source text, prompts, vectors, raw request/response bodies, credentials and arbitrary
exception messages are excluded. Metadata defaults: 32 fields, depth 4, 128 sequence
entries, 1024-character strings and 8 KiB extension payloads. Built-in events use
versioned allowlists; host extensions require `metadata_allowlist`. Security filters
cannot be disabled by an allowlist. These guards are not a general PII classifier;
hosts must supply approved metadata, not source excerpts under innocent labels.

Metric dimensions are independently allowlisted and bounded. IDs stay in authorized
traces/audit, not metric labels. Token usage is provider-reported or unknown; no
local tokenizer runs. The experimental GenAI profile pins revision
`0f338529c852470121fff0b100c8bac0845a79f0`; its conventions remain Development.

`inject_carrier`, `extracted_carrier` and `context_callable` preserve correlation
across queues, processes and custom executors. Only W3C traceparent/tracestate are
propagated. Baggage/request labels never establish tenant/actor authority. Existing
parser subprocess and Temporal activity paths carry trace context without adding
telemetry I/O to deterministic workflows or weakening parser network isolation.

Monitoring export is best effort. Standard bounded SDK/Collector queues may drop
telemetry under pressure; flush does not certify backend persistence. Inspect
`monitor.health()` for source emission failures and Collector self-metrics for
queue/send losses. Required audit is a separate transactional path.

<a id="monitoring-guide-postgresql-checkpoint-scaling"></a>
#### PostgreSQL checkpoint scaling

Immutable records are checked and inserted in bounded, consistently ordered PostgreSQL batches. Identical retries do not rewrite existing rows. Batches preserve all-or-nothing conflict rejection inside the caller's transaction; a rolled-back checkpoint is never established as committed by a process-local cursor. The shared immutable acceptance seam is also available to the chunk SDK's provenance adapter.

From the repository root, run `python -m pytest -c pyproject.toml packages/monitoring-audit/tests`. From this package directory, use `python -m pytest -c ../../pyproject.toml tests`. PostgreSQL tests require `KDOCS_TEST_POSTGRES_URL` pointing to a disposable PostgreSQL database whose test role can create schemas. Tests create and clean isolated schemas; absent explicit service configuration they skip. The environment variable retains its existing SDK test-harness name. Inspect skips before claiming database coverage.

<a id="monitoring-api"></a>
### Configuration, measurement and extension reference

<a id="monitoring-api-monitoring-audit-and-extension-reference"></a>

The [SDK guide](#monitoring-guide) explains installation and ownership. All examples here use SDK imports. Monitoring is best effort, metadata-only observation. Audit is immutable checkpoint evidence with explicit persistence failures. Neither path replaces the orchestrator's protected artifact capture; [knowledge products](#orchestration-products) expose the composed workflow separately.

<a id="monitoring-api-local-monitoring-and-audit"></a>
#### Local monitoring and audit

This complete example starts no exporter and needs only the core package. Event delivery is synchronous to a local callback; bodies never enter the event:

```python
from monitoring_audit import (
    AuditClient,
    AuditContext,
    AuditRecord,
    MemoryAuditSink,
    Monitor,
    MonitoringAuditConfig,
    RuleConfig,
)

context = AuditContext(tenant_id="tenant-a", actor_id="operator", run_id="run-1")
events = []
monitor = Monitor(
    MonitoringAuditConfig(
        rules=(RuleConfig(name="large-input", measurement="size_bytes", threshold=8),),
    ),
    event_handler=events.append,
)
with monitor.operation("parse.execute", component="parser", context=context) as operation:
    operation.record(count=1, size_bytes=24)
    with monitor.item("page", item_id="page-1", ordinal=0):
        pass
assert any(event["event_name"] == "diagnostic.finding" for event in events)
assert events[-1]["attributes"]["page_observed"] == 1

sink = MemoryAuditSink()
audit = AuditClient(sink, context=context)
record = AuditRecord(
    event_name="document.accepted",
    action="accept",
    target_ref="document-1",
    outcome="success",
    context=context,
)
audit.append(record)
audit.append(record)  # identical stable record is an idempotent retry
assert len(sink.records) == 1
assert monitor.health() == {"emission_failures": 0}
```

`MemoryAuditSink` is diagnostic storage with `durable=False`. `AuditClient(required=True)` rejects it on append; local inspection never satisfies required durable audit. Setting `required=False` does not make sink failures disappear: audit append still reports persistence failure. `Monitor.emit` and exporter failures, by contrast, are fail-open and increment monitoring health counters.

<a id="monitoring-api-configuration-and-resolution"></a>
#### Configuration and resolution

`MonitoringAuditConfig` is frozen, rejects unknown fields and is safe to construct without starting work. `from_env(**overrides)` reads `MA_<FIELD>` values as JSON when possible. `from_file(path, **overrides)` supports JSON, TOML and optional YAML, limits files to 1 MiB, and resolves explicit overrides over file over environment over defaults. Merging is at the top-level field, not a recursive patch of nested OTLP settings. No `.env` loader is implied.

| Field | Default | Meaning |
| --- | --- | --- |
| `tracing`, `metrics`, `logs` | All `True` | Enabled signals; still require providers/exporters for remote export |
| `components` | `()` | Empty means all components; otherwise operation components are filtered |
| `page_spans`, `chunk_spans` | Both `True` | Enable item detail |
| `page_span_limit`, `chunk_span_limit` | Both `1000` | Per logical root detail limit, each 0–1000000 |
| `metadata_allowlist` | `()` | Additional approved top-level event attributes; security filters still apply |
| `rules` | `()` | Local threshold diagnostics |
| `experimental_genai` | `False` | Enable pinned experimental embedding conventions |
| `service_name` | `uslayer` | OTel resource service identity |
| `service_version` | `0.1.0` | Resource version |
| `environment` | `development` | Resource deployment environment |
| `metrics_transport` | `otlp` | `otlp` or `prometheus` |
| `export_timeout_seconds` | `5.0` | Owned exporter/flush wait, positive and at most 300 seconds |
| `audit_timeout_seconds` | `5.0` | Available host configuration value; pass explicitly to the audit client/sink |
| `otlp` | Empty `OTLPConfig` | Transport settings below |

`OTLPConfig` is imported from `monitoring_audit.config`. Its fields default to `None`: `protocol`, common `endpoint`, `traces_endpoint`, `metrics_endpoint`, `logs_endpoint`, `headers_env`, `certificate_file`, `client_key_file`, `client_certificate_file`, and `compression`. Protocols are `http/protobuf` and `grpc`; compression is `gzip` or `none`. Endpoints must be HTTP(S) URLs without user credentials, query or fragment. Certificate paths are protected host settings, not telemetry. `headers_env` names an environment variable containing credentials rather than embedding credentials in files.

`RuleConfig(name, measurement, threshold, severity='warning')` uses bounded identifier names, a finite nonnegative threshold and `warning` or `error`. Rules fire only for measured finite numeric values strictly greater than the threshold. They emit `diagnostic.finding` and increment the findings metric; they do not reject work or establish semantic quality. Unknown measurements and absent values do not trigger a finding.

<a id="monitoring-api-operations-items-and-correlation"></a>
#### Operations, items and correlation

`Monitor(config=None, tracer_provider=None, meter_provider=None, logger_provider=None, event_handler=None)` accepts explicit providers. Without injection its optional OTel adapter uses existing global providers; SDK defaults are no-op. It never replaces global providers. `operation(name, component='runtime', context=None, attributes=None)` returns a synchronous/asynchronous context manager. Names/components must match bounded identifier syntax. Nested operations inherit active context; fresh operation IDs are generated when context is omitted. Context variables isolate concurrent tasks. An explicit child context may intentionally override opaque correlation fields.

`operation.record(**measurements)` retains finite numeric fields in the operation catalog. Completion records elapsed seconds, outcome and root item counts. An exception is rethrown unchanged after recording only a safe code; text, arguments, stack traces and exception attributes are not exported. Async cancellation records `cancelled` and propagates cancellation. Use `context_callable(fn, *args, **kwargs)` when scheduling work in a custom thread executor to copy the scheduling context. `asyncio.to_thread` already copies Python context.

`monitor.item(kind, item_id=None, ordinal=None, attributes=None)` creates an observation scope. Page/chunk caps are shared by the logical root across nested work, concurrent fan-out and retries. Observed, emitted and suppressed counts appear on root completion. Suppressed detail does not stop work. A `page.observe` or `chunk.observe` duration measures the observation scope; do not present it as a parser's internal page time. Other item kinds do not use the page/chunk detail budget.

`AuditContext` has optional `tenant_id`, `actor_id`, `ingestion_id`, `run_id`, `operation_id`, `attempt_id`, `batch_id`, `item_id`, `trace_id`, `span_id`, `policy_revision`, `config_revision`, and `emitter='monitoring-audit'`. IDs must be opaque and at most 256 characters using the admitted identifier alphabet. They are correlation, not authentication. Audit validation is strict; best-effort monitoring drops legacy invalid identity fields rather than rejecting document work.

`inject_carrier(carrier=None)` injects W3C trace correlation. `with extracted_carrier(carrier):` (also async) restores it around worker execution. Only bounded `traceparent`/`tracestate` strings are accepted; no baggage or supplied request identity becomes tenant authority. Propagate correlation separately from a host-authenticated `AuditContext`.

<a id="monitoring-api-actual-metric-catalog"></a>
#### Actual metric catalog

`Monitor.measure(name, value, attributes=None)` accepts finite numbers. The OTel adapter emits only the following known names and rejects negative values. Unknown measurements can still appear as approved operation/event fields but create no metric instrument.

| Measurement key | OTel instrument | Kind | Unit |
| --- | --- | --- | --- |
| `operations` | `uslayer.operations` | Counter | `1` |
| `duration` | `uslayer.operation.duration` | Histogram | `s` |
| `findings` | `uslayer.diagnostic.findings` | Counter | `1` |
| `retry_count` | `uslayer.retries` | Counter | `1` |
| `count` | `uslayer.items` | Counter | `1` |
| `size_bytes` | `uslayer.input.size` | Histogram | `By` |
| `size_chars` | `uslayer.input.characters` | Histogram | `1` |
| `input_tokens` | `uslayer.provider.input_tokens` | Histogram | `{token}` |
| `quality_score` | `uslayer.quality.score` | Histogram | `1` |
| `cache_hit` | `uslayer.cache.hits` | Counter | `1` |
| `cache_miss` | `uslayer.cache.misses` | Counter | `1` |

Metric label keys are separately bounded: `operation`, `component`, `outcome`, `item_kind`, `purpose`, `provider`, and `cache_hit`. Their admitted values come from the implementation's catalog; arbitrary custom operation/component names may appear in logs/traces while their metric dimensions are omitted. Provider labels currently admit `openrouter` and `gateway`; purpose admits query/document/discovery. Tenant, actor, source, model and run IDs do not become ordinary metric labels. Instrument count is not a billing ledger.

Experimental GenAI output adds `gen_ai.client.embeddings.duration` (seconds) and `gen_ai.client.embeddings.operation.input_tokens` (tokens), with operation/provider/model attributes. It applies only to `embedding.execute`, labels its span `embeddings <model>`, and pins convention revision `0f338529c852470121fff0b100c8bac0845a79f0`. Missing input token metadata is recorded as zero by this experimental adapter; use `usage_known` to distinguish unknown usage rather than treating zero as a measured billable total.

<a id="monitoring-api-event-catalog-and-sanitization"></a>
#### Event catalog and sanitization

Built-in event names are `operation.started`, `operation.completed`, `operation.failed`, and `diagnostic.finding`, catalog version `1.0`. Their common projection includes component, operation, outcome, safe error/reason codes, event/trace/span references, policy/config revisions and redaction count. Operation events additionally admit item identity/ordinal, counts, input sizes, retry/attempt/batch facts, provider/model/dimensions/purpose, reported usage/cost facts, quality/completeness/durability and page/chunk observation summaries. Finding events add rule name/version, measurement, observed value, threshold and severity. Other valid event names use a narrower provenance projection of bounded stage facts. Import `CATALOG_VERSION`, `EVENT_FIELDS`, and `fields_for_event` from `monitoring_audit.catalog` to inspect actual sets.

Every destination sanitizes metadata: defaults are 32 fields per mapping, depth 4, 128 sequence values, 1024-character strings and 8192 serialized bytes. It drops cyclic/unsupported objects, nonfinite numbers, oversized integers and sensitive keys, including text/content/prompt/completion/vector/body/password/credentials/path/filename/exception/message/URL/source. Unsafe value patterns such as URLs, paths and credential forms are dropped too. Approved nonnegative integer token measurements and constrained model identifiers receive explicit handling. `redacted_fields` reports drops; it is not an exhaustive security audit. An allowlist cannot turn off these filters. Innocently named source excerpts are still forbidden: the sanitizer is not a general PII classifier.

`JSONEventWriter(stream, ecs=False)` from `monitoring_audit.logging` is a thread-safe callable producing bounded JSON lines. `ecs=True` wraps events using ECS 8.11.0 fields for host shippers. It reapplies the built-in field catalog, so custom monitor allowlist extensions do not automatically survive that writer. The host owns stream flushing and closing. OTLP protobuf requires an OTLP input; it cannot be routed to a Logstash JSON input.

<a id="monitoring-api-durable-immutable-audit"></a>
#### Durable immutable audit

`AuditRecord` fields are schema version `1.0`, UUID `event_id`, event/action identifiers, optional `target_ref`/`target_type`, outcome, optional reason code, `AuditContext`, aware UTC `occurred_at`/`observed_at`, and sanitized deeply immutable attributes. Outcomes are success/failure/denied/cancelled/unknown. Preserve the original record, including both timestamps, on retry. Reusing an ID with changed content raises `AuditPersistenceError`; a correction is a new record.

`AuditClient(sink=None, context=None, required=False, timeout_seconds=5.0)` validates at the destination boundary, even for models created through unchecked Pydantic helpers. Trusted context constrains tenant, actor and policy revision when present. `append(record)` performs a synchronous checkpoint; no sink returns the validated record when optional. `await aappend(record)` runs append in a thread with a bounded wait. A timeout raises an error with unknown persistence outcome because the driver may still finish. Sync append does not impose that asynchronous caller wait.

`PostgresAuditSink(engine=None, db_url=None, tenant_id=..., authorize=None, timeout_seconds=5.0)` requires exactly one engine or URL and PostgreSQL. No embedded database substitutes. `initialize()` or `initialize_in_transaction(connection)` explicitly installs schema version 1; ordinary construction performs no DDL. Host engines/connections are never disposed by the sink. Schema, privileges, retention and backups belong to the host.

To make a business state transition and audit checkpoint atomic, stage both through the same connection:

```python
from monitoring_audit import AuditClient, AuditContext, AuditRecord, PostgresAuditSink


# The host supplies an existing PostgreSQL engine and authorization callback.
def accept_with_audit(engine, authorize, write_business_state):
    context = AuditContext(tenant_id="tenant-a", actor_id="service-a")
    sink = PostgresAuditSink(engine, tenant_id="tenant-a", authorize=authorize)
    client = AuditClient(sink, context=context, required=True)
    record = AuditRecord(
        event_name="candidate.accepted",
        action="accept",
        target_ref="candidate-1",
        outcome="success",
        context=context,
    )
    with engine.begin() as connection:
        write_business_state(connection)
        client.append_in_transaction(connection, [record])
    return record  # host transaction has now committed
```

Initialize the schema separately during deployment before calling this function. Transaction append requires an active transaction bound to exactly the sink's engine. It stages a whole immutable batch inside a savepoint, never commits, closes or retries the host transaction. A failed checkpoint must propagate out of the host transaction if business acceptance requires audit. Catching it and committing business state would be the host's decision to abandon that atomic acceptance rule. PostgreSQL statement/lock timeouts are transaction-local, respect stricter host values, and are restored after successful staging. Pool acquisition, network connect and commit waits still need host limits.

`history(context=..., limit=100, cursor=None, event_name=None, run_id=None, target_ref=None, outcome=None, after=None, before=None)` returns `{'records': [...], 'cursor': ...}`. Limits are 1–1000; timestamps must be aware, `after` is inclusive and `before` exclusive. The required authorizer receives `(tenant_id, 'audit.history', actor_id)` and must return exactly `True`. Cursors bind tenant and all filters; preserve them across pages. Successful reads atomically record an access checkpoint before returning; denied reads are audited too. Keyset pages are ordered by occurrence time/event UUID, not a frozen export snapshot.

<a id="monitoring-api-exporter-startup-and-ownership"></a>
#### Exporter startup and ownership

Install `otel` for injected/local OTel providers, `otlp-http` or `otlp-grpc` for the selected transport, `prometheus` for scrape export, `postgres` for audit, and `yaml` for configuration files. `from monitoring_audit.telemetry import bootstrap` explicitly starts owned standard providers, batch processors and metric readers. It returns `TelemetryRuntime` with `.monitor`, `.flush(timeout_seconds=None)`, `.shutdown(timeout_seconds=None)` and a context manager. `Monitor.flush`/`shutdown` are no-ops for host-owned providers; flush the owner instead.

For a local exporter smoke check without a Collector or network traffic, install the `otel` extra and use an explicit console exporter. The stream below contains span metadata only:

```python
from io import StringIO
from opentelemetry.sdk.trace.export import ConsoleSpanExporter
from monitoring_audit import MonitoringAuditConfig
from monitoring_audit.telemetry import bootstrap

stream = StringIO()
config = MonitoringAuditConfig(metrics=False, logs=False)
with bootstrap(config, traces_exporter=ConsoleSpanExporter(out=stream)) as telemetry:
    with telemetry.monitor.operation("parse.execute", component="parser"):
        pass
    assert telemetry.flush(timeout_seconds=2)
assert "parse.execute" in stream.getvalue()
```

`bootstrap` accepts config and overrides for protocol, common endpoint, headers, TLS files, compression, sampler, Prometheus mode/registry and injected per-signal exporters. Common HTTP endpoints receive `/v1/<signal>`; signal endpoints are complete. Signal endpoint config/environment takes precedence over the common base. Explicit protocol wins over signal/common environment protocols; exporters process remaining standard `OTEL_*` options. `OTEL_SDK_DISABLED=true` disables all three signals. Bootstrap configuration errors propagate; runtime emission failures remain fail-open. No automatic HTTP listener starts. For Prometheus the host must serve the supplied registry and choose a suitable process model.

Owned runtime flush/shutdown bound the caller wait and return a Boolean. They do not certify remote backend persistence. Repeated shutdown observes the same shutdown attempt; a blocked underlying exporter may outlive the bounded wait. Directly injected providers, streams, database engines and network listeners remain host-owned. Collector examples and backend routing live in [deployment](#monitoring-deployment).

<a id="monitoring-api-provider-governance-extensions-and-troubleshooting"></a>
#### Provider governance extensions and troubleshooting

`monitoring_audit.attempts` provides `AttemptObserver`, `attempt_scope`, `provider_attempt`, `capture_payload`, `capture_observation`, `bound_timeout`, and `AttemptHookError`. A custom observer implements async `before_attempt(info) -> nonempty str`, `after_attempt(attempt_id, response=None, error=None)`, and `capture(attempt_id, kind, payload)`; optional `remaining_seconds()` bounds provider waits. Put metadata only in `info`. Protected request/response/tool bodies go only to the supplied capture observer, never monitoring events. Scope each actual retry separately. Hook failures propagate as nonretryable admission/capture failures rather than becoming provider retry errors. Timeout/cancellation summaries explicitly leave remote outcome unknown. The observer is context-local, not process-global.

`integration.provenance_records` projects newly observed producer events into stable audit records without rewriting legacy evidence; `observe_items` records observation scopes, not hidden processing time. Custom audit sinks implement `durable`, `append(records)`, and `append_in_transaction(connection, records)` and must preserve immutable identity and atomicity themselves.

For absent telemetry, inspect enabled signals, explicit bootstrap, installed transport extras, provider ownership and collector routing. For missing fields, compare catalog/allowlist and sanitization rules. For missing custom metric labels, inspect the bounded value catalog. For missing page detail, check root suppression counts. `monitor.health()` reports source emission failures, not Collector queue drops or backend persistence; inspect deployment self-metrics separately. Required audit failures need checkpoint recovery and stable record retry, never fallback to a log event. Verification commands and PostgreSQL service requirements are in the [SDK guide](#monitoring-guide-postgresql-checkpoint-scaling).

<a id="monitoring-deployment"></a>
### Collector interoperability and delivery

<a id="monitoring-deployment-monitoring-interoperability-examples"></a>

These are reference pipelines, not a deployment of the full monitoring stack.
Validated with official Collector contrib **0.137.0**, pinned image:

`otel/opentelemetry-collector-contrib@sha256:886722fe0f37af9d1fe24d29529253ec59fbf263b3b1df4facaf221373e19d23`

- `collector-grafana.yaml`: OTLP in; Prometheus scrape endpoint; Tempo traces; Loki OTLP logs.
- `prometheus.yaml`: scrape the Collector metrics endpoint. Grafana connects to the metrics/log/trace backends.
- `collector-elastic.yaml`: route three signals to a deployment-owned Elastic OTLP endpoint using environment credentials.
- `logstash.conf`: host-managed JSON ingestion for SDK JSON/ECS output. Configure a shipper and your authenticated Elasticsearch output separately.
- `collector-test.yaml`: synthetic-data-only debug exporter for local transport verification.

Validate with `docker run --rm -v "$PWD/packages/monitoring-audit/deployment:/config:ro" IMAGE validate --config=/config/collector-grafana.yaml`.
Elastic validation also needs `ELASTIC_OTLP_ENDPOINT` and `ELASTIC_OTLP_AUTHORIZATION`.

Example local backends use insecure transport to simplify local wiring. Production
must configure receiver/exporter TLS, authenticated access, network restrictions
and destination authorization. Restrict published host ports to loopback for local
checks. No source content should enter these pipelines.

Queues/retries are bounded. For Collector restart resilience, configure the
`file_storage` extension and `sending_queue.storage` on a persistent volume,
with disk capacity monitoring. Monitor `otelcol_exporter_queue_size`,
`otelcol_exporter_queue_capacity`, failed sends, refused data and process health.
Neither queues nor WAL establish exactly-once end-to-end audit delivery.

Suggested backend alerts (set workload-specific thresholds): sustained operation
failure ratio, stage p95 duration, retries per accepted operation, missing provider
usage, partial provenance, SDK emission failures and Collector queue utilization.
Use the Collector's configured Prometheus name translation when writing queries;
never add per-document/chunk/actor IDs as Prometheus labels.

## Part III — Cross-package integration reference

<a id="automatic-source-review"></a>
## 28. Optional automatic source review

The current `from_env` profile uses structured extraction and disables this separate source-report review. Structured supported/unresolved views, field assessments and recorded repairs are described in the structured extraction chapter. Do not combine legacy product amendments with a structured bundle policy: verification rejects that mixed policy.

For a deliberately configured non-structured product, `automatic_review={}` enables the default `entity_extract.source_review.ReviewConfig`; `None` disables it. This optional path constructs `SourceReviewClient` with the explicit completion provider, reviews the saved original extraction, records provider exchanges in `automatic-review.json`, prepares a complete source-bound `ProductReview`, and writes amended views before final source acknowledgment and manifest installation. The original extraction and processing evidence remain retained. A failed review preserves available diagnostic calls without a success manifest.

`SourceReviewClient(provider=..., config=None, allow_remote=False, on_event=None)` also operates independently through `review(result)` or `await areview(result)`. It assesses entity kinds and exact claim tuples, checks page-level omissions and source consistency, and selects original source units for additions. The returned decisions are proposals. Remote review requires explicit consent and adds provider requests with its own per-document budget.

| `ReviewConfig` field | Default | Meaning |
| --- | --- | --- |
| `claim_policy` | `source_reports` | Preserve complete attributed source statements; `reviewed_relations` is an explicit alternative with model-review limits |
| `concurrency` | 3 | Concurrent review work, range 1–8 |
| `batch_size` | 8 | Review item batches, range 1–16 |
| `max_calls` | 512 | Positive provider-attempt limit |
| `deadline_seconds` | 2400 | Positive per-document deadline |
| `timeout_seconds` | 180 | Positive per-attempt timeout |
| `max_request_chars` | 600000 | Framed request bound, at least 1000 characters |
| `max_attempts` | 2 | Transport attempts, range 1–3 |

The default `source_reports` policy retains original normalized relations as candidates while exporting complete original support passages with attribution. A model's retain/exclude verdict does not replace independent expert review. The same-model generation/review path can share mistakes; numeric disagreements, OCR limitations and source uncertainties remain explicit. Use reviewed references for precision/recall and a separate host workflow for approval/publication.

Implementations: [source review](packages/entity-extract/src/entity_extract/source_review.py), [automatic product composition](packages/knowledge-orchestrator/src/knowledge_orchestrator/products/automatic_review.py), [current product profile](packages/knowledge-orchestrator/src/knowledge_orchestrator/products/config.py). The package's older `automatic-quality.md` describes a prior recommended profile; this chapter uses the current code for defaults.

<a id="public-import-index"></a>
## 29. Public import index

The lists below are the declared `__all__` exports from the current source initializers. Optional names can load adapters lazily and still require their matching extras. More specialized contracts live in owning submodules as described in the package chapters. Identically named classes from different packages, especially artifact stores and execution/evaluation contexts, have different contracts and should be imported explicitly.


### `knowledge_sources`

`FileArtifactStore`, `MemoryArtifactStore`, `MemorySyncStore`, `ListingPage`, `SourceArtifact`, `SourceChangeEvent`, `SourceEntry`, `SourceRegistration`, `SyncContext`, `SyncCheckpoint`, `PostgresSyncStore`, `LedgerSyncStore`, `SyncLimits`, `SyncReport`, `SyncClient`, `FilesystemConnector`, `S3Connector`.


### `document_parser`

`ParserClient`, `ParserConfig`, `ParserRegistry`, `ParseResult`, `ExecutionContext`, `ProvenanceBundle`, `DocumentPipeline`, `LineageReference`, `UserFeedback`, `Interaction`, `RunIssue`, `StoreKeyMap`, `DocumentSection`, `attach_metadata`.


### `chunk_embed`

`ChunkingClient`, `ChunkConfig`, `ChunkDocument`, `ChunkingResult`, `Chunk`, `ChunkOptions`, `ChunkSet`, `ContentBlock`, `SourceSpan`, `TableArtifact`, `TableCell`, `ExecutionContext`, `ProvenanceBundle`, `LineageReference`, `UserFeedback`, `Interaction`, `RunIssue`, `StoreKeyMap`, `DocumentSection`, `BatchResult`, `EmbeddingClient`, `EmbeddingConfig`, `EmbeddingInput`, `EmbeddingResult`, `EmbeddingProfile`, `EmbeddingOperation`, `GovernancePolicy`, `PostgresProvenanceSink`, `ChunkEmbeddingPipeline`, `attach_metadata`.


### `entity_extract`

`ExtractionClient`, `ExtractionPolicy`, `ExtractionConfig`, `QuoteGroundingProvider`, `ExtractionResult`, `IncrementalPlan`, `IncrementalResult`, `MetadataBundle`, `HTTPCompletionProvider`, `ExtractionPipeline`.


### `knowledge_eval`

`Claim`, `Entity`, `EvaluationCase`, `EvidenceSpan`, `KnowledgeSnapshot`, `MetricDefinition`, `MetricObservation`, `OntologyConstraints`, `ProcessingCoverage`, `ReferenceKnowledge`, `SourceBlock`, `Threshold`, `EvaluationCancelled`, `EvaluationDenied`, `KnowledgeEvaluator`, `EvaluationSuite`, `FunctionMetric`, `Metric`, `EvaluationContext`, `EvaluationProvenance`, `EvaluationReport`, `ComparisonResult`, `compare`, `export_report`, `load_report`.


### `knowledge_orchestrator`

`ArtifactRef`, `Candidate`, `CapturePolicy`, `Condition`, `Decision`, `Evaluation`, `ExecutionPlan`, `GateResult`, `OrchestratorConfig`, `ProductSpec`, `Recipe`, `RunBudget`, `RunReport`, `StepSpec`, `WorkflowDefinition`, `RunContext`, `PluginRegistry`, `StepPlugin`, `BudgetExhausted`, `ExecutionPolicy`, `StepContext`, `Orchestrator`, `FileArtifactStore`, `MemoryArtifactStore`, `MemoryRunStore`, `PostgresRunStore`, `builtin_registry`, `default_workflow`, `MemoryStagingSink`, `GraphStagingSink`, `UpdateAction`, `UpdatePlan`, `UpdateReport`, `DependencyIndex`, `DependencyRecord`.


### `monitoring_audit`

`AuditClient`, `AuditContext`, `AuditRecord`, `MemoryAuditSink`, `Monitor`, `MonitoringAuditConfig`, `PostgresAuditSink`, `RuleConfig`, `context_callable`, `extracted_carrier`, `inject_carrier`.


### `knowledge_orchestrator.products`

Requires the `product` integration. `CompletionConfig`, `KnowledgeProductConfig`, `ProductClients`, `ProductReview`, `apply_product_review`, `load_product_extractions`, `create_product`, `verify_product`, `replay_product_review`.


<a id="installation-extras-index"></a>
## 30. Installation and extras index

For this source workspace, `uv sync --python 3.12 --group dev` selects local package mappings and installs the development group. A virtual environment containing previously built wheels can otherwise import those older copies. To inspect which code a check uses, examine a module's `__file__`; run package tests with `-c pyproject.toml` from the root so the configured source paths apply.

To run a source example explicitly without relying on editable installation:

```sh
export PYTHONPATH="packages/document-parser/src:packages/chunk-embed/src:packages/entity-extract/src:packages/monitoring-audit/src:packages/knowledge-orchestrator/src:packages/knowledge-sources/src:packages/knowledge-eval/src"
.venv/bin/python packages/knowledge-orchestrator/examples/create_knowledge_product.py \
  --output .products/unified-guide-example
```

The output must be absent or empty. For distribution, `make build` creates seven independent wheels/source archives. Install the packages and extras you use from those built wheels or an available package index. The root itself has no distribution.

The following extras and dependency requirements are copied from the current package declarations. They describe this checkout, not a claim about the latest upstream releases. Installing them does not register every plugin, start services, create schemas, supply credentials or install all external OCR assets.


### `knowledge-sources` 0.1.0

Core requirements: `pydantic>=2.10,<3`, `monitoring-audit>=0.1.0,<0.2`, `chunk-embed>=0.1.0,<0.2`.

| Extra | Declared dependencies |
| --- | --- |
| `s3` | `boto3>=1.35,<2` |
| `postgres` | `SQLAlchemy>=2.0,<3`, `psycopg[binary]>=3.2,<4` |
| `dev` | `pytest>=8,<10`, `ruff>=0.11`, `mypy>=1.15`, `build>=1,<2` |


### `document-parser` 0.1.0

Core requirements: `chunk-embed>=0.1.0,<0.2`, `pydantic>=2.10,<3`.

| Extra | Declared dependencies |
| --- | --- |
| `pdf` | `pypdf==7.1.1` |
| `layout` | `pymupdf>=1.26,<2`, `pypdf==7.1.1` |
| `office` | `python-docx>=1.2,<2`, `python-pptx>=1,<2`, `openpyxl>=3.1,<4` |
| `anydoc` | `firecrawl-anydoc==0.2.5` |
| `liteparse` | `liteparse==2.19.0`, `Pillow>=11,<14`, `pypdf==7.1.1` |
| `images` | `Pillow>=11,<14` |
| `http` | `httpx>=0.28,<1` |
| `yaml` | `PyYAML>=6,<7` |
| `postgres` | `chunk-embed[postgres]>=0.1.0,<0.2` |
| `dev` | `pytest>=8,<10`, `pytest-asyncio>=0.25,<2`, `reportlab>=4,<5`, `build>=1,<2` |


### `chunk-embed` 0.1.0

Core requirements: `monitoring-audit>=0.1.0,<0.2`, `pydantic>=2.10,<3`.

| Extra | Declared dependencies |
| --- | --- |
| `http` | `httpx>=0.28,<1` |
| `yaml` | `PyYAML>=6,<7` |
| `postgres` | `SQLAlchemy>=2.0,<3`, `psycopg[binary]>=3.2,<4` |
| `langchain` | `langchain-text-splitters==1.1.3`, `langchain-core==1.8.4` |
| `chonkie` | `chonkie==1.7.0`, `chonkie-core==0.10.2` |
| `dev` | `pytest>=8,<10`, `pytest-asyncio>=0.25,<2`, `hypothesis>=6,<7`, `ruff>=0.11`, `mypy>=1.15` |


### `entity-extract` 0.1.0

Core requirements: `chunk-embed>=0.1.0,<0.2`, `document-parser>=0.1.0,<0.2`, `monitoring-audit>=0.1.0,<0.2`, `pydantic>=2.10,<3`.

| Extra | Declared dependencies |
| --- | --- |
| `eval` | `knowledge-eval>=0.1.0,<0.2` |
| `http` | `httpx>=0.28,<1` |
| `shacl` | `pyshacl>=0.40.2,<0.41` |
| `ontology` | `maplib==0.23.1`, `pyoxigraph>=0.5,<0.6`, `entity-extract[shacl]` |
| `falkordb` | `falkordb>=1.8,<2` |
| `neo4j` | `neo4j>=5.28,<7` |
| `postgres` | `SQLAlchemy>=2.0,<3`, `psycopg[binary]>=3.2,<4` |
| `yaml` | `PyYAML>=6,<7` |
| `dev` | `pytest>=8,<10`, `pytest-asyncio>=0.25,<2`, `build>=1,<2` |


### `knowledge-eval` 0.1.0

Core requirements: `pydantic>=2.10,<3`, `monitoring-audit>=0.1.0,<0.2`.

| Extra | Declared dependencies |
| --- | --- |
| `http` | `httpx>=0.28,<1` |
| `dev` | `pytest>=8,<10`, `pytest-asyncio>=0.25,<2`, `build>=1,<2`, `httpx>=0.28,<1` |


### `knowledge-orchestrator` 0.1.0

Core requirements: `pydantic>=2.10,<3`, `document-parser>=0.1.0,<0.2`, `chunk-embed>=0.1.0,<0.2`, `entity-extract>=0.1.0,<0.2`, `monitoring-audit>=0.1.0,<0.2`.

| Extra | Declared dependencies |
| --- | --- |
| `product` | `knowledge-sources>=0.1.0,<0.2`, `knowledge-eval>=0.1.0,<0.2`, `document-parser[layout]>=0.1.0,<0.2`, `chunk-embed[http]>=0.1.0,<0.2`, `entity-extract[http,ontology]>=0.1.0,<0.2`, `python-dotenv>=1.1,<2` |
| `sources` | `knowledge-sources>=0.1.0,<0.2` |
| `yaml` | `PyYAML>=6,<7` |
| `postgres` | `SQLAlchemy>=2.0,<3`, `psycopg[binary]>=3.2,<4` |
| `temporal` | `temporalio>=1.9,<2` |
| `dev` | `pytest>=8,<10`, `pytest-asyncio>=0.25,<2`, `ruff>=0.11`, `mypy>=1.15`, `build>=1,<2` |


### `monitoring-audit` 0.1.0

Core requirements: `pydantic>=2.10,<3`.

| Extra | Declared dependencies |
| --- | --- |
| `otel` | `opentelemetry-api>=1.39,<2`, `opentelemetry-sdk>=1.39,<2` |
| `otlp-http` | `monitoring-audit[otel]`, `opentelemetry-exporter-otlp-proto-http>=1.39,<2` |
| `otlp-grpc` | `monitoring-audit[otel]`, `opentelemetry-exporter-otlp-proto-grpc>=1.39,<2` |
| `prometheus` | `monitoring-audit[otel]`, `opentelemetry-exporter-prometheus>=0.60b0,<1` |
| `postgres` | `SQLAlchemy>=2.0,<3`, `psycopg[binary]>=3.2,<4` |
| `yaml` | `PyYAML>=6,<7` |
| `dev` | `pytest>=8,<10`, `pytest-asyncio>=0.25,<2`, `build>=1,<2` |


<a id="historical-verification"></a>
## 31. Historical verification record

The following is a previously recorded live verification, preserved as historical evidence from the package documentation. This handbook assembly did not rerun its models, inspect private credentials, remeasure elapsed time or certify that its local product files still exist. The recorded source-catalog/source-review profile differs from the current structured profile; its counts and quality limits apply to that run only.


### Live SDK verification — 22 November 2026


This is an executed verification record, not a fixture result. The imported

`knowledge_orchestrator.products.create_product` API processed both original PDFs

in the checkout's `test data` directory using the existing private `.env`.

Credentials and input bytes were hash-checked before and after and were unchanged.

No database or application server was required for this product export.


#### Real run


- Product identity: `test-data-research`; mode: `live`.

- Completion model: `openai/gpt-4.1-mini`.

- Embedding model: `openai/text-embedding-3-small`; 1,536 dimensions.

- Full successful run elapsed: 330.83 seconds.

- 2 documents; 24 declared artifacts; approximately 68 MiB on disk.

- 28 accepted extraction windows and 42 observed provider attempts in the successful run.

- Both orchestration execution and capture reports were complete. Neither saved lineage view was truncated.


| Original PDF | Pages | Chunks | Vectors | Entities | Claims | Windows |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `2611.26535v1.pdf` | 43 | 76 | 76 | 390 | 145 | 20 |
| `2506.18027v3.pdf` | 14 | 27 | 27 | 120 | 28 | 8 |
| **Total** | **57** | **103** | **103** | **510** | **173** | **28** |


The local output is `.products/live-test-data/manifest.json`. The independent

machine-readable verification report is `.products/live-test-data.verification.json`,

outside the immutable product directory. These payloads are local data and are

not committed into the SDK distributions.


#### What was verified


`verify_product(bundle, source_dir='test data')` independently reloaded the export

and returned `status='verified'`. It checked the full file inventory and hashes;

matched both original PDF byte hashes and every source key; validated parser,

chunking, extraction and evaluation contracts; checked all 103 vector mappings,

1,536-dimensional finite values and source spans; round-tripped GraphRAG exports;

recomputed reference integrity, source-span fidelity and processing coverage;

verified every captured payload hash and selected output; and checked product,

run, staging, scope and acknowledgement identities. All three structural metrics

were fully assessed and passed their 1.0 thresholds.


The verifier also rejects stripped capture inventories, forged receipts and product

identities, external manifests, symlink artifacts, missing originals, corrupt

payloads and concurrent destination writers. It makes no model requests.


#### Model proposal filtering and limits


The explicitly configured product profile used source-catalog grounding and

`invalid_candidates='omit'`. 113 entity proposals and

311 claim proposals were rejected across captured

provider responses because their surfaces, copied values, vocabulary or dependencies

could not pass the selected grounding contract. Protected `grounding.alignment`

records retain the rejection identifiers and counts. The retained 510

entities and 173 claims passed the strict source checks.


This is complete window processing and a verified retained candidate product,

not exhaustive extraction recall or a scientific/factual correctness assessment.

Semantic quality remains `unassessed`; publication approval and serving are not

part of this SDK export. Native PDF text extraction was used, not a visual

layout/OCR quality qualification of these papers.


Early diagnostic attempts exposed OpenRouter structured billing metadata,

unreliable model-supplied PDF offsets, invalid candidate surfaces/literals,

vocabulary-kind mistakes and unsupported source times. They were not presented

as successful products. Fixes were reproduced with offline regression tests;

strict core extraction behavior remains unchanged. The optional adapter restores

exact original source spans and never silently accepts unsupported proposals.

Earlier diagnostic requests may also be chargeable; successful-run usage is not

a complete account billing statement.


#### SDK delivery checks


- Full package suite with isolated PostgreSQL schemas: **748 passed, 9 optional

  checks skipped**.

- Ruff lint/format and Mypy: passed; 146 SDK source files type-checked.

- Seven independent wheels/source distributions built. A fresh wheel-only

  consumer created an offline product and independently verified the real live

  product from another working directory with network access blocked and no SDK

  source directories on `PYTHONPATH`.

- Product and grounding regression cases include offline/no-network operation,

  real provider wiring with mocked HTTP, corruption, complete-original coverage,

  Unicode expansion boundaries, staged entity references, symlink/receipt/capture

  tampering and explicit unsupported-candidate filtering.

- Detailed package-owned README/API/operating guides and import-based examples

  replace the historical application documentation.


Use the [product guide](#orchestration-products) for installation, imported creation and

verification, configuration, evidence filtering, artifact formats and recovery limits.


#### Subsequent semantic review


A subsequent model-assisted source review screened every original entity and claim

and all 57 pages. It found entity fragments and mistyping, incorrect relations,

lost scope, missing results and limitations, and contradictions within the PDFs.

The original bundle remains unchanged. A new local bundle at

`.products/live-test-data-reviewed` contains explicit decisions, amended views,

source issues, rendered evidence, and `SEMANTIC_REVIEW.md`. Consume its manifest

`knowledge_view` paths or use `load_product_extractions`, rather than reading the

original execution extraction as if it included those amendments. The reviewed

bundle still makes no exhaustive semantic recall or publication-approval claim.

See [semantic review](#orchestration-semantic-review) for the reproducible SDK workflow.


<a id="source-manifest"></a>
## 32. Source and maintenance notes

This unified handbook was assembled from the following repository-owned guides and references, with relative links rebased to the repository root and included-document references converted to local section anchors. The optional automatic-review chapter was written against the current implementation to avoid propagating the older profile defaults. Public export lists and extras were extracted from source declarations without importing providers or contacting services.

| Material | Repository source |
| --- | --- |
| End-to-end narrative | [packages/knowledge-orchestrator/docs/end-to-end.md](packages/knowledge-orchestrator/docs/end-to-end.md) |
| 21. Source capture and synchronization / Guide and contracts | [packages/knowledge-sources/docs/guide.md](packages/knowledge-sources/docs/guide.md) |
| 22. Document parsing / Inputs, engines, evidence and configuration | [packages/document-parser/docs/guide.md](packages/document-parser/docs/guide.md) |
| 23. Chunking and embeddings / Strategies, vectors, governance and provenance | [packages/chunk-embed/docs/guide.md](packages/chunk-embed/docs/guide.md) |
| 24. Entity and assertion extraction / Execution and evidence | [packages/entity-extract/docs/guide.md](packages/entity-extract/docs/guide.md) |
| 24. Entity and assertion extraction / API, configuration and providers | [packages/entity-extract/docs/api.md](packages/entity-extract/docs/api.md) |
| 24. Entity and assertion extraction / Structured extraction and source semantics | [packages/entity-extract/docs/structured.md](packages/entity-extract/docs/structured.md) |
| 24. Entity and assertion extraction / Ontology and local RDF | [packages/entity-extract/docs/ontology.md](packages/entity-extract/docs/ontology.md) |
| 24. Entity and assertion extraction / Storage and checkpoint setup | [packages/entity-extract/docs/storage.md](packages/entity-extract/docs/storage.md) |
| 24. Entity and assertion extraction / Incremental reuse and change proposals | [packages/entity-extract/docs/incremental.md](packages/entity-extract/docs/incremental.md) |
| 24. Entity and assertion extraction / Graph write plans and recovery | [packages/entity-extract/docs/materialization.md](packages/entity-extract/docs/materialization.md) |
| 24. Entity and assertion extraction / Portable projections and evidence neighborhoods | [packages/entity-extract/docs/projections.md](packages/entity-extract/docs/projections.md) |
| 25. Independent knowledge evaluation / Metrics, judges, provenance and comparison | [packages/knowledge-eval/docs/guide.md](packages/knowledge-eval/docs/guide.md) |
| 25. Independent knowledge evaluation / Input contracts, references and operations | [packages/knowledge-eval/docs/api.md](packages/knowledge-eval/docs/api.md) |
| 26. Workflows and knowledge products / Core API, configuration and recovery | [packages/knowledge-orchestrator/docs/api.md](packages/knowledge-orchestrator/docs/api.md) |
| 26. Workflows and knowledge products / Directory-to-product API and bundle contract | [packages/knowledge-orchestrator/docs/products.md](packages/knowledge-orchestrator/docs/products.md) |
| 26. Workflows and knowledge products / Source-bound review and amendments | [packages/knowledge-orchestrator/docs/semantic-review.md](packages/knowledge-orchestrator/docs/semantic-review.md) |
| 27. Monitoring, audit and telemetry operations / Instrumentation, ownership and durable audit | [packages/monitoring-audit/README.md](packages/monitoring-audit/README.md) |
| 27. Monitoring, audit and telemetry operations / Configuration, measurement and extension reference | [packages/monitoring-audit/docs/api.md](packages/monitoring-audit/docs/api.md) |
| 27. Monitoring, audit and telemetry operations / Collector interoperability and delivery | [packages/monitoring-audit/deployment/README.md](packages/monitoring-audit/deployment/README.md) |
| Historical run record | [packages/knowledge-orchestrator/docs/live-verification.md](packages/knowledge-orchestrator/docs/live-verification.md) |
| Developer operations and source map | [packages/knowledge-orchestrator/docs/operations.md](packages/knowledge-orchestrator/docs/operations.md) |


When changing an SDK contract, update its package-owned source documentation and the matching chapter here together. Keep historical observations labeled with their original scope. Check internal anchors, source links, example syntax, defaults, model identities and installed-source resolution after updates. Do not infer model quality, durable recovery or approval from the presence of a successful fixture report.

For follow-up teaching, ask the agent to trace a concrete source event, selected output, evidence span or failure through the chapters above. The complete SDK documentation and developer runbook are contained in this file.


<a id="developer-operations"></a>
## 33. Developer operations, testing and source map

<a id="developer-operations-developer-operations-testing-and-source-map"></a>

This is the cross-package runbook for the seven Knowledge SDKs. Read the [end-to-end guide](#system) for the runtime journey and the [unified handbook](SDK-GUIDE.md) for all package contracts in one document. The [product glossary](GLOSSARY.md) defines supported claims, product ontology, product shapes and shape conformance.

<a id="developer-operations-development-and-package-boundaries"></a>
### Development and package boundaries

Run repository commands from the checkout root:

```sh
uv sync --python 3.12 --group dev
make lint typecheck test-unit
make build
```

`uv sync` installs the seven local projects using the editable source mappings in the root `pyproject.toml`. The root is tooling rather than an eighth Python distribution. Examples assume that installation; an old wheel in another environment can otherwise mask current source changes. Inspect an imported module's `__file__` when results disagree with the checkout.

The dependency graph below shows Python package requirements, rather than runtime data flow. Arrows mean "depends on". All packages also depend on Pydantic.

```mermaid
flowchart TD
    CE[chunk-embed] --> MA[monitoring-audit]
    DP[document-parser] --> CE
    EE[entity-extract] --> DP
    EE --> CE
    EE --> MA
    KE[knowledge-eval] --> MA
    KS[knowledge-sources] --> CE
    KS --> MA
    KO[knowledge-orchestrator] --> DP
    KO --> CE
    KO --> EE
    KO --> MA
    KO -. product or sources extra .-> KS
    KO -. product extra .-> KE
    EE -. eval extra .-> KE
```

Core evaluation does not depend on extraction. The extraction-owned `knowledge_evaluation.from_extraction` adapter supplies that integration. The product extra additionally installs layout parsing, HTTP providers, ontology/SHACL dependencies and dotenv support. Standalone parsing, chunking and core orchestration do not require a database or live provider.

Sources: [root configuration](pyproject.toml), [package declarations](packages/knowledge-orchestrator/pyproject.toml), [extraction dependencies](packages/entity-extract/pyproject.toml).

<a id="developer-operations-commands-and-actual-test-selection"></a>
### Commands and actual test selection

| Target | Actual behavior |
| --- | --- |
| `make install` | Runs `uv sync --group dev` |
| `make lint` | Runs Ruff lint and format checks on `packages` and `conftest.py` |
| `make typecheck` | Runs Mypy on all seven package source directories |
| `make test-unit` | Runs the PostgreSQL-only persistence guard, then plain `pytest -q` |
| `make test-postgres` | Requires `KDOCS_TEST_POSTGRES_URL`, then selects names matching `postgres or checkpoint or storage_conformance or materialization_recovery` |
| `make test-integration` | Runs `pytest -m integration` |
| `make build` | Builds each of the seven independent projects with `python -m build` |
| `make example` | Runs the deterministic product example into `.products/example` |

The name `test-unit` does **not** implement an integration/benchmark exclusion. Root pytest configuration declares marker descriptions but does not filter either marker. Plain pytest may collect marked tests, with unavailable integrations skipped according to their own gates. Likewise, the `test-postgres` name expression can include memory/checkpoint cases and is not a complete classification of every PostgreSQL-dependent test.

Choose explicit marker selection when required:

```sh
# Exclude marked integrations and benchmarks; individual unmarked service tests
# can still skip or run according to their own configuration.
.venv/bin/python -m pytest -c pyproject.toml -m 'not integration and not benchmark'

# Collect marked benchmarks explicitly.
.venv/bin/python -m pytest -c pyproject.toml -m benchmark

# One package, preserving the root fixtures and source paths.
.venv/bin/python -m pytest -c pyproject.toml packages/entity-extract/tests
```

From a package directory, use `python -m pytest -c ../../pyproject.toml tests`. The root configuration supplies `--import-mode=importlib`, asyncio settings, local source paths and shared support paths. It makes source importable; it does not supply third-party dependencies without installation.

Sources: [Makefile](Makefile), [pytest configuration](pyproject.toml), [persistence guard](packages/monitoring-audit/scripts/check_postgres_only.py).

<a id="developer-operations-environment-configuration"></a>
### Environment configuration

The product's `KnowledgeProductConfig.from_env` requires explicit values for `OPENROUTER_MODEL` and `OPENROUTER_EMBEDDING_MODEL`. `OPENROUTER_EMBEDDING_DIMENSIONS` is optional. The model names and dimension 1536 in `.env.example` are example choices, not fallback defaults supplied by this helper. `EmbeddingConfig` has its own standalone defaults; do not transfer those to product configuration.

Only an explicitly selected dotenv file is read; existing process variables take precedence. The helper can install `OPENROUTER_API_KEY` in the process environment when absent, without putting it in returned configuration. Credential availability is checked at execution. Reading valid configuration does not establish provider admission, useful quality or a successful request.

The current recommended product profile selects structured extraction, PyMuPDF layout parsing, native script/glyph handling and local image OCR. It sets `automatic_review=None` and `quote_grounding=False`. OCR requires local traineddata. Exact deadlines, call limits and model identities are in [configuration profiles](#17-configuration-profiles-and-budgets) and the [configuration implementation](packages/knowledge-orchestrator/src/knowledge_orchestrator/products/config.py).

<a id="developer-operations-local-services-and-postgresql-isolation"></a>
### Local services and PostgreSQL isolation

The optional reference Compose stack in `packages/knowledge-sources/deployment/compose.yaml` includes MinIO, PostgreSQL and FalkorDB. Start only the service needed for a check, from the repository root:

```sh
docker compose -f packages/knowledge-sources/deployment/compose.yaml up -d postgres
# Or, for explicitly configured S3 integration checks:
docker compose -f packages/knowledge-sources/deployment/compose.yaml up -d minio
```

The checked-in ports bind to loopback: PostgreSQL 15432, MinIO API 19000/console 19001, FalkorDB 16379. The stack's named volumes retain data. Starting a service does not initialize every SDK schema, configure test credentials or enable test opt-ins. Hosts own the injected clients and their lifecycle.

Use a disposable PostgreSQL database and set `KDOCS_TEST_POSTGRES_URL` to its URL with schema-creation privileges. Root `conftest.py` wraps every test in `isolated_postgres_tests`, but a test schema is created only when a test requests a PostgreSQL URL. Each requested logical database key receives a unique `pgtest_...` schema and schema-only search path. Teardown disposes tracked engines and drops those schemas. This is schema isolation within the configured database, not a new database server per test.

If no database URL is configured, tests requesting it skip. The support helper also recognizes legacy `MA_TEST_DATABASE_URL` and `CHUNK_EMBED_TEST_POSTGRES_URL`, although `make test-postgres` specifically requires `KDOCS_TEST_POSTGRES_URL`. Source integration additionally needs its explicit `KDOCS_SOURCE_S3_INTEGRATION=1` opt-in and configured MinIO credentials/endpoint. Temporal integration has separate service configuration; no scheduler starts on SDK import.

Sources: [service stack](packages/knowledge-sources/deployment/compose.yaml), [root fixtures](conftest.py), [PostgreSQL isolation](packages/monitoring-audit/tests/support/postgres_test_support.py), [source tests](packages/knowledge-sources/tests/test_minio.py), [Temporal tests](packages/knowledge-orchestrator/tests/test_temporal_integration.py).

<a id="developer-operations-source-map-and-representative-tests"></a>
### Source map and representative tests

Use module roles and current test paths to navigate. File counts and statements that a module is "new" or "untracked" are working-tree observations, not durable SDK contracts.

| Package | Implementation entry points | Representative tests |
| --- | --- | --- |
| `monitoring-audit` | `monitor.py`, `audit.py`, `attempts.py`, `telemetry.py`, `metadata.py`, `postgres.py` | [attempt hooks](packages/monitoring-audit/tests/test_attempt_hooks.py), [audit](packages/monitoring-audit/tests/test_audit.py), [telemetry](packages/monitoring-audit/tests/test_telemetry.py) |
| `chunk-embed` | `client.py`, `chunking.py`, `embeddings.py`, `governance.py`, `provenance.py` | [chunk client](packages/chunk-embed/tests/test_chunking_client.py), [strategies](packages/chunk-embed/tests/test_import_and_strategies.py), [embeddings](packages/chunk-embed/tests/test_embeddings.py), [governance](packages/chunk-embed/tests/test_governance.py) |
| `document-parser` | `client.py`, `sources.py`, `registry.py`, `workers.py`, `validation.py`, `adapters/layout.py`, `adapters/native_glyphs.py` | [formats](packages/document-parser/tests/test_formats.py), [resources](packages/document-parser/tests/test_resources.py), [qualification](packages/document-parser/tests/test_parser_profile_qualification.py), [math layout](packages/document-parser/tests/test_math_layout.py) |
| `entity-extract` | `client.py`, `checkpoints.py`, `incremental.py`, `writing.py`, `structured/runtime.py`, `ontology/engine.py`, `ontology/product_schema.py` | [structured admission](packages/entity-extract/tests/test_structured_admission.py), [recovery](packages/entity-extract/tests/test_recovery.py), [Core engine](packages/entity-extract/tests/test_shacl_core.py), [product schema](packages/entity-extract/tests/test_product_schema.py), [ontology requests](packages/entity-extract/tests/test_structured_ontology.py) |
| `knowledge-eval` | `evaluator.py`, `builtin.py`, `judges.py`, `comparison.py`, `export.py` | [metrics](packages/knowledge-eval/tests/test_builtin_metrics.py), [execution edges](packages/knowledge-eval/tests/test_execution_edges.py), [comparison/export](packages/knowledge-eval/tests/test_comparison_export.py) |
| `knowledge-orchestrator` | `core.py`, `decisions.py`, `context.py`, `updates.py`, `products/builder.py`, `products/verification.py`, `products/schema.py` | [core safety](packages/knowledge-orchestrator/tests/test_core_safety.py), [decision recovery](packages/knowledge-orchestrator/tests/test_decision_recovery.py), [product schemas](packages/knowledge-orchestrator/tests/test_product_shacl.py), [product example](packages/knowledge-orchestrator/tests/test_product_example.py) |
| `knowledge-sources` | `client.py`, `connectors.py`, `stores.py`, `artifacts.py`, `postgres.py` | [sync](packages/knowledge-sources/tests/test_sync.py), [stores](packages/knowledge-sources/tests/test_stores.py), [S3](packages/knowledge-sources/tests/test_s3.py) |

List the actual suite with `python -m pytest -c pyproject.toml --collect-only -q` after installation. Test module names alone do not establish coverage or a passing result. Test fixture labels and perfect programmed judgments do not establish live extraction accuracy.

<a id="developer-operations-product-success-and-domain-validation"></a>
### Product success and domain validation

Every new `create_product` call resolves a packaged ontology and product shapes before provider calls. Structured requests receive bounded ontology context and explicit domain bindings. After extraction, evaluation and effective-view construction, the builder projects qualified claims/evidence to RDF and runs full SHACL Core through a bounded pySHACL worker. A completed nonconforming report, invalid shapes or a validation execution failure prevents source acknowledgment and the success manifest. Retained diagnostics remain available.

`product_schema=` or `KnowledgeProductConfig.product_schema` supplies additive domain ontology/shapes. It cannot replace reserved base terms or weaken shared requirements. Literal lexical forms, negative polarity, modality, conditions and evidence remain on qualified claim records. SHACL conformance and source support answer separate questions.

`schema/` contains the effective graph, mapping, schema inputs and reports. The manifest's schema receipt binds policy, engine version, digests and outcome; source acknowledgments reference the validation ID. Offline verification reconstructs the graph and reruns the recorded engine version. Historical products retain their original protocol and report validation as not performed where applicable.

Sources: [product schema resolution](packages/entity-extract/src/entity_extract/ontology/product_schema.py), [product builder](packages/knowledge-orchestrator/src/knowledge_orchestrator/products/builder.py), [schema export/verification](packages/knowledge-orchestrator/src/knowledge_orchestrator/products/schema.py), [ontology and SHACL guide](#extraction-ontology).

<a id="developer-operations-provider-hooks-evidence-and-lifecycle-interpretation"></a>
### Provider hooks, evidence and lifecycle interpretation

`monitoring_audit.attempts.provider_attempt` is an **async** context manager for one actual provider invocation. `attempt_scope` binds the observer; `capture_payload` and `capture_http_response` route bodies to protected capture. They do not append those bodies to the sanitized audit/telemetry stream. `capture_observation` records tool exchanges without inventing provider usage. `AttemptHookError` is an ordinary nonretryable exception; cancellation and `KeyboardInterrupt` are different control outcomes.

`EvidenceSpan` checks quote length at construction. Actual source equality, admitted-range bounds and native evidence references are checked separately by extraction/grounding validation. A span of the right length alone is insufficient. Chunk `SourceSpan` carries source ranges; reconstruct chunk text by concatenating slices rather than assuming every chunk span has an extraction-style `quote` field.

Extraction strategy determines which provider stages run: joint, staged, deep and structured are alternative protocols. Named stage identifiers do not define one seven-step pipeline. Structured semantic status (`supported`, `needs_review`, `rejected`) is separate from `AssertionRecord.state`. Extraction returns candidates; automatic support is not `policy_approved` or `human_verified`. These state values do not describe an enforced linear transition chain. Lifecycle/approval observations require their own host authority and target bindings.

Accepted extraction windows use `AcceptedWindow` and `MemoryCheckpointStore`, `PostgresCheckpointStore` or `LedgerCheckpointStore`. Their identities bind source, strategy, computation/configuration and dependencies; the orchestrator's plugin/config/input checkpoint key is a different mechanism. Incremental reuse is conservative: changed or ambiguous mappings, opaque extensions and whole-document dependencies can force full recomputation. Plans make no provider calls and do not promise minimum work.

Sources: [attempt hooks](packages/monitoring-audit/src/monitoring_audit/attempts.py), [source validation](packages/entity-extract/src/entity_extract/client.py), [semantic contracts](packages/entity-extract/src/entity_extract/semantic.py), [lifecycle](packages/entity-extract/src/entity_extract/lifecycle.py), [accepted windows](packages/entity-extract/src/entity_extract/checkpoints.py), [incremental guide](#extraction-incremental).

<a id="developer-operations-schema-exports-and-package-builds"></a>
### Schema exports and package builds

Schema export scripts are package-specific:

```sh
.venv/bin/python packages/monitoring-audit/scripts/export_schemas.py
.venv/bin/python packages/chunk-embed/scripts/export_schemas.py
.venv/bin/python packages/document-parser/scripts/export_schemas.py
.venv/bin/python packages/entity-extract/scripts/export_schemas.py
.venv/bin/python packages/knowledge-eval/examples/export_schemas.py
```

The source and orchestrator packages do not currently provide a `scripts/export_schemas.py`; do not substitute an arbitrary package into that path. JSON schema versions vary by contract. They must be checked against the owning model/exporter rather than described as one SDK-wide version.

`knowledge-eval` explicitly includes its generated `schemas/` directory in its wheel using Hatch `force-include`. The other wheel declarations select their `src/<import-name>` package; a top-level package `schemas/` directory is not universally included by that setting. Entity-extract's packaged ontology/shapes are resources inside `src/entity_extract/ontology/resources`, a distinct packaging case. Inspect built archive contents before depending on a resource being distributed. An sdist's explicit documentation/test inclusion is also distinct from wheel contents.

Sources: [evaluation wheel configuration](packages/knowledge-eval/pyproject.toml), [extraction wheel configuration](packages/entity-extract/pyproject.toml), [orchestrator build configuration](packages/knowledge-orchestrator/pyproject.toml).

<a id="developer-operations-documentation-and-ci-ownership"></a>
### Documentation and CI ownership

The maintained entry points are the root `README.md`, `SDK-GUIDE.md` and the package-owned docs. Update the relevant package contract and its consolidated handbook section together. Repository agent guidance points to these files. There is no scheduled documentation-regeneration workflow remaining in this checkout; no test/build GitHub Actions workflow is supplied by this cleanup. Run the appropriate local checks or add a separately reviewed CI workflow when the host needs one.

<a id="developer-operations-documentation-accuracy-review"></a>
### Documentation accuracy review

The generated documentation was useful as a navigation outline but was not correct enough to preserve verbatim. The following corrections are integrated in the maintained documentation:

| Previous claim | Correct interpretation and evidence |
| --- | --- |
| Sample model IDs and 1536 dimensions are product defaults | `from_env` requires the two model names; dimensions are optional; see product configuration |
| The default orchestrator runs embedding and extraction | Bare `default_workflow()` parses/chunks/evaluates; product creation explicitly includes model stages |
| Every extraction runs seven named stages | Actual stages depend on the selected strategy; see `ExtractionClient.aextract` |
| Matching quote length proves source equality | Length and exact source/admitted-range checks are separate validators |
| Assertions automatically pass through a linear approval chain | Candidate lifecycle, structured support and host approval are separate contracts |
| There is a `CheckpointStorage` class using plugin checkpoint keys | Extraction uses `AcceptedWindow` stores; orchestration has different step keys |
| Incremental processing guarantees minimal re-extraction | Exact mappings and complete dependency pins determine conservative reuse |
| Full ontology/shape validation is only optional or a custom subset | Standalone ontology is optional; every new product requires the pySHACL Core gate |
| Native glyph recovery repairs arbitrary unmapped symbols | It uses recognized explicit font mappings and geometry, preserving ambiguous glyphs |
| All constructors perform no I/O and all models are frozen | Individual APIs differ: explicit config/schema helpers can read files; `ReviewConfig` is not frozen; frozen containers do not universally imply deep immutability |
| Audit is always required and provider bodies go to audit | Optional audit and required audit differ; bodies use protected capture |
| `test-unit` excludes integrations and benchmarks | It runs plain pytest; marker declarations do not apply exclusions |
| PostgreSQL isolation creates a database for every test | Schemas are created lazily per requested logical test database and cleaned up |
| Schemas ship in every wheel through `force-include` | Only evaluation explicitly includes its top-level JSON schemas that way |
| Every package has the same schema-export path | Four packages use `scripts/`; evaluation uses `examples/`; the others have no such exporter |
| Listed source paths and test counts are stable | The runbook now uses verified paths and collection commands instead of stale counts |

For native glyph limits, see the [parser guide](#parser-guide-native-scientific-glyph-recovery). For model mutability and required-audit semantics, see [review configuration](packages/entity-extract/src/entity_extract/source_review.py) and [audit client](packages/monitoring-audit/src/monitoring_audit/audit.py).
