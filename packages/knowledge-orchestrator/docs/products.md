# Creating and verifying knowledge products

The optional `knowledge_orchestrator.products` module composes all seven SDKs behind two operations: `create_product` and `verify_product`. Its output is a portable, source-grounded candidate knowledge bundle. Processing, source capture, extraction and evaluation still use the independent SDK clients; the product module supplies the filesystem host composition and export contract. Core `knowledge_orchestrator` imports do not import the optional product integration.

## Installation and dependency ownership

Install `knowledge-orchestrator[product]` from your wheel directory or package index. The extra selects `knowledge-sources`, `knowledge-eval`, layout/PDF support, HTTP embedding/completion providers, and `python-dotenv`, in addition to the orchestrator's core processing dependencies. It adds no database, graph server, model framework, tokenizer, application server or eighth distribution.

For repository development run `uv sync --python 3.12 --group dev` at the repository root. The root has no `[project]` distribution: local package source mappings install the seven packages. `make build` creates independent wheels under each package's `dist/`.

## Minimal imported journey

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

## The public interface

### `KnowledgeProductConfig`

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

The `from_env` profile uses structured extraction with 6,000-character/24,000-byte windows, 180-second request timeouts, a 1,800-second extraction deadline, at most 768 calls, four concurrent windows, a 128,000-character/512,000-byte serialized request cap, two attempts, and at most two semantic repair rounds. It disables the legacy quote-grounding adapter and source-report review. Embeddings use two attempts and a 180-second deadline. These are per-operation bounds, not pricing estimates. See [structured extraction](../../entity-extract/docs/structured.md).

You may construct the model directly or validate a JSON mapping. Configuration is data: it never imports arbitrary plugins or chooses credentials from a serialized secret. To use a trusted OpenAI-compatible gateway, configure both providers explicitly and their matching credential-variable names. The factory uses direct embedding construction; it does not silently run model discovery.

### `create_product(source_dir, output, *, ...)`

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

## Processing and data flow

1. `SyncClient` registers the resolved filesystem root, performs one bounded inventory and captures immutable bytes with source/version identities. A scan with a continuation, uncertain capture or failures is rejected. This convenience path admits at most 1,000 inventory entries; partition larger sources or implement bounded scan/outbox scheduling with the standalone source SDK.
2. `builtin_registry` adapts explicitly constructed `ParserClient`, `ChunkingClient`, `EmbeddingClient`, and `ExtractionClient`. The workflow includes parse, chunk, embed, extract and structural evaluation steps. One recipe and no remediation wave keep the journey explicit; the recommended profile gives the outer workflow 1,024 provider attempts and a 2,400-second deadline.
3. `plan_update` previews work without provider calls. `execute_update` processes each captured source through the fenced orchestration state machine. Preparation and extraction consume the captured source and source-preserving canonical document, rather than reopening the upstream file or reparsing after extraction.
4. The builder reads selected outputs with `result_outputs`. Incomplete processing, capture, extraction, empty entities or empty claims prevent a completed product. Selection means a candidate was retained, not that a claim was approved.
5. `entity_extract.knowledge_evaluation.from_extraction` adapts the actual selected result into `knowledge-eval`. Reference integrity, source-span fidelity and processing coverage must each be fully assessed and score 1.0. Evaluation has its own run identity parented to the extraction producer.
6. `ProjectionClient` exports GraphRAG tables and their lossless sidecar. Original sources, SDK outputs, source events, update receipts, full protected captures, lineage, observations and audit events are written as relative product artifacts.
7. The assembled effective knowledge graph retains qualified claims and exact evidence. Full SHACL Core validation through pySHACL must conform to the bundled base plus configured domain shapes; the `schema/` artifacts and `schema_validation` receipt record the inputs and outcome. Failed validation retains diagnostics without acknowledgements or a success manifest.
8. After all documents export successfully, the builder records actual source-event acknowledgement receipts and installs the final manifest as the last success marker. Failed processing is not acknowledged. A failed evaluation can leave its report; a failed workflow retains protected diagnostic captures under `failed-runs/`.

The example's source/outbox and run state are process-local. Exported files preserve observed results and histories but do not establish a durable orchestration recovery service. Use the packages' PostgreSQL state/checkpoint stores and a durable artifact store when recovery across processes is required. No relational fallback or database connection is implicit here.

## PDF grounding and rejected candidates

This section describes the optional legacy grounding wrapper, enabled when `KnowledgeProductConfig.quote_grounding=True`. The current `from_env` structured profile disables it and uses the structured strategy's own source catalogs and field assessment. LLMs often fail to count exact Unicode character offsets or copy PDF line wrapping, so the wrapper uses `QuoteGroundingProvider(..., quote_catalog=True)`. The adapter constructs deterministic, bounded source excerpts from the admitted window and supplies them as an evidence catalog. The wire evidence schema asks the model for catalog IDs; the SDK restores original block IDs, character offsets and exact source quotes. Original source bytes are never changed.

The standalone adapter's default mode instead accepts quoted strings and aligns unique source occurrences after per-character Unicode NFKC/whitespace normalization. It rejects absent or ambiguous support. Both modes end at the same strict `ExtractionClient` validation. Label surfaces, literal values and copied qualifiers must occur in the retained original evidence. Formatting alignment can restore an original surface; it cannot invent or paraphrase a source value.

