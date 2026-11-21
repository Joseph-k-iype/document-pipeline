# chunk-embed

An independently installable Python SDK for exact-source chunking and governed remote embeddings. Native chunking requires only Pydantic. HTTP providers, PostgreSQL, YAML and qualified library planners are optional. Importing the core package does not initialize the document parser, a database, a model or a tokenizer.

Python 3.11 or later is required. From this repository:

```sh
cd packages/chunk-embed
python -m pip install '.[http,postgres,yaml]'
```

For native chunking alone, install `.` without extras. To build and install a wheel from the repository root:

```sh
python -m pip install build
python -m build --wheel --outdir dist/chunk-embed packages/chunk-embed
python -m pip install 'dist/chunk-embed/chunk_embed-0.1.0-py3-none-any.whl[http,postgres,yaml]'
```

These commands install a local package; they do not publish it. HTTP embeddings use native HTTPX requests to OpenRouter or a LiteLLM/OpenAI-compatible gateway, without importing the LiteLLM SDK.

## Native chunking

```python
from chunk_embed import ChunkConfig, ChunkingClient, ExecutionContext

client = ChunkingClient(
    ChunkConfig(
        strategy="recursive",
        target_chars=800,
        max_chars=1200,
        max_bytes=4800,
    )
)
result = client.chunk(
    "Invoices are retained for seven years. Legal holds suspend deletion.",
    context=ExecutionContext(actor_id="local-example"),
)
print(result.provenance.context.run_id, len(result.chunk_set.chunks))
for chunk in result.chunk_set.chunks:
    print(chunk.chunk_id, chunk.text, chunk.spans)
```

Use `await client.achunk(...)` inside an event loop. `iter_chunk(...)` and `aiter_chunk(...)` yield indexed `BatchResult` values, including per-item errors and available provenance. `ChunkDocument.from_text(...)` creates inline text references; `ChunkDocument.from_document(...)` accepts a matching structured document or its dictionary representation. A structured input can preserve canonical blocks, tables, evidence, section paths and policy references without reparsing them.

`inspect_capabilities()` returns the backend strategy catalog. Native choices include `hybrid`, `structural`, `by_title`, `by_page`, `sentence`, `recursive`, `clause`, `parent_child`, `table`, `sliding_window`, `fixed_character` and `sentence_window`. Page/table strategies need the corresponding structured input. `semantic` requires an explicitly supplied, governed embedding client and consumes real embedding requests to choose boundaries.

Sizes are Unicode characters and UTF-8 bytes, never local token counts. There is no tokenizer execution, silent truncation or conversion of these budgets into a guaranteed provider context limit. A provider may reject an input that fits local budgets. Source `text` and `spans` remain distinct from generated `embedding_text`/`context_prefix`. Sentence-window retrieval context is retained separately in annotations with `embedded=False`; the central sentence is the embedding unit. Sentence boundaries use punctuation heuristics.

Qualified optional planners require both the selected extra and explicit registration:

```python
from chunk_embed.library import register_library_chunkers
from chunk_embed.strategies import ChunkerRegistry

registry = ChunkerRegistry()
register_library_chunkers(registry, ["langchain_recursive"])
client = ChunkingClient({"strategy": "langchain_recursive"}, registry=registry)
```

The `langchain` and `chonkie` extras pin audited versions. Only `langchain_recursive` and `chonkie_fast` configurations are qualified; installing a framework does not qualify all its chunkers. The SDK validates source ranges and applies its own hard budgets. See the [library audit](../../docs/research/2026-11-20-chunking-adapters.md).

## Remote embeddings: explicit consent and discovery

The default `GovernancePolicy()` denies remote processing. Creating an `EmbeddingClient` directly performs no discovery request; the `from_config` and `afrom_config` factories automatically perform advisory model discovery. They do not embed a dummy input. Factory discovery, every real attempt/retry, response acceptance and cache reuse pass through policy checks. A host `authorizer` can reevaluate current permissions at each phase; a tenant label supplied in input is not authorization.

This asynchronous example sends the shown text and may incur provider charges. Credentials come from an existing environment variable, never a committed config value:

