# Chunking and embedding SDK guide

## Installation and module map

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

## Chunking inputs and outputs

`ChunkingClient(config=None, *, registry=None, embeddings=None, sink=None, monitor=None)` accepts `ChunkConfig` or a dictionary. `from_config` also loads a JSON or optional YAML path. `chunk(source, options=None, *, context=None, sink=None, policy=None)` accepts text, `ChunkDocument`, or a matching structured model/dictionary. It does not interpret strings as file paths or parse PDF bytes. Use `document_parser.ParserClient` for files and pass `parsed.to_chunk_document()`.

`ChunkDocument.from_text(text)` creates deterministic inline source/block/evidence IDs using exact UTF-8 text. `from_document(value)` preserves matching canonical fields: `document_id`, `generation_id`, `source`, `blocks`, `pages`, `tables`, `evidence`, `provenance`. Unknown outer fields from structured documents are filtered. Inputs without upstream capture history remain explicitly partial in provenance.

`ChunkingResult` carries `chunk_set`, `resolved_config`, `strategy_identity`, `fingerprint`, `provenance` and an excluded-from-serialization `source_document`. `chunk_set.chunks` contains `Chunk` contracts with IDs, source version, exact `text`, `spans`, evidence/block/policy references, parent/dependency links, `display_text`, `embedding_text`, `context_prefix`, and counts. `SourceSpan.start/end` are half-open Python string offsets into the referenced canonical block. Reconstruct `chunk.text` by concatenating these slices in order, as demonstrated in the README. Neither character positions nor evidence locators are byte offsets into an original file.

Generated contextual prefixes and embedding text are distinct from source text. `sentence_window` stores surrounding retrieval text/spans under `annotations["retrieval_window"]` with `embedded=False`; only the central sentence is the embedding unit. Keep these fields separate when calculating duplicated embedded content or showing citations. Parent/child retrieval expands using retained source links rather than inventing a larger source span.

## Chunk configuration and strategy selection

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

## Sync, async and document batches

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

## Embedding configuration and deliberate remote use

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

## Governance, caching and host adapters

`GovernancePolicy()` denies remote work. Allowlist defaults are empty (unrestricted after explicit consent), except purposes default to `document`, `query`, `discovery`. Optional restrictions cover models, providers, classifications, regions/processors, trusted contexts and durable audit. Regions/processors require a trusted gateway route attestation or host-enforced upstream routing; model metadata cannot attest to a processor. The OpenRouter adapter requests no provider fallback, required parameter support and denied data collection; host policy remains responsible for actual authorization.

A host `authorizer(**kwargs)` must return exactly `True` at admission, each attempt/retry, acceptance and cache reuse. It receives context, provider, model, purpose, phase, inputs and policy. Derive authority from a trusted session: caller-supplied tenant/actor labels are descriptive. `cache_scope` and `policy_revision` bind policy/cache scope. Constructors and methods can supply policy; keep host authority consistent across calls.

`MemoryEmbeddingCache(max_entries=1024)` is optional and process-local. Persistent cache adapters implement `get(key) -> CacheEntry | None` and `set(key, entry)`. Keys include representation, purpose, dimensions and scope/policy identity. Reuse needs a usable scope and known dimensions; it still reevaluates live authorization and records the original producer/new consumer. A hit does not repair missing upstream provenance. `client.operation(...)` returns `EmbeddingOperation` for host integrations that need `execute`/`aexecute`, current `authorize` or a `record_reuse` receipt for host-verified output. Reuse recording performs no destination write.

Injected providers implement `EmbeddingProvider`: sync/async `discover(*, timeout)` and `embed(texts, *, purpose, timeout)`. Return OpenAI-style indexed embedding response dictionaries. Providers perform one attempt; the client owns policy, retries, response validation and acceptance. Hosts own injected provider resources and their I/O timeout behavior. There is no `EmbeddingClient.close()` protocol.

## Provenance, persistence and composition

`ExecutionContext` separates ingestion/run/operation/attempt identities from tenant, actor, workspace, corpus and policy references. An embedding constructor context is a parent template: implicit calls create fresh child runs. A method-level explicit context is preserved; its caller owns the run lifecycle. Source versions, byte hashes, storage versions, chunk generations and embedding profiles are separate identities.

`ProvenanceBundle` holds immutable normalized records, events, causal edges, outputs, status, completeness, missing source IDs and durability. Exact section fingerprints include UTF-8 content and framed source ranges without normalization. Local inline inputs do not establish upstream inventory/scan completeness. Imported provenance combines conservatively: partial dominates unknown, which dominates complete. Conflicting identities/tenant scopes reject an entire import. `UserFeedback`, `Interaction`, `RunIssue`, `StoreKeyMap` and `attach_metadata` add observations, not approval or storage side effects.

The default bundle is `returned_only`. `MemoryAuditSink` is inspection storage without durability. `PostgresProvenanceSink(engine=host_engine, tenant_id=trusted_tenant, authorize=host_authorizer)` supports explicit `initialize()` and append-only transactional history. Construction performs no DDL. Enable durable requirements in embedding config/policy and pass the sink to operations. `AuditSession.checkpoint()` records intent before external work and acceptance afterward; sink failure blocks durable acceptance.

PostgreSQL identical IDs/payloads are retry-safe; conflicts abort the transaction and terminal runs cannot reopen. Persist producer runs first: imported cross-run events must already exist identically under the trusted tenant. Reads through `history`, `lineage`, `traverse` are bounded; source metadata/lineage access requires host authorization for returned neighbors. Opaque references do not grant source access. Raw bodies, vectors and credentials belong outside audit annotations.

`ChunkEmbeddingPipeline(chunking, embeddings, sink=...)` offers `process`/`aprocess`, keeps distinct stage operations under one outer run and finalizes after acceptance. Use it instead of separately closing multiple stages with a shared run ID. For files, see `DocumentPipeline` in the [parser guide](../../document-parser/docs/guide.md). `chunk_embed.exporters.to_openlineage` and `to_openlineage_events` return data without transmitting it. [Product integration](../../knowledge-orchestrator/docs/products.md) covers the complete SDK composition.

## Verification and troubleshooting

From the repository root:

```sh
python -m pytest -c pyproject.toml packages/chunk-embed/tests
python -m build --wheel --outdir dist/chunk-embed packages/chunk-embed
```

Install `build` separately for wheel creation; it is not in this package's `dev` extra. PostgreSQL tests use an explicitly configured disposable `KDOCS_TEST_POSTGRES_URL`. For an unavailable strategy, inspect registration and install its pinned extra. For governance denial, inspect current consent/authorizer before retrying. For dimensions/model mismatch, select a compatible representation rather than mixing vectors. For budget failures, reduce source chunks or batch sizes; increasing character limits does not increase provider token limits. For durable import failure, persist upstream history before importing. Package [examples](../examples/) and [schemas](../schemas/) are package-owned; schemas cover structure, while semantic validation and host authorization remain runtime requirements.
