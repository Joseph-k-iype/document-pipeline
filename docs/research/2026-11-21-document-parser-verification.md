# Document parser SDK verification

Subsequent schema-1.2 metadata changes and current verification limits are recorded
in [the related-metadata verification](2026-11-21-related-metadata-verification.md).
The results below describe the earlier parser delivery snapshot.

Implemented package: `packages/document-parser`, distribution `document-parser==0.1.0`, import `document_parser`. The package depends on lightweight `chunk-embed` contracts and imports no application runtime.

## Delivered behavior

- `ParserClient.parse`, `aparse`, bounded ordered batch iterators, `profile`, `inspect_capabilities`, `from_config` and validated JSON/YAML/dictionary configuration.
- Local path, byte, stream and host-reader artifact inputs; verified size/digest and distinct storage-version metadata.
- Native text/Markdown/HTML/OOXML, optional PDF/layout, Anydoc structured Office, LiteParse native/Tesseract and explicit LibreOffice rendition profiles.
- Explicit engine selection, qualification gates, bounded fallback, page subsets and hybrid PDF assembly with original page numbering and page-local sections.
- Killable worker groups, byte/archive/pixel/resident-memory limits, cancellation, and native macOS egress enforcement for optional direct engines. A caught prohibited tokenizer import still invalidates a worker result.
- Typed source/section/fingerprint/run-item/call/artifact/definition/derivation/materialization metadata, parse/chunk/embed composition, tenant-bound audit queries and pure stage-aware OpenLineage export.
- Legacy parser/normalizer/contracts/conformance delegates retain shared class identity and native generation/serialization behavior.

## Executed checks

| Check | Result |
| --- | --- |
| Entire repository pytest suite | 893 passed, 55 skipped |
| Ruff source/test checks | Passed |
| Ruff formatting | 257 files already formatted |
| Mypy application and both SDKs | No issues in 122 source files |
| Standalone wheel installation | Passed in a separate Python 3.12 environment |
| Core wheel import isolation | No application, model, tokenizer, database or optional engine imports |
| Core wheel parse → chunk pipeline | Passed |
| Installed PDF extra | Parsed the native PDF golden using pypdf |
| Anydoc verified-profile activation | Passed; structured merged cell and document-level evidence retained |
| PyMuPDF verified-profile activation | Passed; exact numeric table cell retained |
| New integration execution | 31 calls; 26 canonical returns, five explicit errors |

The skipped checks require optional integrations/services or an explicitly configured disposable PostgreSQL database. SQLite exercised transactional append, immutable conflicts, cross-run reuse, tenant boundaries and authorization behavior; it is not reported as durable production storage. Real PostgreSQL integration was not configured.

Independent review found and verified fixes for hidden PPTX shape/group leakage, block/page evidence mismatch, unknown schema acceptance, one-hop and recursive neighbor authorization, Anydoc list/asset loss, and fabricated pre-execution call receipts. Regression coverage also verifies source-record selection from multi-document upstream bundles, including identical bytes with different logical document identities.

## Qualification boundaries

See [engine research](2026-11-20-parser-engine-qualification.md) and the JSON reports under `deployment/parser_sdk/results`. pypdf 7.1.1 and PyMuPDF 1.28.2 passed four native PDF fixtures; Anydoc 0.2.5 passed one structured Office fixture. These local fixture receipts do not establish production accuracy or throughput SLOs.

LiteParse 2.19.0 native/OCR preserved expected values in the supported cases but failed rotated logical reading order. Its broad profiles remain disabled by default. Rendered Office is an explicit evaluation profile and has known conversion-fidelity limits. Unstructured/Marker remain unqualified; existing Docling/MinerU deployment results were not silently promoted to standalone native-isolation qualification.

Direct optional engine isolation is implemented for macOS. Other platforms fail closed until equivalent native enforcement is qualified. The supervisor remains outside the worker sandbox to monitor process-group memory. Loopback bridge servers require their own deployment isolation evidence. Import guards establish a Python control; native-code tokenization remains a separate qualification concern.

## Reproduction

```sh
PYTHONPATH=src:packages/chunk-embed/src:packages/document-parser/src .venv/bin/pytest -q
.venv/bin/mypy src/knowledge_docs packages/chunk-embed/src/chunk_embed packages/document-parser/src/document_parser
uv build --wheel --out-dir dist/chunk-embed packages/chunk-embed
uv build --wheel --out-dir dist/document-parser packages/document-parser
```

The environment hid editable `.pth` files, so isolated-worker compatibility and clean installation used built wheels. Installation hashes and smoke results are saved in `deployment/parser_sdk/results/standalone-install.json`. No package was published and no preexisting untracked files were staged or committed.
