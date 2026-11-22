# API, configuration and providers

Read the [guide](guide.md) for a runnable offline example and evidence semantics.
The root namespace exports `ExtractionClient`, `ExtractionPolicy`,
`ExtractionConfig`, `ExtractionResult`, `IncrementalPlan`, `IncrementalResult`,
`MetadataBundle`, `HTTPCompletionProvider`, `QuoteGroundingProvider` and
`ExtractionPipeline`. Other
contracts and adapters are explicitly imported from their owning submodules.

## Client methods and typed results

Construct `ExtractionClient(config=None, provider=..., policy=..., ...)` with an
`ExtractionConfig` or compatible mapping. Construction validates configuration;
it performs no model discovery, graph initialization or schema installation.
`inspect_capabilities()` reports available strategies/modes/backend names,
provider readiness and sizing conventions, without probing remote services.
Select `strategy="structured"` for the [atomic fact and automatic repair pipeline](structured.md); existing strategies retain their historical behavior.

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
Read [materialization](materialization.md) before relying on restart recovery or
multiple writers. Graph, metadata and plan commits are separate transactions.

## ExtractionConfig reference

`ExtractionConfig.from_file(path)` reads JSON, TOML or YAML (the `yaml` extra).
The file can contain fields directly or under an `extraction` object. For example
see [config.json](../examples/config.json). Unknown contract fields are rejected.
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

## Providers, consent and usage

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

## Extension seams and operations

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

Use [storage](storage.md) for explicit migration setup, [incremental](incremental.md)
for reuse limits, and [projections](projections.md) for checked evidence-preserving
interchange. Raw source, model payloads and protected plans belong in authorized
artifact storage; operational telemetry is not a second source-content store.
