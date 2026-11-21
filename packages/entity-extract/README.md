# entity-extract

Independent Python SDK for LLM-backed entity and relationship extraction with exact source evidence and versioned metadata. Python 3.11+. Standalone clients default to bounded `agentic_deep`; the existing application runtime retains its compatibility profile unless configured.

Install local packages together in this monorepo:

```sh
uv pip install ./packages/monitoring-audit ./packages/chunk-embed ./packages/document-parser './packages/entity-extract[http,ontology,falkordb]'
```

```python
from entity_extract import ExtractionClient, ExtractionPolicy, HTTPCompletionProvider
from entity_extract.graphs import connect

provider = HTTPCompletionProvider(model="your-explicit-model")  # OPENROUTER_API_KEY
policy = ExtractionPolicy(
    remote_processing_consent=True,
    allowed_models=("your-explicit-model",),
    allowed_providers=("openrouter",),
)
client = ExtractionClient(provider=provider, policy=policy)
result = client.extract("Alice works at Acme.")
# Supply an explicit endpoint and namespace; connect defaults to FalkorDB.
graph = connect("redis://localhost:6379", "candidate_graph").initialize()
written = client.write(result, graph=graph)
```

`extract/aextract`, `iter_extract/aiter_extract`, `write/awrite`, `extract_and_write/aextract_and_write`, `operation(...).execute/aexecute` and `inspect_capabilities` are public entry points. Async batch input can be an async iterable. Batch errors contain codes and retryability, excluding raw provider messages. Both sync and async batch APIs consume inputs incrementally.

Use `llm_joint` for one-pass extraction, `llm_staged` for mentions → relationships → support assessment, or `agentic_deep` for staged extraction plus critique, bounded source inspection and repair. Deep defaults: 10,000 codepoints/40,000 UTF-8 bytes per window, 128,000/512,000 per document, 64 windows, concurrency ceiling 2, 300-second deadline, 128 provider attempts, 60-second request timeout, two transport attempts and one semantic repair per window. Mandatory stages reserve their transport-attempt allowance before optional work. Declare a `revision` on custom extension implementations to enable checkpoint reuse; it must cover their behavior and configuration. No local tokenizer or implicit model selection is used.

Inputs include strings, `ChunkDocument`, parser results and chunk results retaining `source_document`. Summaries and embedding-generated text cannot replace original evidence. Half-open offsets count Python Unicode codepoints. Relationships can cite several original spans. Qualifiers, source-time precision, support judgments and approvals are separate.

## Extension contracts

Duck-typed extension points are documented in `protocols.py`: completion provider, strategy, planner, verifier, conservative resolver, original-context reader, ontology retriever, checkpoint store, metadata store and graph adapter. Async extensions run under the remaining deadline and a bounded tool count. Providers must use the supplied completion admission path; arbitrary external I/O inside trusted host plug-ins is the host's responsibility. Source/ontology/tool contents are untrusted model data. Agents can select only `inspect_neighbor`, `retrieve_terms`, `repair`, `reconcile`.

`ExtractionConfig.from_file` loads JSON, TOML or YAML (`yaml` extra). See [config.json](examples/config.json). For RDF context use `OntologyManager.import_bundle`, then `client.extract(source, ontology=bundle, class_uris=["urn:example:Person"])`. Omit `class_uris` for all eligible classes. Context neighborhoods are bounded and expose omissions. Guidance is default; set `ontology_mode="strict"` for closed vocabulary. This is not a general OWL reasoner.

## Bounded execution and completed-window recovery

Built-in strategies process independent source windows concurrently up to
`concurrency`, then merge coverage and candidates in source order. A shared
attempt/tool/deadline governor reserves worst-case transport capacity for mandatory
stages before optional repair. Each window owns its assessments, context and audit
session; extension calls within one window remain serial. Cancellation retains
actual completed and unknown attempts, and never becomes ordinary partial success.
Provider numeric usage must be finite and nonnegative; Boolean measurements reject.
Nonnumeric provider detail objects are omitted from the numeric usage projection.