```python
from chunk_embed import EmbeddingClient, EmbeddingConfig, GovernancePolicy


async def openrouter_example():
    config = EmbeddingConfig(
        provider="openrouter",
        model="openai/text-embedding-3-small",
        api_key_env="OPENROUTER_API_KEY",
        batch_size=8,
        concurrency=2,
        deadline_seconds=60,
    )
    policy = GovernancePolicy(
        remote_processing_consent=True,
        allowed_providers=("openrouter",),
        allowed_models=(config.model,),
    )
    client = await EmbeddingClient.afrom_config(config, policy=policy)
    documents = await client.aembed_documents(["Invoices are retained for seven years."])
    query = await client.aembed_query("How long are invoices retained?")
    return documents, query
```

For a LiteLLM or other compatible gateway, change the config and allow-list:

```python
config = EmbeddingConfig(
    provider="gateway",
    base_url="https://gateway.example/v1",
    model="team-embedding-deployment",
    api_key_env="EMBEDDING_GATEWAY_API_KEY",
    batch_size=8,
    max_attempts=1,
)
policy = GovernancePolicy(
    remote_processing_consent=True, allowed_providers=("gateway",), allowed_models=(config.model,)
)
# In an async function:
# client = await EmbeddingClient.afrom_config(config, policy=policy)
```

OpenRouter discovery uses `/embeddings/models`; gateway discovery uses `/models`. Embedding calls use `/embeddings`. Discovery metadata does not substitute a different model or silently set dimensions. If discovery is unavailable, a configured dimension permits the documented advisory fallback; otherwise factory initialization fails. With unknown dimensions, the first accepted real operation pins vector size; malformed, non-finite, zero or inconsistent vectors fail validation. Set `dimensions` or `input_type_mapping` only when the selected model supports them. `supported_parameters` can enforce the configured parameter contract.

Document and query purposes remain distinct. A model may require purpose-specific `input_type_mapping`; consult its contract. An `EmbeddingProfile` records the requested/reported model, dimensions, endpoint, purpose, transforms and revision status. Missing revisions stay `unknown`; a requested revision is `requested_unverified` unless independently attested. A model string, discovery result or response alias does not prove an immutable model revision.

Custom embedding providers must implement cancellable asynchronous `aembed(...)` and, when discovery is used, `adiscover(...)`. The synchronous client facade also uses that async I/O path so cancellation can enforce the total operation deadline; a blocking-only provider is insufficient. Provider implementations must cooperate with cancellation and avoid blocking the event loop. This contract bounds the local operation; a timeout after disclosure can leave the remote outcome unknown.

OpenRouter requests include restrictive routing parameters (`require_parameters=True`, `allow_fallbacks=False`, `data_collection='deny'`). These request controls are not proof of actual region/processor routing. Region or processor restrictions require a trusted gateway attestation or host enforcement. Gateway requests do not inject OpenRouter-specific routing fields. Retry/deadline behavior is bounded, and policy is checked again before every attempt. No model fallback is selected by the SDK.

JSON, TOML and optional YAML embedding config files are accepted by `EmbeddingConfig.from_file(...)`. For example:

```json
{
  "embedding": {
    "provider": "openrouter",
    "model": "openai/text-embedding-3-small",
    "api_key_env": "OPENROUTER_API_KEY",
    "batch_size": 8,
    "concurrency": 2,
    "deadline_seconds": 60
  }
}
```

The optional memory embedding cache requires an explicit policy `cache_scope`; a claimed tenant ID alone does not enable reuse. Cache keys bind endpoint, model/revision, purpose, dimensions, transforms, exact text digest and scope. Cache receipts retain producer/consumer lineage. Unknown model revisions remain an application invalidation concern; they are not upgraded into immutable revision guarantees.

## Public governed embedding operations

The [offline host-integration fixture](../../examples/governed_embedding_operation.py)
demonstrates this contract using synthetic vectors and no network calls.

Use `EmbeddingClient.operation(...)` when integrating a host's live processing
policy, source associations and audit sink. Construction performs no network I/O.
An operation snapshots its ordered inputs and returns an `EmbeddingResult` with
vectors, input mappings, representation identity and provenance together.