The product default `invalid_candidates='omit'` explicitly filters ungrounded proposals and claims depending on their rejected entities. Counts and identifiers are recorded in protected `grounding.alignment` captures. Choose `"raise"` for all-or-nothing model candidates, or `quote_grounding=False` for the provider's original exact-offset protocol. The core extraction SDK's default strict behavior is unchanged. Filtering affects recall: a structurally complete product does not assert that every possible entity or claim was extracted.

Raw provider HTTP captures retain the actual model response. The normalized SDK response contains aligned, retained candidates. This distinction makes transformations reviewable. Adapter revisions/options participate in provider identity and orchestration configuration pins. The adapter hides no additional model call or retry. OpenRouter's known structured billing fields are retained in raw captures and excluded from numeric usage mappings; real numeric token/cost measurements remain available.

## Bundle format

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

## Independent verification

`verify_product(bundle, source_dir=None)` performs no provider request. It reloads the final manifest, rejects escaping/symlink artifact paths and duplicates, checks the complete declared file inventory and hashes, and validates each document's SDK contracts. When a source directory is supplied it also requires every current original input key and byte hash to match the exported capture. A changed input therefore fails original-input comparison even if its historical exported source remains valid.

Verification checks source-event identities, parsed-to-chunk source consistency, SDK chunk conformance, vector cardinality/order/dimensions/finite numbers, strict entity/claim grounding, exact GraphRAG round trips, evaluation snapshot and producer identity, and a newly recomputed structural evaluation. It also verifies captured payload hashes and sizes, selected-output correspondence, staging/acknowledgement identities, and the presence of audit/monitoring evidence.

The return mapping includes document/artifact counts and per-document pages, chunks, vectors, dimensions, entities, claims, windows, requested models, provider attempts, reported usage and source hashes. A bounded lineage view can be truncated; its status is explicit. These checks establish correspondence and reproducible structural metrics. They do not prove factual truth, exhaustive extraction, scientific correctness, model neutrality, useful semantic retrieval, approval, or publication. Evaluate those separately using representative reviewed datasets and host policy.

Store verification reports outside the immutable product directory so they do not become undeclared extra files.

## Failures and operating guidance

- Missing configuration, model identities, credentials, or remote consent must be resolved before live processing. The input `.env` is not edited.
- Output reservations and nonempty destinations are explicit failures. Use a fresh directory for a new run; this convenience function is not an in-place resume API.
- Inspect failed workflow captures and evaluation reports through authorized local access. Console output intentionally avoids raw provider bodies and arbitrary exception messages.
- Partial extraction never masquerades as complete. Grounding omissions are proposal filtering, recorded separately from execution/window coverage.
- Native parser format support and installed extras determine accepted files. Governed subprocess bridges currently require a qualified capture protocol; the product uses native routes.
- Embedding dimensions/model identity must match downstream representation requirements. The bundle exports vectors but does not create a search index or serving service.
- PostgreSQL, graph writes, authorization, release publication, background scheduling and ongoing source withdrawal handling are explicit lower-level host integrations.

Run product acceptance tests with `python -m pytest -c pyproject.toml packages/knowledge-orchestrator/tests/test_products.py packages/knowledge-orchestrator/tests/test_product_example.py`. They cover offline/no-network execution, real HTTP provider wiring with mocked transports, configuration gates, failed processing without acknowledgements, corrupt and escaping artifacts, original-input completeness and concurrent output writers. The separate [live verification record](live-verification.md) records real runs against the supplied PDFs without committing credentials or product payloads.

## Semantic review and corrections

Use `ProductReview`, `apply_product_review` and `load_product_extractions` from
`knowledge_orchestrator.products` to export explicit source-bound corrections in a
new bundle while retaining immutable processing outputs. The [semantic review
guide](semantic-review.md) covers the decision schema, provenance, effective-view
loading, source contradictions, verification and qualification limits.

## Recommended structured profile

`KnowledgeProductConfig.from_env` enables layout parsing, geometric math scripts,
local image OCR and structured extraction. Install local Tesseract traineddata for
image OCR. Manually constructed configs retain compatibility defaults. See the
[structured guide](../../entity-extract/docs/structured.md) for field evidence,
bounded repairs, required reference gates and supported/unresolved views.

Set `semantic_reference` to a source-SHA256-keyed reference registry to require
annotated tuple/context recall before acknowledgement. A missing required fact
prevents the final manifest. The bundle records `passed_for_required_reference_scope`
when these checks pass; without a registry it records `model_assessed`. Neither
status is human or publication approval. Use `view="candidates"` or
`view="needs_review"` with `load_product_extractions` to inspect diagnostics.

The [automatic source-review guide](automatic-quality.md) documents the retained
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
unresolved for domain review. See [admission and evidence](../../entity-extract/docs/structured.md).
This improves precision by reducing automatic recall. A successful required-reference
gate covers only its declared cases; inspect unresolved candidates and perform an
independent source audit for broader completeness.

## Ontology and full Core schema validation

New local and live products enable this gate by default. Pass `product_schema=ProductSchema(...)` to `create_product`, or set `KnowledgeProductConfig.product_schema`. Explicit arguments take precedence over config. Domain terms require declared class/property bindings; schema resources are local and immutable. The [ontology/SHACL guide](../../entity-extract/docs/ontology.md) documents the complete API, qualified RDF representation, additive rules and report format. `verify_product` returns a `shacl` result: new products rerun the pinned engine against reconstructed bundled inputs; historical bundles report `not_performed`.
