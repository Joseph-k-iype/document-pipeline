# Live SDK verification — 22 November 2026

This is an executed verification record, not a fixture result. The imported
`knowledge_orchestrator.products.create_product` API processed both original PDFs
in the checkout's `test data` directory using the existing private `.env`.
Credentials and input bytes were hash-checked before and after and were unchanged.
No database or application server was required for this product export.

## Real run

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

## What was verified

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

## Model proposal filtering and limits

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

## SDK delivery checks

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

Use the [product guide](products.md) for installation, imported creation and
verification, configuration, evidence filtering, artifact formats and recovery limits.

## Subsequent semantic review

A subsequent model-assisted source review screened every original entity and claim
and all 57 pages. It found entity fragments and mistyping, incorrect relations,
lost scope, missing results and limitations, and contradictions within the PDFs.
The original bundle remains unchanged. A new local bundle at
`.products/live-test-data-reviewed` contains explicit decisions, amended views,
source issues, rendered evidence, and `SEMANTIC_REVIEW.md`. Consume its manifest
`knowledge_view` paths or use `load_product_extractions`, rather than reading the
original execution extraction as if it included those amendments. The reviewed
bundle still makes no exhaustive semantic recall or publication-approval claim.
See [semantic review](semantic-review.md) for the reproducible SDK workflow.