```python
from chunk_embed import EmbeddingInput, ExecutionContext, GovernancePolicy


# `client` is an explicitly configured EmbeddingClient. The host obtains these
# values from its authenticated session and current source policy, not input tags.
def host_operation(client, trusted_context, current_authorizer, audit_sink):
    return client.operation(
        [EmbeddingInput("Original source.", source_version_id="source-v1", chunk_id="chunk-1")],
        purpose="document",  # A query operation requires exactly one input.
        context=trusted_context,
        host_policy=GovernancePolicy(
            remote_processing_consent=True,
            allowed_models=(client.config.model,),
            authorizer=current_authorizer,
            cache_scope="host-selected-policy-scope",
        ),
        sink=audit_sink,
    )


# Inside an async function:
# result = await host_operation(client, context, authorize, sink).aexecute()
# envelope = result.as_envelope()  # JSON-ready; excludes credentials.
# Synchronous hosts use operation.execute().
```

The SDK resolves host policy internally. Explicit SDK restrictions, including
denial, remain in force alongside host restrictions. Trusted host classification
is checked against SDK classification restrictions; a configured label cannot
relabel the host's source. When the client was created
without a policy, explicit host consent can authorize the operation. Host and SDK
authorizers receive the actual query/document inputs at admission, each attempt,
response checks and acceptance. A host policy is application authority; accepting
one from untrusted request metadata is not authorization.

An operation's `authorize()` rechecks policy before a protected host receipt lookup;
`authorize(phase="accept")` rechecks before acceptance. Neither creates a lasting
authorization grant. The host verifies its trusted tenant, exact input/producer
identity, immutable artifact digest, vector cardinality and pinned representation.
After that verification, a **new** operation can call
`record_reuse(accepted_id, producer_provenance=original_bundle)` to persist and return
current-consumer provenance without a provider call. This method does not read or
validate arbitrary vector artifacts. It preserves original producer evidence and
records current ordered input links. Missing historical proof remains partial.
Each execution/reuse activity needs its own operation/context; reuse of a terminal
run cannot reopen it.

`client.pin_dimensions(expected)` atomically requires a dimension from a trusted,
already identified release. It is idempotent for the same positive integer and
rejects conflicting dimensions without discovery or synthetic probes. New remote
results continue to pin only after SDK acceptance. The host must also verify the
release's model, endpoint and representation before indexing.

In `knowledge_docs`, the SDK result is transported explicitly with the accepted
receipt and separate current-consumer versus original-producer provenance. The
runtime retains artifact verification, claim fencing and the existing ledger
acceptance transaction. SDK vector memoization, runtime accepted batches and
release receipts remain distinct. Existing embedding methods and legacy vector
DTO serialization are preserved; legacy combined providers can omit SDK history,
which remains explicitly unavailable. Their retry-admission bridge is retained.

## Execution and upstream metadata

An execution **run** groups processing work. An **operation** identifies a stage within a run; an **attempt** identifies a concrete execution attempt. A **RunItem** maps one input through processing and outputs. An **AuditEvent** is an immutable occurrence such as intent, acceptance or failure. One item can cause several service attempts/events. Execution IDs default to UUIDs and do not derive from content hashes. Parent/reprocessing references preserve history rather than overwriting a previous run.

The nine normalized records are:

| Record | Meaning |
| --- | --- |
| `DataSource` | Upstream system, namespace, ownership, classification, policy and config references. |
| `SourceObject` | Logical upstream object plus explicit version/revision and source times. |
| `IngestEvent` | Observation/ingestion occurrence, deduplication key and checkpoint reference. |
| `StagedObject` | Captured artifact reference/hash, size/media/storage version and verification evidence. |
| `DocumentScan` | Document inspection readiness, encryption, findings and completeness; **not malware scanning**. |
| `ReconciliationRun` | Source inventory or processing-state comparison, findings and proposed actions. |
| `RunItem` | Ordered input-to-output mapping, states and attempt references. |
| `ExternalServiceCall` | Real service intent/receipt references, model/route, digests, timing and reported usage. |
| `SectionFingerprint` | Exact source-slice digest and a separate source-version-bound digest. |

This complete construction example demonstrates shapes. It performs no upload, scanner or provider request. In production populate upstream facts from actual source observations; the SDK does not invent them from inline text. The service record below is only an intent, with no usage or completion claim:

