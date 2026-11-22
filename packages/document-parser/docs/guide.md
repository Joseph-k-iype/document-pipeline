# Document parser SDK guide

## Package boundaries and installation

`document-parser` captures one local source, profiles its format, selects a registered engine, validates its canonical document and returns execution evidence. It does not schedule ingestion or publish a product. `DocumentPipeline` adds chunking and an optional injected embedding client. The [product integration guide](../../knowledge-orchestrator/docs/products.md) covers higher-level composition.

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

## Inputs, capture and typed results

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

## Configuration reference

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

## Optional profiles and qualification

A `ParserProfile` selects `anydoc_native`, `liteparse_native`, `liteparse_tesseract`, `liteparse_office_rendered`, `pymupdf`, `docling`, `mineru`, `unstructured` or `marker`. Other fields default to `None` except `wire_format="kdocs-cir-v1"` and `ocr=tables=regions=False`. Qualification requires both `qualification_manifest` and its lowercase 64-character `qualification_sha256`. OCR uses `tessdata_path`; rendered Office requires `executable` and `artifact_directory`. Bridge profiles require loopback `endpoint` and explicit `version`; endpoints cannot contain credentials. Supported wire formats also include `docling-serve-v1`, `mineru-structured-v4` and `marker-json-v1`.

Qualification binds the engine version, adapter/SDK source, behavior configuration, local assets and platform to observed checks. Runtime rechecks manifests/assets before execution. Changing extraction behavior requires requalification; varying budgets/routing/page subsets does not manufacture a new fidelity claim. `require_qualified=False` permits explicit local evaluation, not production qualification. The built-in pypdf profile is marked passed only at 7.1.1.

Anydoc's native Office normalization lacks original element positions, so evidence stays document-level. It rejects formula-bearing XLSX when formula/cache separation cannot be established, and PPTX notes unless requested; hosted OCR and PDF Markdown output are excluded. LiteParse native performs no OCR; Tesseract needs local traineddata. PyMuPDF supplies native layout and optional local image OCR when `ocr_images=True` and traineddata is available. Rendered Office uses a private LibreOffice profile and retains a digest-addressed PDF with conversion lineage.

Optional native integrations use worker tokenizer guards and qualified macOS Seatbelt egress denial. Unsupported isolation platforms fail closed for those profiles. Loopback bridge workers additionally require server deployment isolation and qualification; loopback addressing alone does not isolate a server. See [deployment assets](../deployment/parser_sdk/) for qualification tooling and scoped evidence. Synthetic fixture passes do not establish production accuracy or throughput.

## Async, batches, failures and lifecycle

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

## Provenance, persistence and extension

Logical documents, source-record revisions, exact byte digests, storage versions, parsed generations and run/operation/attempt IDs are separate. Supply `document_id=` to preserve host logical identity across edits. Local capture records actual local observations and marks missing upstream history partial. Supplying source records does not grant content access. Batch provenance association uses matching logical identity, digest and ancestors, so unrelated records remain history rather than becoming this document's inputs.

Section fingerprints hash exact UTF-8 text plus framed block/range boundaries, without whitespace or Unicode normalization. `DocumentSection` carries references instead of heading text. `attach_metadata` and shared `UserFeedback`, `Interaction`, `RunIssue`, `StoreKeyMap` contracts attach observations; they neither approve evidence nor perform storage writes.

Every call returns provenance by default (`returned_only`). Inject `chunk_embed.PostgresProvenanceSink` with a trusted tenant and explicitly call `initialize()` during deployment to enable append-only persistence. Hosts authorize metadata/lineage reads; an artifact reference is not a capability. Durable cross-run imports require historical producer events already persisted under that tenant. `document_parser.lineage.trace_lineage` traverses an in-memory bundle; `chunk_embed.exporters.to_openlineage_events` exports data without transmitting it. See the [chunk-embed guide](../../chunk-embed/docs/guide.md) for sink and governance semantics.

For custom engines, register a trusted top-level serializable object with `ParserRegistry.register(plugin)`. It must expose `ParserCapabilities` and `parse(payload, source, options) -> DocumentArtifact`; register explicit engine IDs and honest evidence/qualification. Workers must serialize the plugin. All injected output passes semantic validation. For composed parsing/chunking/embedding, use `DocumentPipeline(parser=..., chunking=..., embeddings=..., sink=...)` and `process`/`aprocess`; stage sinks preserve the outer run until final acceptance.

The module map is `client` (execution/results), `config` (validated settings), `sources` (capture/profiling), `registry` (selection), `workers`/`execution` (isolation), `validation` (semantic checks), `adapters` (normalization), `qualification` (profile receipts), `pipeline` (composition), `lineage` (exports/traversal), and `contracts` (shared canonical types).

## Verification and troubleshooting

Run from the repository root:

```sh
python -m pytest -c pyproject.toml packages/document-parser/tests
python -m build --wheel --outdir dist/document-parser packages/document-parser
```

For `engine_unavailable`, inspect registered availability, selected format and qualification before relaxing requirements. For incomplete PDF output, inspect quality findings and page routes; installing an OCR extra alone does not configure a qualified OCR profile. For resource failures, tune the specific documented budget against measured inputs, not only the deadline. For unknown text bytes, supply their media type. For required durable audit, initialize the sink and persist upstream runs before composition. Package [schemas](../schemas/) describe structure; runtime semantic validation and authorization still apply.

## Scientific layout and image text

The PyMuPDF profile supports `preserve_math_scripts=False` (default),
`ocr_images=False` (default), `ocr_tessdata_path=None`, `ocr_language="eng"`, and
`ocr_dpi=200` (72–600). Math preservation groups geometric scripts into explicit
canonical notation; the unmodified engine text is retained in `raw_text`, and
source-region evidence remains bound to the original PDF. Image OCR is local,
needs traineddata, and produces explicit review findings. It does not silently
qualify recognition accuracy or diagram understanding. The product integration
uses these features in its [automatic quality profile](../../knowledge-orchestrator/docs/automatic-quality.md).
The `pdf-geometric-scripts-v2` transformation requires smaller font size and a
raised/lowered baseline; an engine superscript flag alone is insufficient because
some PDFs apply that flag to ordinary prose following a formula. Original engine
text and PDF bytes remain available for comparison.

## Native scientific glyph recovery

The opt-in `recover_native_glyphs=True` layout option repairs a specific native text-layer failure: control characters can stand for large delimiters in Type1 math fonts. The parser reads the PDF font's explicit `Encoding/Differences`, maps recognized parenthesis/bracket/brace glyph names, and joins touching inline fragments using their geometry. This preserves the order of a formula such as `S(c · w)` rather than appending its parentheses.

`ContentBlock.raw_text` retains native text; extensions retain `native_glyph_recoveries` (font/encoding xrefs, original codepoints and glyph names) and `native_inline_fragments`. The captured PDF is the portable authority for those xrefs. Unrecognized or ambiguous glyphs are left unchanged. Recovery is separate from OCR and does not certify mathematical meaning. Historical configuration serialization is unchanged when this option is disabled.