`MemoryCheckpointStore` provides process-local accepted-window recovery. For durable
recovery use `PostgresCheckpointStore(engine=existing_engine, tenant_id=...)`, with
explicit `initialize()` or [003_windows.sql](migrations/003_windows.sql), or
`LedgerCheckpointStore` with an existing host ledger and current claim. A fresh
client resumes the exact accepted candidates, assessments and context without
repeating verification/critique calls. Source spans and canonical identities are
revalidated; checkpoint durability never upgrades captured audit durability.
First acceptance wins and competing producers return that same winner. Historical
untyped incomplete checkpoints need recomputation; the `save` spelling remains a
compatibility alias for typed acceptance.

Checkpoint identity binds source/configuration, actual prompt/schema content, model,
RDF content, selected context, scopes and host policy. Custom extensions without an
explicit `revision` disable reuse conservatively. That revision must cover their
complete behavior and configuration; optional `configuration_digest` and
`cache_identity` declarations also enter identity. The built-in ontology retriever
binds its algorithm, index revision and RDF data. Additional source dependencies,
including critique previews, remain distinct from admitted claim evidence.

Storage and audit sinks run on a bounded execution-owned worker pool. Audit writes
use immutable snapshots and adopt durability only after acknowledgement. An
uncancellable backend write can finish after timeout; later recovery consults
accepted records. No backend receipt is invented. Runtime SDK extraction uses the
existing ledger, current admission and captured claim for checkpoint acceptance;
its original prepare provenance travels with the rich outcome. See the offline
[checkpoint example](examples/checkpoints.py) and [storage setup](docs/storage.md).

## Incremental extraction

`plan_incremental(previous, edited_source, ...)` returns a reviewable `IncrementalPlan` without provider calls; `extract_incremental(previous, edited_source, plan=plan, ...)` returns the new result and proposed changes. Async equivalents are available. Execution rechecks the captured plan against current source, configuration, contexts, checkpoints and permissions. Reused work retains original producer evidence while spans and canonical identities are rebuilt for the target generation.

Reuse requires verified unique structural mappings, unchanged consumed/context ranges and matching computation pins. Missing pins, ambiguous mappings, opaque extensions and deep cross-window dependencies conservatively require extraction. Pipeline-wide upstream fingerprints can invalidate all windows. Supersession/removal remains proposed; extraction does not change graph records or host review decisions. See the [eligibility and host integration details](docs/incremental.md) and offline [incremental example](examples/incremental_reprocessing.py).

## Metadata and lifecycle

`result.metadata` contains actual processing/context/candidate records. `written.metadata` contains graph mutation revisions, observed graph records and store mappings. Later operations return their own bundles; they never append to a terminal extraction. `MetadataBundle.authorized_dump(context=..., authorize=...)` checks every record and each protected typed reference/lineage neighbor before serialization. Reference checks use the `serialize_reference` action with a `LineageReference`. See [lifecycle.py](examples/lifecycle.py) and [generated schemas](../../schemas/entity_extract).


Shared `UserFeedback`, `RunIssue`, and `StoreKeyMap` names are identical aliases of
`chunk_embed.provenance` contracts. Canonical issues serialize as `_run_issue`;
shared observations use schema 1.2, and mixed bundles report their highest record
version. Source-to-extraction composition retains these observations, interactions,
and declared lineage edges. `LifecycleClient.record(record, provenance=...)` accepts
producer evidence for typed SDK targets, validates immutable supersession, and
checks `record_reference` permission for each protected neighbor before storage.
Each new observation retains its own independent execution.

Historical extraction 1.0 payloads remain readable without rewriting snapshots.
Use explicit `LegacyUserFeedback`, `LegacyRunIssue`, and `LegacyStoreKeyMap` names
for that historical shape. `legacy_projection(record)` is an explicit read
projection, never a storage migration; detailed shared references and occurrence
history remain on the canonical original. It rejects feedback ratings or mapping
receipts that 1.0 cannot represent truthfully. Automatic extraction issue and graph
materialization records currently retain their explicit legacy projections.
The catalog includes the 21 requested categories plus `_run_issue` and shared
`interaction`; `chunck_vector` remains an input-only alias.