```python
import hashlib
from datetime import UTC, datetime
from chunk_embed import (
    DataSource,
    DocumentScan,
    ExecutionContext,
    ExternalServiceCall,
    IngestEvent,
    ProvenanceBundle,
    ReconciliationRun,
    RunItem,
    SourceObject,
    StagedObject,
    section_fingerprint,
)

text = "Invoices are retained for seven years."
sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
now = datetime.now(UTC)
context = ExecutionContext(tenant_id="tenant-from-host-session", actor_id="ingest-worker")
source = DataSource(
    id="source:records",
    kind="object_store",
    namespace="records",
    owner_ref="team:finance",
    classification="internal",
    policy_refs=("policy:retention",),
    config_revision="3",
)
obj = SourceObject(
    id="object:invoice:v3",
    source_id=source.id,
    logical_object_id="object:invoice",
    version="v3",
    source_object_version_id="object:invoice:v3",
    upstream_revision="revision-3",
    source_modified_at=now,
    content_sha256=sha,
)
ingest = IngestEvent(
    source_object_id=obj.id,
    source_id=source.id,
    ingestion_id=context.ingestion_id,
    dedup_key="invoice:v3",
    checkpoint_ref="checkpoint:17",
    source_at=now,
    observed_at=now,
)
staged = StagedObject(
    source_object_id=obj.id,
    staging_ref="artifact:invoice-v3",
    artifact_sha256=sha,
    size_bytes=len(text.encode("utf-8")),
    media_type="text/plain",
    storage_version="storage-v1",
    capture_operation_id=context.operation_id,
).verify(sha)
staged.require_verified()
scan = DocumentScan(
    source_object_id=obj.id,
    staged_object_id=staged.id,
    staged_sha256=sha,
    status="inspected",
    encrypted=False,
    readiness="ready",
    completeness="complete",
    inspector="host-text-inspector",
    inspector_version="1",
    started_at=now,
    completed_at=now,
)
reconciliation = ReconciliationRun(
    kind="source_inventory",
    source_id=source.id,
    inventory_complete=False,
    observed_ids=(obj.id,),
    checkpoint_ref="checkpoint:17",
    counts={"observed": 1},
)
item = RunItem(
    run_id=context.run_id,
    item_id=obj.id,
    ordinal=0,
    source_object_id=obj.id,
    staged_object_id=staged.id,
    status="pending",
)
intent = ExternalServiceCall(
    operation_id=context.operation_id,
    run_id=context.run_id,
    service="host-selected-provider",
    action="embed",
    status="intent",
    run_item_ids=(item.id,),
    input_ids=(obj.id,),
)
fingerprint = section_fingerprint(
    obj.source_object_version_id, [("block:invoice", 0, len(text), text)]
)
bundle = ProvenanceBundle(
    context=context,
    records=(
        source,
        obj,
        ingest,
        staged,
        scan,
        reconciliation,
        item,
        intent,
        fingerprint,
    ),
)
assert bundle.completeness == "unknown"
```

`verify(...)` accepts the actual digest that the host computes from captured bytes; it does not read or hash a storage location for you. A mismatch stays representable as evidence (`verification_status='mismatch'`, `verified=False`); `require_verified()` blocks use, and embedding admission rejects imported mismatched staged evidence. Incomplete source inventories cannot assert deletions. A processing-state reconciliation is not evidence of upstream deletion.

`section_fingerprint` hashes exact UTF-8 text and block/range boundaries without whitespace or Unicode normalization. `content_sha256` is separate from `source_bound_sha256`, which additionally binds the source-version ID. The deterministic fingerprint record carries no execution timestamp or source text. Actual computation timing belongs in audit events. Catalog, staging and scan completeness are not inferred from an inline input; missing upstream evidence remains `unknown` or explicit partial evidence.

## Audit persistence and trusted reads

Every operation returns a typed `ProvenanceBundle`, including normalized records, causal edges, events, context, outputs, completeness and durability. SDK errors retain collected provenance when available. By default this is `returned_only`, not an operational history database. `MemoryAuditSink` is process-local and non-durable. `AuditSession.checkpoint()` explicitly persists intent before a side effect or acceptance afterward. Sink failure attaches partial audit evidence and prevents durable acceptance from being claimed.

`AuditSession.import_provenance(*bundles)` is the shared atomic import for parsing,
chunking, embedding, semantic processing and host materialization receipts. It
validates every bundle before replacing the consumer's evidence: identical record
and event identities are reusable, while conflicting identities or tenant scopes
reject the entire import. It preserves original producer events and the consumer's
context, run status, outputs and durability. Import performs no persistence or
source authorization; durable sinks still verify imported historical events.

