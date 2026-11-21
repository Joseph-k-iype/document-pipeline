# Independent chunking and embedding SDK — implementation assessment

Date: 2026-11-20. Scope: the local `packages/chunk-embed` implementation and its source-span evaluation fixture. This document records the implementation decisions and their limits; no external model quality or provider compliance is inferred from local tests.

## Outcome and boundary

`chunk-embed` is independently installable with Pydantic as its only core dependency. It owns exact-source chunk boundaries and processing provenance; document parsing, storage/search products and orchestration remain host concerns. The legacy `knowledge_docs` package can consume the SDK without requiring SDK users to install the parser/runtime. Qualified framework planners remain optional and explicit. The existing [chunker library audit](2026-11-20-chunking-adapters.md) describes the exact approved versions/configurations and the literal prohibition on tokenizer execution, including word/character tokenizer objects.

Native sizes are characters and UTF-8 bytes. They are reproducible local budgets, not model token counts or a guarantee that a provider accepts the input. Semantic boundary placement is an optional embedding-consuming strategy; fixed, sentence, recursive, structural and window strategies remain usable offline. Sentence windows retain surrounding source context separately from the central embedded sentence. Ordinary paragraph/section/table preservation does not itself establish better retrieval quality.

The primary research references supplied with the design were the [NAACL 2025 Findings paper](https://aclanthology.org/2025.findings-naacl.114/) and [arXiv:2409.04701](https://arxiv.org/abs/2409.04701). The implementation decision is to measure exact evidence retrieval for the target task instead of treating a chunking family name as an accuracy guarantee. The local benchmark does not reproduce either study, transfer their results, or claim a literature ranking of strategies.

## Remote API contract and uncertainty

The HTTP adapter sends text strings to OpenRouter `/embeddings` and obtains advisory model metadata from `/embeddings/models`. The upstream references are the [embedding request contract](https://openrouter.ai/docs/api/api-reference/embeddings/submit-an-embedding-request) and [embedding model listing](https://openrouter.ai/docs/api/api-reference/embeddings/list-all-embeddings-models). A LiteLLM/OpenAI-compatible gateway uses its configured API root with `/models` and `/embeddings`; [LiteLLM's embedding documentation](https://docs.litellm.ai/docs/embedding/supported_embedding) and [OpenRouter provider documentation](https://docs.litellm.ai/docs/providers/openrouter) are integration references. The SDK uses native HTTP, not the LiteLLM SDK or a local model stack.

Direct client construction does not perform HTTP discovery. The config factories do discovery automatically and never send a synthetic probe text. The implementation treats metadata as advisory: it keeps the exact requested model and pins unknown dimensions only from an accepted real operation. A response can omit revision information. Profiles therefore retain `unknown` or `requested_unverified` revision status, separating a requested model/revision from provider evidence. Cache reuse does not manufacture revision certainty.

Document/query purposes can map to different `input_type` values when the model supports them. Request sizes, batches, concurrency, retries and end-to-end deadlines are bounded. Vector indices/order, numeric finiteness, nonzero norms, dimensions and model responses are validated before acceptance. Invalid results do not pin the accepted representation. No automatic model fallback, implicit truncation or tokenizer-based sizing is introduced.

Remote processing is denied unless explicit consent policy permits it. Live host checks occur at admission, each attempt/retry, after response, acceptance and cache reuse. Provider routing controls are request instructions, not attestation of actual downstream region or processor. Restricted routing requires trusted gateway/host enforcement. Real model evaluation remains explicit opt-in and may incur charges; no key or paid call is required for the default example or benchmark.

## Evidence and execution model

[W3C PROV-DM](https://www.w3.org/TR/prov-dm/) and [OpenLineage's object model](https://openlineage.io/docs/spec/object-model/) provide conceptual references for distinguishing things, activities and execution lineage. The local schema is a versioned SDK contract, not a claim of complete PROV serialization or an external OpenLineage deployment. The optional OpenLineage exporter is a pure mapping with a valid run UUID and an original-ID facet; transport and access policy stay with the host.

The normalized records cover nine distinct facts:

| Record | Evidence boundary |
| --- | --- |
| `DataSource` | Upstream system/config/ownership/policy references, supplied by the host. |
| `SourceObject` | Logical object plus immutable version identity and observed upstream revision/times. |
| `IngestEvent` | Ingestion observation, deduplication and checkpoint references. |
| `StagedObject` | Artifact capture and expected/actual hash verification, including mismatch evidence. |
| `DocumentScan` | Document readiness/inspection findings; no malware verdict. |
| `ReconciliationRun` | Inventory or processing-state comparison; incomplete inventory cannot assert deletion. |
| `RunItem` | Per-input states, ordinal, attempt and output mapping within a run. |
| `ExternalServiceCall` | Actual request intent/receipt IDs, routing/model references, timing, bytes and reported usage. |
| `SectionFingerprint` | Exact source text plus boundaries; separate source-version-bound content identity. |

Execution context provides independent ingestion/run/operation/attempt identifiers, parent/reprocessing links, trace/span references and host/actor/policy metadata. Execution IDs are not content digests. `AuditEvent` records occurrences and causal edges; it is not interchangeable with `RunItem` or a service receipt. Normalized metadata is frozen and versioned, timestamps are UTC, and extension values are bounded. Missing upstream history stays unknown rather than being inferred from a raw string. Staged mismatches remain auditable and must block downstream processing.

The section fingerprint hashes exact UTF-8 source slices and explicit block/range framing with no Unicode/whitespace normalization. Its source-bound digest additionally binds source version identity. Deterministic fingerprint metadata has no execution timestamp, allowing reuse across separately audited runs without immutable-record conflicts. Computation time belongs to events.

## Durable audit and authority

Returned provenance is useful evidence but is not durable storage. Bundles report `returned_only`, `persisted` or `partial`; memory sinks are non-durable. PostgreSQL initializes only through an explicit versioned migration action. A bundle append transaction covers typed records, events, edges, a manifest and run state. Stable event/record IDs are idempotent only for identical canonical payload digests; conflicts roll back the transaction. Terminal runs cannot reopen, while a nonterminal run can gain new stage operations/attempts without changing its stable tenant/ingestion/actor identity.

The PostgreSQL sink uses a host-authenticated tenant, independent of claimed provenance. Protected lineage authorizes every record returned, including adjacent nodes, and redacts denied neighbors to ID/type summaries. Cross-run historical events may be reused only when their identical payloads were already persisted under the current trusted tenant. Unknown/tampered/cross-tenant events cannot acquire authority merely by being placed in a consumer bundle. SQLite is a transaction-test backend only and never advertises durable production storage.

The composed pipeline uses one run with distinct stage operations. Its stage sink keeps the run nonterminal until combined chunk/vector lineage is accepted. Separately finishing two independent stages under the same terminal run would violate storage invariants. Source records or policy labels never substitute for host authorization to read content.

Audit records store references, digests and bounded structured metadata rather than raw source text, vectors, credentials or request/response bodies. Validation rejects common payload/credential forms, but it is not a universal secret detector: callers must supply opaque references and avoid sensitive free-form extension values. A failed persistence attempt preserves available provenance and prevents a false durable-success claim. Per-attempt durable intent requires a configured durable sink and explicit checkpoints, in addition to consent.

## Reproducible local evaluation

`benchmarks/chunk_embedding.py` contains an authored six-question records-policy fixture with exact Unicode source-span labels. Defaults compare five deterministic native strategies with a curated-keyword substring lexical ranker. This is explicitly a lexical baseline, **not semantic quality**. There is no tokenizer and no external model call in that mode.

For each query, a relevant chunk must fully cover the labeled answer span through its original source spans. Evidence Recall@k is the fraction of labeled query evidence spans covered by at least one top-k chunk; overlap copies do not increase its denominator. MRR is the mean inverse rank of the first such chunk, or zero if none exists. Duplicate-character overhead is `(emitted source characters - union of covered source characters) / union of covered source characters`, computed per original block. Generated prefixes and separately retained sentence-window context are not source duplication in this metric.

The CLI records fixture revision, resolved configs, strategy identities, fingerprints, installed Python/SDK/Pydantic/HTTPX versions, repeated chunking timing samples and aggregate timings. Timings are measured wall-clock values, not promises of deterministic runtime. `--remote --embedding-config FILE` switches ranking to actual document/query embeddings and cosine similarity, reports the accepted model/dimension profile and measured remote time, and may be paid. Provider usage is never invented, and the benchmark computes no token counts. The tiny, easy fixture can yield perfect lexical scores; that is a smoke result, not evidence of production retrieval performance.

The [SDK README](../../packages/chunk-embed/README.md) gives the exact install/config/example commands. The schema exporter writes the structural contracts under `schemas/chunk_embed`; runtime cross-field/governance checks and unconstrained `Any`/`object` fields are explicitly outside what those JSON schemas prove. Evaluation on representative documents, independently curated answer spans and task-specific acceptance criteria remains required before a deployment claims retrieval quality.