`MemoryMetadataStore` provides local immutable revisions and compare-and-swap. `PostgresMetadataStore(engine=existing_engine, ...)` initializes only on explicit `initialize()`; apply the ordered metadata migrations [001](migrations/001_metadata.sql) and [002](migrations/002_indexed_lineage.sql) when managing schema changes outside the SDK. `LedgerMetadataStore` reuses the application's ledger and optional execution claim. Configure current authorization callbacks for protected use. Entitlement definitions are descriptive, not access grants. Lifecycle writes require explicit host authority; approval records bind exact target/digest and retain revocation history. No automatic promotion, retraining or ontology edits occur.

FalkorDB and Neo4j implement the graph protocol. `connect(..., backend="neo4j", auth=...)` selects Neo4j. Candidate writes validate original evidence again, reject partial extraction by default (`write(..., allow_partial=True)` is an explicit opt-in), and preserve candidate state. Every write accepts an exact checksummed `WritePlan` before dispatch. Configure `write_plan_store` and optional `write_coordinator` on the client, or pass `plan_store` / `coordinator` to `write`. The default memory plan store is process-local; use `PostgresWritePlanStore` or `LedgerWritePlanStore` and `require_durable_plan=True` for restart recovery. Explicit initialization installs [004_materialization.sql](migrations/004_materialization.sql). Larger results use bounded batches with pinned revisions; namespace reservations prevent cooperating writers from interleaving those revisions.

`recover_write` resumes by protected plan ID with a fresh client and current execution context. `reconcile_write` reads authoritative graph markers; `abandon_write` requires current host `graph_plan_abandon` authority, records observed receipts and releases that plan's reservation without rolling back graph data. Async variants are available. Reauthorization applies to resumed batches. Graph, metadata and plan commits remain separate; unknown acknowledgements are recovered from actual graph markers. See the [materialization contract](docs/materialization.md) and offline [fresh-client recovery example](examples/materialization.py). Memory receipts and coordination remain nondurable. Neo4j's extraction adapter deliberately does not implement the application's release/lease protocol; use the existing runtime graph adapter for publication.

The runtime accepts `KDOCS_EXTRACTION_CONFIG='{"strategy":"agentic_deep"}'` or `RuntimeAdapters(extraction=...)`. Consent, configured model admission, tenant fencing, ledger acceptance and publication reviews remain host-controlled. Multi-span support is carried through publication chunk links. No workbench changes are included.

## Evaluation and verification

`evaluate_sets` scores versioned exact labels. `EvaluationClient` accepts versioned custom scorers for extraction correctness, retrieved-evidence coverage and answer quality, recorded as separate evaluations. See [fixtures](tests/fixtures/gold.json). These fixtures verify bookkeeping and deterministic validation, not production LLM quality. Live provider quality must be measured on representative reviewed data.

`ExperimentRunner` compares explicit dataset/label revisions, pinned extraction variants, separate category scorers and declared thresholds. Run the offline [qualification example](examples/qualification.py) and read its [qualification contract](examples/QUALIFICATION.md). Its 36 fixture outcomes demonstrate bookkeeping; the report remains `qualified=false` and reports missing usage honestly. A host catalog may persist experiment pins; the memory catalog makes no durability claim.

For downstream retrieval, `ProjectionClient` exports evidence-preserving GraphRAG tables, restores exact candidate sets through a checked sidecar, checks staleness and builds authorized bounded entity neighborhoods. Read the [projection scope](docs/projections.md) and run [projections.py](examples/projections.py). The interchange reifies source claims and preserves qualifiers; it is a structural table export, not a complete GraphRAG index or an extraction-quality evaluation.

```sh
make test-unit
ENTITY_EXTRACT_INTEGRATION=1 PYTHONPATH=src:tests:packages/entity-extract/tests:packages/entity-extract/src:packages/chunk-embed/src:packages/document-parser/src:packages/monitoring-audit/src .venv/bin/pytest packages/entity-extract/tests/test_graph_backends.py -q
```

Run [pipeline.py](examples/pipeline.py) offline for parser → chunks → embeddings → extraction → graph with full lineage, or replace its deterministic fixture providers with your configured providers. Research and design rationale: [GraphRAG notes](../../docs/research/entity-extraction-graphrag.md), [ADR 0012](../../docs/adr/0012-independent-entity-extraction-and-metadata.md), [recovery boundaries](../../docs/adr/0013-source-bound-recovery-and-materialization.md).