Completeness combines conservatively: `partial` dominates `unknown`, which
dominates `complete`; known missing-source IDs also make the result `partial`.
Missing IDs are retained in encounter order without duplicates. A later complete
bundle cannot repair an earlier gap, and an unknown consumer remains unknown
after importing only complete evidence. Explicit reconciliation is separate;
there is no implicit repair or completeness override in the import interface.

PostgreSQL is optional, append-only and tenant bound. Construction performs no DDL; initialization is an explicit additive versioned schema step:

```python
import os
from chunk_embed import ExecutionContext, PostgresProvenanceSink
from chunk_embed.audit import AuditSession

# Values must come from authenticated host authority, not request metadata.
trusted_tenant = "tenant-from-authenticated-host-session"
readable_sources = frozenset({"source:records"})
sink = PostgresProvenanceSink(
    db_url=os.environ["CHUNK_EMBED_AUDIT_DATABASE_URL"],
    tenant_id=trusted_tenant,
    authorize=lambda tenant, action, subject: (
        tenant == trusted_tenant
        and action == "read_source_metadata"
        and subject in readable_sources
    ),
)
sink.initialize()  # Run as an explicit deployment/migration action.
session = AuditSession(ExecutionContext(tenant_id=trusted_tenant), sink=sink, require_durable=True)
session.event("host.operation.intent", subject_id="source:records")
session.checkpoint()
accepted = session.finish()
assert accepted.durability == "persisted"
events = sink.history(run_id=accepted.context.run_id, limit=100)
lineage = sink.lineage("source:records", include_source_metadata=True, limit=100)
```

Every storage/read query uses the sink's trusted tenant. Protected lineage checks host authorization for each returned record, including neighbors; denied neighbors expose only an ID/type summary. History and lineage support bounded pagination. Records/events use immutable canonical payload digests: an identical stable ID is retry-safe, a conflicting payload aborts the entire transaction. Terminal runs cannot reopen. New operations/attempts can extend a nonterminal run while its tenant/ingestion/actor identity remains stable.

Imported historical events retain their original run IDs. PostgreSQL accepts such cross-run events only when the identical event was already persisted under the current trusted tenant; a caller's claimed upstream run is insufficient. Persist the upstream run first when composing separately executed chunking and embedding. An unpersisted foreign-run bundle cannot be promoted into trusted durable history by import alone. Source records, IDs and provenance do not grant access to underlying content.

PostgreSQL is required for relational persistence and its tests. Set `KDOCS_TEST_POSTGRES_URL` to a disposable test database; isolated test schemas exercise actual transactions, locking and concurrency. No embedded database fallback is supported. Audit records contain structured digests, IDs and bounded annotations rather than raw source text, vectors, request/response bodies or credentials. Common payload/credential keys and credential forms are rejected; applications must still keep sensitive free-form values out of annotations and use opaque host-controlled references. OpenLineage export through `chunk_embed.exporters.to_openlineage(...)` is pure data mapping, with no external transmission.

## Same-run pipeline

```python
from chunk_embed import ChunkEmbeddingPipeline, ChunkingClient, ExecutionContext

# embeddings is a consented EmbeddingClient, created as above.
pipeline = ChunkEmbeddingPipeline(ChunkingClient({"strategy": "recursive"}), embeddings)
# In an async function:
# result = await pipeline.aprocess(text, context=ExecutionContext())
```

The pipeline gives chunking and embedding distinct operation IDs under one run, links chunks to embeddings, and closes the outer run only after final acceptance. With a sink, its internal stage wrapper keeps the outer run's chunking and final-embedding stages at run status `running`; independently executed semantic child runs still finish terminally. The final combined bundle persists the outer terminal state. Do not implement a pipeline by independently finishing several stages under one PostgreSQL run ID without that wrapper.

An embedding client's constructor `context` is a parent template: implicit discovery and embedding calls create fresh child runs while retaining ingestion and trusted host references. An explicit method-level `context` is preserved, including its run ID; the caller owns that run's lifecycle. For a tenant-bound durable factory, supply a trusted tenant-bound constructor context so discovery and later implicit calls use separate audited child runs. Pass the sink to the pipeline and enable `require_durable_audit` in the embedding config or policy as appropriate. Use the host's live authorizer for consent and source authorization; the context's tenant/actor strings describe execution, not authority.

