# How the Knowledge SDKs work, end to end

This guide explains the seven SDKs in this checkout as one system: how original bytes become evidence-bearing knowledge, which APIs participate, what is persisted, and how execution, verification, updates and recovery work. It describes the current source, including the structured product profile selected by `KnowledgeProductConfig.from_env`. Historical product bundles can use other extraction and review policies.

The intended reader is a developer who needs to integrate the SDKs, follow a result back to its source, diagnose a failed run, or find the right extension point. Start with the working example, then follow the data through each stage. The linked implementations are the primary references; package guides provide the complete field-level contracts.

For development commands, test selection, local services, source navigation and packaging, see the [developer runbook](operations.md), also included in the [unified handbook](../../../SDK-GUIDE.md#developer-operations).

## Contents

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

## 1. System overview and package boundaries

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

Primary references: [workspace README](../../../README.md), [package declarations](../pyproject.toml), [built-in adapters and workflow](../src/knowledge_orchestrator/adapters.py), [product builder](../src/knowledge_orchestrator/products/builder.py).

## 2. Run a complete local example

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

Sources: [complete example](../examples/create_knowledge_product.py), [fixture implementations](../examples/knowledge_product_fixtures.py), [offline core example](../examples/offline.py), [consumer-level example tests](../tests/test_product_example.py).

## 3. Contracts, evidence and identity

### 3.1 The canonical document is the common input

The parser normalizes file-specific output into a `DocumentArtifact`. It contains a source descriptor, ordered `ContentBlock` objects, available pages/tables/cells, evidence regions and a parse-quality report. `ParseResult` wraps that document with resolved configuration, source profiling, routing attempts, fingerprints and provenance.

`parsed.to_chunk_document()` produces the neutral `ChunkDocument` used by chunking and extraction. This conversion preserves the canonical source, blocks, pages, tables, evidence and upstream provenance; it does not parse the document again.

### 3.2 Offsets always name the original canonical block

For a span with `block_id`, `start`, `end` and `quote`, the key invariant is:

```python
blocks[span.block_id].text[span.start : span.end] == span.quote
```

Ranges are half-open Python Unicode codepoint ranges. They are not byte positions in a PDF or UTF-8 file, and they are not JavaScript UTF-16 indices. For example, `Zoë paid €5.` has different character and UTF-8 byte lengths. A window beginning partway through a block still uses absolute positions within the whole block.

Evidence references connect those text ranges to native evidence records such as a PDF page/region or a table cell. The available precision depends on the parser. A page locator cannot be promoted to a precise bounding box by relabeling it.

### 3.3 Keep these identities distinct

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

Sources: [canonical contracts](../../chunk-embed/src/chunk_embed/contracts.py), [neutral document](../../chunk-embed/src/chunk_embed/documents.py), [extraction models](../../entity-extract/src/entity_extract/models.py), [source contracts](../../knowledge-sources/src/knowledge_sources/contracts.py).

## 4. Capture sources and emit changes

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

Sources: [source guide](../../knowledge-sources/docs/guide.md), [sync client](../../knowledge-sources/src/knowledge_sources/client.py), [connectors](../../knowledge-sources/src/knowledge_sources/connectors.py), [artifact stores](../../knowledge-sources/src/knowledge_sources/artifacts.py).

## 5. Parse bytes into a canonical document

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

Sources: [parser guide](../../document-parser/docs/guide.md), [parser client](../../document-parser/src/document_parser/client.py), [registry](../../document-parser/src/document_parser/registry.py), [worker supervision](../../document-parser/src/document_parser/workers.py), [semantic validation](../../document-parser/src/document_parser/validation.py).

## 6. Plan source-preserving chunks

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

Sources: [chunk guide](../../chunk-embed/docs/guide.md), [chunk client](../../chunk-embed/src/chunk_embed/client.py), [boundary implementation](../../chunk-embed/src/chunk_embed/chunking.py), [conformance checks](../../chunk-embed/src/chunk_embed/conformance.py), [source-rich adapter](../src/knowledge_orchestrator/adapters.py).

## 7. Create governed embeddings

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

Sources: [embedding implementation](../../chunk-embed/src/chunk_embed/embeddings.py), [provider transport](../../chunk-embed/src/chunk_embed/providers.py), [governance](../../chunk-embed/src/chunk_embed/governance.py), [cache](../../chunk-embed/src/chunk_embed/cache.py), [embedding guide](../../chunk-embed/docs/guide.md#embedding-configuration-and-deliberate-remote-use).

## 8. Extract entities and assertions

`ExtractionClient` reads a string, a `ChunkDocument`, or parser/chunk/pipeline output that preserves the original source blocks. A chunk result without retained original source cannot substitute generated summaries or embedding inputs as claim evidence.

The high-level execution path is:

1. Validate source/configuration, authorize current scope and establish producer identity.
2. Plan bounded windows over original source ranges and account for serialized request overhead.
3. Reuse eligible accepted checkpoints after validating source/dependency/configuration pins.
4. Execute unresolved windows through the selected strategy and shared governor.
5. Validate source evidence, endpoint references, literals and qualifiers.
6. Merge accepted windows in source order; mint generation-bound identities and retain coverage, metadata and provenance.
7. Return an `ExtractionResult`. Graph writing is an explicit subsequent operation.

### 8.1 What is extracted

Entities retain labels, types and local mention support. Assertions have a subject, predicate and exactly one resource object or literal. Evidence spans retain exact original block locations. Qualifiers preserve polarity, modality, attribution, conditions, quantities and source time information. An ordinary extracted assertion remains a candidate; semantic assessment and host approval are separate records.

`ExtractionResult` includes the original document, entities, mentions, assertions, evidence, assessments, coverage, usage, stopping reason, resolved configuration, metadata and provenance. Structured extraction also adds `semantic_report`.

### 8.2 Strategy selection changes the actual work

| Strategy | Work | Interpretation |
| --- | --- | --- |
| `llm_joint` | Joint entities and relationships for each window | Grounded single-pass baseline without a separate verifier stage |
| `llm_staged` | Entities, then relationships, then verification | One assessment per accepted assertion |
| `agentic_deep` | Staged extraction plus bounded critique/tool actions | Default standalone strategy; additional bounded repair/context work |
| `structured` | Source catalogs, native candidates, generation, field checks, assessment, bounded repair and coverage | Current `from_env` product strategy |

Deep tool actions are limited to `inspect_neighbor`, `retrieve_terms`, `repair` and `reconcile`. Context extensions can select original ranges; they cannot introduce invented evidence. There is no unrestricted tool agent.

### 8.3 Structured extraction in detail

The structured strategy aims to preserve one meaningful atomic relationship/value together with the context needed to interpret it.

- **Catalog and context:** Build bounded evidence catalogs from admitted source ranges, explicitly resolved references and applicable source context. Models select catalog IDs; the SDK computes exact original offsets.
- **Native candidates:** Supported native table layouts yield values with row, column, header, lexical value and available owner/caption context. Explicit numbered statements and selected prose quantities can also seed candidates. Native table candidates follow deterministic source checks; prose candidates pass the model assessment path.
- **Generation:** Request typed candidates for the primary source prose. Predicates have a controlled versioned vocabulary. Source-role guards reject invalid combinations rather than accepting a copied word as proof of a relationship.
- **Qualification and validation:** Preserve explicit numeric bounds, modality, local/section scope and conditions. Validate exact evidence and field support. Repeated symbols in different scopes remain distinct.
- **Assessment:** Assess subject, predicate direction, object/value, modality, scope, conditions and polarity. The response must cover exactly the required candidate IDs. A positive overall answer cannot override a failed required field check.
- **Repair:** Request complete candidate replacements, then reassess them. Batches contain at most four candidates; at most two semantic repair rounds run, regardless of a larger legacy repair setting.
- **Coverage:** Make a bounded omission pass over the final supported candidates. Recovered candidates go through the same validation/assessment process. This pass is not a guarantee of exhaustive recall.
- **Disposition:** Retain `supported`, `needs_review` and rejected histories with reasons, predecessor links and captured provider exchanges. OCR-only uncertainty, unresolved references or conflicting parameter values prevent unsupported automatic promotion.

Structured qualifiers add `context`, `field_support`, `scope_id` and `semantic_status` alongside the existing conditions. A numerical result can therefore retain its model, dataset, metric, unit and threshold. A theorem conclusion retains source hypotheses. Flattening these into an unconditional edge would lose meaning.

### 8.4 Views and historical grounding paths

For structured results, `select_view(result, "supported")` and `select_view(result, "needs_review")` derive views while retaining original claim IDs and child provenance. Product loading maps these into the effective and unresolved files described below.

Historical strategies can use `QuoteGroundingProvider`: quote alignment or catalog selection locates support and restores exact offsets before strict validation. The product configuration model defaults `quote_grounding=True`; the current `from_env` structured profile explicitly sets it to `False`. Do not assume the old quote adapter wraps every product run.

An optional ontology supplies local versioned vocabulary guidance or strict membership constraints. Guidance allows explicit open terms; strict mode separates violations into findings. Ontology membership does not prove a relationship. Imports resolve only supplied local dependencies; ontology support is not required for open extraction.

Sources: [extraction client](../../entity-extract/src/entity_extract/client.py), [structured runtime](../../entity-extract/src/entity_extract/structured/runtime.py), [structured contracts](../../entity-extract/src/entity_extract/structured/contracts.py), [structured guide](../../entity-extract/docs/structured.md), [grounding adapter](../../entity-extract/src/entity_extract/grounding.py), [ontology guide](../../entity-extract/docs/ontology.md).

## 9. Evaluate the resulting knowledge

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

Sources: [builder evaluation](../src/knowledge_orchestrator/products/builder.py), [snapshot adapter](../../entity-extract/src/entity_extract/knowledge_evaluation.py), [evaluator](../../knowledge-eval/src/knowledge_eval/evaluator.py), [built-in metrics](../../knowledge-eval/src/knowledge_eval/builtin.py), [evaluation guide](../../knowledge-eval/docs/guide.md).

## 10. Orchestrate and select candidates

### 10.1 A validated DAG and a finite recipe catalog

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

### 10.2 The accepted state machine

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

### 10.3 Read every status independently

| Field | Values | Meaning |
| --- | --- | --- |
| `execution_status` | `complete`, `partial`, `failed`, `cancelled`, `suspended` | Whether bounded execution finished and whether effects are unresolved |
| `quality_status` | `provisional`, `assessed`, `qualified`, `failed` | Strength of selected candidate's evaluation evidence |
| `capture_status` | `complete`, `partial`, `unknown` | Availability/completeness of requested capture |
| `durability` | `memory`, `durable` | Run-store acceptance, independently of graph/file receipts |
| `ready_for_review` | Boolean | A selected candidate is available for explicit review |

`assessed` requires passing gates for every requested goal and all required gates. `qualified` additionally requires matching dataset identity and passing benchmark-basis gates for every goal and required gate. A dataset name or model confidence alone is insufficient. Partial extraction is ineligible unless `ProductSpec.allow_partial_outputs=True`; the high-level product builder still requires a complete extraction.

Sources: [core](../src/knowledge_orchestrator/core.py), [decision acceptance](../src/knowledge_orchestrator/decisions.py), [contracts and quality predicates](../src/knowledge_orchestrator/contracts.py), [plugin validation](../src/knowledge_orchestrator/plugins.py), [API reference](api.md).

## 11. Build and consume a portable product

### 11.1 The live API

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

### 11.2 The builder's actual sequence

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

### 11.3 Bundle layout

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

### 11.4 Load the intended view

| Call | Result |
| --- | --- |
| `load_product_extractions(path)` | Verified effective view: structured supported output, bound legacy amendments, or original extraction |
| `load_product_extractions(path, view="candidates")` | Original processing results with available candidate/semantic diagnostics |
| `load_product_extractions(path, view="needs_review")` | Structured unresolved view; rejects products without that policy |

The loader verifies the bundle before loading. Reading `extraction.json` directly always gives the original processing receipt, which may differ from the effective knowledge view.

Legacy source-review products can retain host-supplied retain/exclude/add decisions through `apply_product_review`, exporting to a new destination with original artifacts preserved. Structured products instead bind correction to their extraction/repair policy; the verifier rejects a mixed structured-plus-legacy-amendment policy. Review and automatic support do not confer human or publication approval.

Sources: [builder](../src/knowledge_orchestrator/products/builder.py), [configuration](../src/knowledge_orchestrator/products/config.py), [structured export](../src/knowledge_orchestrator/products/structured.py), [effective loader](../src/knowledge_orchestrator/products/reviews.py), [product guide](products.md), [semantic review](semantic-review.md).

## 12. Verify a product without model calls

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

Sources: [verifier](../src/knowledge_orchestrator/products/verification.py), [structured verification](../src/knowledge_orchestrator/products/structured.py), [structured replay](../../entity-extract/src/entity_extract/structured/replay.py), [tamper checks](../tests/test_products.py), [structured product tests](../tests/test_structured_product.py).

## 13. Project and write graphs

Projection and materialization are separate operations.

`ProjectionClient.project(result)` builds a graph-oriented view. `export_graphrag(...)` exports GraphRAG tables plus a lossless sidecar retaining canonical assertions, qualifiers, evidence and provenance. The sidecar is required for an exact extraction round trip; plain relationship tables can lose important context. The product builder exports these files without automatically writing an external graph.

`ExtractionClient.write(result)` / `awrite` explicitly materializes candidates into an injected graph backend. Available adapters include memory, Neo4j and FalkorDB. Candidate persistence does not itself approve assertions. Contextual/conditional assertions must retain their qualifiers rather than being flattened into unconditional positive shortcuts.

Before graph mutation, writing retains an immutable protected `WritePlan`: exact extraction, mutation/checksum manifest, operation IDs, baseline revision and applicable approval/partial-output choices. Actual graph operation markers/receipts establish materialization. A metadata observation alone does not prove the write happened.

For restart recovery, inject a durable plan store and require it explicitly. `recover_write` reads the protected plan under current authority, checks graph markers and resumes unresolved work with namespace coordination. `reconcile_write` observes actual markers. Abandonment records a host decision and preserves later reconciliation; it cannot roll back an already dispatched remote mutation.

`GraphStagingSink` lets orchestration stage candidates in a dedicated namespace with idempotency/reconciliation. Its default local bindings/write plans remain process-local unless the host provisions appropriate durable components. A durable graph server is not sufficient to make the whole workflow recoverable.

Sources: [projections](../../entity-extract/src/entity_extract/projections.py), [projection guide](../../entity-extract/docs/projections.md), [write implementation](../../entity-extract/src/entity_extract/writing.py), [materialization guide](../../entity-extract/docs/materialization.md), [staging sinks](../src/knowledge_orchestrator/sinks.py).

## 14. Process updates, reuse and withdrawals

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

Sources: [update coordinator](../src/knowledge_orchestrator/updates.py), [dependency index](../src/knowledge_orchestrator/dependencies.py), [incremental implementation](../../entity-extract/src/entity_extract/incremental.py), [incremental guide](../../entity-extract/docs/incremental.md), [update tests](../tests/test_source_updates.py).

## 15. Capture, monitoring, audit and authority

### 15.1 Four kinds of retained information

| Mechanism | Contents | Failure/ownership semantics |
| --- | --- | --- |
| Monitoring | Sanitized bounded operational facts, timings, counts, IDs, usage when exposed | Best effort; host explicitly starts exporters |
| Audit | Immutable event/action/outcome records and accepted persistence receipts | Required audit failure blocks the relevant acceptance |
| Provenance | Producer identities, source/derivation links, accepted/rejected decisions, known gaps | Describes evidence and completeness independently of approval |
| Protected capture | Original bytes, resolved configuration, inputs/outputs, provider bodies and decisions | Artifact retention/authorization governs reads and recovery |

Logging a success does not substitute for an audit checkpoint. A provenance hash does not retain its payload. Capturing payloads does not make a process-local run store durable. Each mechanism answers a different operational question.

Full orchestration capture is the default. `CapturePolicy` can exclude kinds, require particular kinds, redact fields and set expiry/size bounds. Required missing captures block acceptance. `capture_manifest` projects current availability; `get_report` can show partial capture after expiry/deletion without rewriting accepted history. `purge_captures` records deletion intents and tombstones after acknowledged removal. Physical backups/retention remain host concerns.

SDK HTTP providers can expose raw HTTP plus normalized request/response capture. An arbitrary injected provider may expose less. Capability declarations are host contracts; they cannot prove trusted custom Python reported every transport byte. Provider bodies go to protected capture, never monitoring events.

### 15.2 Provider attempt governance

`monitoring_audit.attempts` supplies context-local hooks. The orchestrator installs an observer around governed operations. Before each actual provider attempt it authorizes current identity, checks consent/allowlists/deadline, reserves attempt/cost capacity and creates an attempt identity. Completion/error and protected payload observations link to that invocation. A custom provider must use the same hooks to participate correctly.

Retries and failed invocations consume attempt capacity. Tool observation capture does not invent an extra provider call. `usage` contains exposed provider facts; unknown usage/cost remains unknown. Setting `max_spend` requires a host-supplied conservative reservation estimator at construction; the SDK contains no implicit price table.

### 15.3 The host supplies authentication and access policy

Tenant/actor/workspace IDs are provenance labels supplied by a trusted caller. They are not authentication. Host callbacks authorize source reads, execution, attempt admission, acceptance, artifact/lineage/export reads and sink writes. Omitted callbacks use trusted local-host semantics. Shared services must derive scope from their real authenticated session and inject current policy.

Serialized configuration cannot import arbitrary executable plugins and rejects common credential keys. Registered Python plugins/callbacks/providers are trusted code; the SDK is not their sandbox. A source reference or content hash never grants access.

Sources: [capture](../src/knowledge_orchestrator/capture.py), [step context and attempt observer](../src/knowledge_orchestrator/context.py), [attempt hooks](../../monitoring-audit/src/monitoring_audit/attempts.py), [monitoring/audit reference](../../monitoring-audit/docs/api.md), [provenance](../../chunk-embed/src/chunk_embed/provenance.py).

## 16. Durability, cancellation and recovery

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

Sources: [run stores](../src/knowledge_orchestrator/stores.py), [capture stores](../src/knowledge_orchestrator/capture.py), [Temporal integration](../src/knowledge_orchestrator/temporal.py), [batch implementation](../src/knowledge_orchestrator/batch.py), [checkpoint storage guide](../../entity-extract/docs/storage.md), [decision recovery tests](../tests/test_decision_recovery.py).

## 17. Configuration profiles and budgets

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

Sources: [product profile](../src/knowledge_orchestrator/products/config.py), [run/capture defaults](../src/knowledge_orchestrator/contracts.py), [extraction defaults](../../entity-extract/src/entity_extract/config.py), [parser defaults](../../document-parser/src/document_parser/config.py), [embedding defaults](../../chunk-embed/src/chunk_embed/embeddings.py).

## 18. Extension points and ownership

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

Sources: [plugin API](../src/knowledge_orchestrator/plugins.py), [provider protocols](../../entity-extract/src/entity_extract/providers.py), [embedding providers](../../chunk-embed/src/chunk_embed/providers.py), [custom metrics](../../knowledge-eval/docs/guide.md#external-knowledge-and-custom-metrics), [telemetry lifecycle](../../monitoring-audit/docs/api.md#exporter-startup-and-ownership).

## 19. Troubleshooting and verification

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

## 20. Source reading map and glossary

Read these in order for the complete journey:

1. [Product example](../examples/create_knowledge_product.py): concrete caller composition.
2. [Product builder](../src/knowledge_orchestrator/products/builder.py): capture, workflow, evaluation, export and acknowledgment order.
3. [Built-in adapters](../src/knowledge_orchestrator/adapters.py): exact types and source preservation between SDKs.
4. [Core](../src/knowledge_orchestrator/core.py) and [decisions](../src/knowledge_orchestrator/decisions.py): fenced execution and candidate selection.
5. [Extraction client](../../entity-extract/src/entity_extract/client.py) and [structured runtime](../../entity-extract/src/entity_extract/structured/runtime.py): windows, source-grounded candidates and bounded repair.
6. [Product verifier](../src/knowledge_orchestrator/products/verification.py): the bundle's executable consistency contract.
7. [Core safety tests](../tests/test_core_safety.py), [product tests](../tests/test_products.py) and [structured product tests](../tests/test_structured_product.py): failure and tampering examples.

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


## Ontology and SHACL in the product journey

Every new local and live product resolves a pinned base ontology/shapes before provider calls, supplies ontology context to extraction, and validates the complete qualified RDF graph with pySHACL before source acknowledgement. `schema/` contains the base/domain/effective schemas, record mapping, knowledge graph and full/normalized reports. Domain rules extend the base contract through `ProductSchema`; they cannot remove evidence requirements. See the [ontology and full Core guide](../../entity-extract/docs/ontology.md). The product verifier reconstructs and validates these artifacts without source access or model calls. Historical products retain their original validation protocol. Conformance is separate from semantic accuracy and approval.