## Runtime result envelopes and release profiles

When an embedding client is injected into the runtime, explicit SDK consent and trusted runtime consent must both permit processing. The adapter preserves the client's model/provider/purpose, classification, routing, durable-audit and live-authorizer restrictions. A default client without an explicit policy uses runtime consent. Runtime cache reads and release-batch reuse reevaluate these restrictions against the current trusted identity and chunk references. Cache identities include SDK policy and host policy/workspace/corpus scope; caller-supplied context cannot replace that trusted scope.

The `knowledge_docs` runtime keeps its legacy projections and persists full immutable SDK envelopes alongside them. Document metadata's `chunk_envelope_artifact` references the versioned `ChunkingResult` envelope, including resolved chunk config, strategy identity, fingerprint and provenance. `AcceptedOutput.envelope_artifact` optionally references the embedding envelope containing `schema_version`, credential-free `resolved_config`, `representation_fingerprint`, profile, vectors, item mappings and provenance. These result artifacts are distinct from content-free audit records. Retrieve them through the host's existing tenant/source authorization; an artifact reference does not grant content access.

Release construction pins the embedding model, dimensions and available representation profile. The runtime compares that profile before release embedding and query embedding, rejecting incompatible configured providers/endpoints, models, requested revisions, input-type mappings or transforms rather than silently mixing representations. Missing actual model revisions remain unknown; profile pinning does not turn a requested revision into provider attestation.

## Runnable example, evaluation and schemas

From the repository root, with the package installed or the shown source path:

```sh
PYTHONPATH=packages/chunk-embed/src python examples/chunk_embedding_sdk.py
PYTHONPATH=packages/chunk-embed/src python benchmarks/chunk_embedding.py --repeats 3 --k 3
PYTHONPATH=packages/chunk-embed/src python scripts/export_chunk_embed_schemas.py
```

The example defaults to offline chunking and prints a run ID and chunk count. Remote mode is explicit and may be paid:

```sh
PYTHONPATH=packages/chunk-embed/src python examples/chunk_embedding_sdk.py --remote \
  --api-key-env OPENROUTER_API_KEY
# Gateway alternative: --remote --provider gateway --base-url https://gateway.example/v1 \
#   --model team-embedding-deployment --api-key-env EMBEDDING_GATEWAY_API_KEY
```

The benchmark's default is a **curated-keyword substring lexical baseline**, not semantic quality. It reports exact source-span evidence Recall@k, MRR, duplicate-character overhead, deterministic fixture/config identities, installed versions and repeated wall-clock samples. Optional `--remote --embedding-config path/to/config.json` performs real discovery plus document/query embeddings and cosine retrieval; it is still a small authored fixture, not model qualification. There are no invented provider usage values or computed token counts. Sentence-window expansion text is not counted as embedded source duplication.

Generated [JSON schemas](../../schemas/chunk_embed) cover chunk inputs/config/results, embedding dataclasses and shared provenance records, context, events, edges and bundle. Schemas describe structural shapes; dataclass runtime validation, Pydantic cross-field checks, authorization and `Any`/`object` fields impose limits that a JSON schema alone cannot establish. See the [implementation assessment](../../docs/research/2026-11-20-chunk-embedding-sdk.md) and [architecture decision](../../docs/adr/0008-independent-chunk-embedding-sdk.md).

## Feedback, turns, issues and storage mappings

`UserFeedback`, `Interaction`, `RunIssue` and `StoreKeyMap` are immutable schema-1.2
observations shared with `document-parser`. Existing `DocumentSection` stays at
1.1. `AuditSession.record_related(*records)` atomically validates references and
relationships during processing; `attach_metadata(bundle, *records)` appends host
observations in a fresh consumer run while retaining producer history and source
gaps. The SDK records processing issues and immutable retry/fallback recovery;
hosts explicitly supply feedback, turns and storage mappings. Nothing here saves
conversation memory, approves evidence or performs a host storage write.

See [contracts and attachment examples](../../docs/related-metadata.md), the
[runnable offline example](../../examples/related_metadata.py) and
[ADR 0011](../../docs/adr/0011-related-metadata-observations.md).
