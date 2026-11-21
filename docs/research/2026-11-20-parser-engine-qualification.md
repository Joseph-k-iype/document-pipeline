# Parser engine qualification observations

Date: 2026-11-20. This is integration evidence for the separate parser SDK, not a production accuracy certification. Full observed outputs, timings, installed versions, model hash, fixture hashes and failures are in [`new-integrations.json`](../../deployment/parser_sdk/results/new-integrations.json).

## Runtime and controls

Created only `.tools/parser-sdk-integrations` with `uv venv --python 3.12`; the existing application and parser worker environments were not modified. No existing services were started or stopped. CPython 3.12.12, macOS 27.2.1 arm64. Initial packages: `firecrawl-anydoc==0.2.5`, `liteparse==2.19.0`, `python-docx==1.2.0`, `python-pptx==1.0.2`, `openpyxl==3.1.5`, `Pillow==13.0.0`, `reportlab==5.1.0`. The JSON records every installed dependency. Later installed `unstructured==0.27.37` and `marker-pdf==2.2.0` **without dependencies**, solely to inspect the released source and attempt imports.

All document parsing ran beneath actual macOS Seatbelt enforcement:

```sh
/usr/bin/sandbox-exec -p '(version 1) (allow default) (deny network*)' \
  .tools/parser-sdk-integrations/bin/python .tools/parser-sdk-integrations/qualify.py
```

A direct `libc.connect(1.1.1.1:443)` through `ctypes` returned `-1`, errno `1` (`EPERM`), establishing native network denial rather than relying on a Python socket patch. Child processes inherit the sandbox. The successful parses demonstrate operation with egress denied; there is no complete trace of attempted network calls. LiteParse's missing OCR model produced an explicit attempted-download error under this policy.

Before parser imports, a Python import guard rejected `tokenizers`, `tiktoken`, `sentencepiece`, `transformers`, `nltk`, `spacy`, and `tokenmonster`. None was attempted by the successful AnyDoc/LiteParse/native Office runs. This guard does **not** instrument arbitrary Rust/C text operations or prove universal absence of tokenization. No hosted API was invoked, no credentials were used, and no source documents were uploaded. AnyDoc's hosted OCR path was explicitly disabled with `ocr="reject"`.

The five existing PDF goldens were reused unchanged. Three temporary Office fixtures and a deliberately small raster image were generated under `.tools`; their digests are in the JSON. These are synthetic fixtures, not a representative corpus.

## AnyDoc 0.2.5

Actual API observations:

```python
import anydoc
document = anydoc.to_document(payload, "docx")  # also pptx / xlsx
markdown = anydoc.to_markdown_bytes(payload, "pdf", ocr="reject")
```

`to_document` returned native `Document(blocks, notes, assets)` for all three Office files. Blocks have `kind`, inline `content`, nested `blocks`, or `table`; tables carry `grid` of `CellSlot(kind="origin"|"covered")`. Origin cells carry `blocks`, `row_span`, `col_span`; covered slots refer to origin row/column. The merged DOCX header retained one origin with `col_span=2` and its covered slot. No page, slide, sheet, original XML path or source text offsets are exposed by these block objects. Asset `origin_part` is an asset provenance field, not block provenance. [Official Python API](https://github.com/firecrawl/anydoc/tree/main/python).

The PDF path is materially different: `to_document(pdf_bytes,"pdf")` raised `UnsupportedError`, explicitly directing the caller to Markdown conversion. Four text-bearing PDF goldens returned Markdown containing all expected strings; the table preserved `1,250.00` and `2,500.00` as text. The scanned PDF raised `NeedsOcrError` with `pages=[1]`, `page_count=1`. The raster PNG was unsupported. No geometry/page attribution should be inferred from this PDF Markdown.

Office findings from actual outputs:

- DOCX retained the heading, Unicode `café Ω 😀`, paragraph and table strings, including `009.00`. Markdown rendering expands the merged header into a rectangular presentation; use typed table slots when spans matter.
- PPTX included the presenter note as a `block_quote` by default and flattened the two slides into one block sequence. The model provides no reliable note/slide identifiers for filtering by native source membership. Do not promise exact slide locators or selective presenter-note exclusion from this model alone.
- XLSX excluded the hidden sheet in this fixture, formatted numeric `0.125` as `12.50%`, preserved string `009.00`, and returned an empty value for the formula `=1+2` whose cache was absent. It did not expose formula text, cached-value provenance, worksheet names or original cell addresses in these blocks.

AnyDoc can opt into hosted OCR without an API key, so absence of credentials is not a network control. The wrapper's default is reject, but an SDK adapter should enforce reject and omit hosted configuration from its local profile. [Official wrapper source](https://github.com/firecrawl/anydoc/blob/main/python/anydoc/__init__.py).

## LiteParse 2.19.0

The installed package is a native Rust binding, not the older Node CLI wrapper. Observed native configuration:

```python
from liteparse import LiteParse
result = LiteParse(
    ocr_enabled=False, ocr_server_url=None, extract_blocks=True,
    include_complexity=True, output_format="json", quiet=True,
).parse(pdf_bytes)
```

Returned dataclasses include `ParseResult(pages,text,total_pages,page_errors)`; `ParsedPage(page_num,width,height,text,text_items,blocks,complexity)`; `TextItem(text,x,y,width,height,rotation,confidence,words)`; and `LayoutBlock(kind,text,bbox,header,rows)`. Geometry is top-left 72-DPI viewport space. A `LayoutCell.bbox` may be absent for synthetic/padded or inferred subdivisions, so cell presence alone does not establish region evidence. [Official Python API](https://github.com/run-llama/liteparse/tree/main/packages/python).

Four text-bearing PDF goldens retained all expected strings. The rotated page returned displayed-page dimensions `792x612`, text-item rotation approximately `90`, and content in the reverse line sequence relative to the unrotated fixture. Do not equate text recall with correct logical reading order.

`extract_blocks=True` produced a structured table with three rows and two columns. Each observed fixture cell had a bbox and exact strings; the model did not classify the first row as a separate `header`. One real cell example was:

```json
{"text":"1,250.00","bbox":{"x":265.0,"y":182.0,"width":220.0,"height":40.0}}
```

With OCR disabled, scanned PDF and raster PNG returned empty text and `page_errors=[]`; this is not a successful content extraction. `include_complexity=True` identified the scanned PDF with `needs_ocr=true`, reason `scanned`. It also flagged the short native fixture as `sparse-text`, showing why this heuristic is a routing signal rather than a correctness verdict.

With OCR enabled and no model provisioned, LiteParse attempted to download `eng.traineddata` and failed under OS network denial. Provisioned the official English model (15,400,601 bytes) from immutable tessdata_best commit `e12c65a915945e4c28e237a9b52bc4a8f39a0cec`; the actual SHA256 is in the JSON. Passing an explicit local `tessdata_path` then recovered every expected scanned-PDF string beneath the same OS policy. The small raster image OCR returned `Aas Image  years`, missing much of the fixture text. Image format support therefore must not be described as demonstrated image recognition quality. [Official model artifact](https://github.com/tesseract-ocr/tessdata_best/blob/e12c65a915945e4c28e237a9b52bc4a8f39a0cec/eng.traineddata).

Office path parsing succeeded because this host's PATH contains a bundled `soffice` override, reporting `LibreOfficeDev 26.8.0.0.alpha0 2c87e51eeaa2b413ff4ae097b2705eea1995d8e5`. It converts Office to PDF before parsing. PPTX yielded two rendered pages and excluded presenter notes. XLSX recalculated the formula to `3`; DOCX rendering lost the emoji. Geometry refers to the converted artifact, not original Office cells/shapes. Office inputs need an extension-bearing path; do not assume raw Office bytes receive the same routing as PDF bytes. [Supported-format and conversion documentation](https://github.com/run-llama/liteparse/blob/main/packages/python/README.md).

## Native Office libraries and remaining adapters

Direct local reads also ran under Seatbelt and the Python import guard. `python-docx` preserved document order with `iter_inner_content`; its `.rows.cells` repeated the merged header, while XML `grid_span` reported `2`. `python-pptx` exposed two slides and an independently accessible presenter note. `openpyxl` exposed the hidden sheet state, merged range `A6:B6`, original formula `=1+2`, cached value `None`, numeric value `0.125` and number format `0.00%`. These native facts are safer anchors for native Office provenance and inclusion policies than converted PDF geometry.

Unstructured 0.27.37 and Marker 2.2.0 remain **blocked_missing_dependencies**, not passed: actual parse-module imports failed on missing `requests` and `pydantic` respectively. They were deliberately installed without their heavy dependency/model stacks. Their released source was inspected, not executed through fake providers.

- Unstructured fast/ocr_only contain the tokenizer call paths described in the earlier source audit: native text classification and OCR uncategorized-text reclassification reach `word_tokenize`; the released implementation uses spaCy. `UNSTRUCTURED_LANGUAGE_CHECKS=false` does not remove that capitalization check. Explicit hi_res with pinned object detection and Tesseract is a candidate profile because it skips this reclassification, but it has **not** passed runtime qualification. [PDF source](https://github.com/Unstructured-IO/unstructured/blob/main/unstructured/partition/pdf.py), [classification source](https://github.com/Unstructured-IO/unstructured/blob/main/unstructured/partition/text_type.py).
- Marker 2.2.0 does expose explicit fast/Indra and no_ocr paths. Its Indra predictor defaults `math=True`; a candidate profile must explicitly inject math-disabled Indra, disable equation/inline-math OCR and LLM use, and prohibit Surya fallback. Balanced/VLM modes are unsuitable under the tokenizer restriction. Marker master currently calls itself 2.2.1, while PyPI's observed latest release was 2.2.0: do not describe master source as an executed released version. [Released package](https://pypi.org/project/marker-pdf/2.2.0/), [Indra wrapper](https://github.com/datalab-to/marker/blob/master/marker/ocr/indra.py), [Indra math token decoder](https://github.com/datalab-to/indra/blob/main/indra_ocr/math.py).

Existing Docling and MinerU fixture profiles were not rerun or changed. Their earlier five-fixture evidence is separate from these integration results. No engine here has been qualified for representative corpus accuracy, recovery, concurrency, arbitrary plugins, every supported format, or universal absence of native tokenization.

## ParserClient normalization and lineage observations

After the separate SDK was implemented, exercised its actual `ParserClient` and subprocess adapters using absolute source-package paths and the same isolated Python environment. [`sdk-integrations.json`](../../deployment/parser_sdk/results/sdk-integrations.json) records 31 calls, canonical outputs, exact-value checks, routing receipts, sections/chunk-document acceptance, evidence geometry, conversion records and error provenance. The SDK source SHA256 set did not change during this run. These are observations of the recorded source state; later source changes need new hash-bound manifests.

Configuration deliberately used `require_qualified=False` to measure candidate adapters. Nothing here promotes a profile to qualified merely because the SDK returned an artifact.

```python
registry = ParserRegistry()
registry.register(AnydocParser())
registry.register(LiteParseParser(ocr=False))
registry.register(LiteParseParser(ocr=True, tessdata_path=local_model_directory))
registry.register(LiteParseOfficeParser(
    executable=shutil.which("soffice"), artifact_directory=rendition_directory,
))
result = ParserClient(
    {"engine": "liteparse_native", "require_qualified": False}, registry=registry,
).parse(source_path)
chunk_document = result.to_chunk_document()
```

### Supervisor and worker boundary

Initially attempted to sandbox the entire research harness. Every call failed because macOS refused execution of `ps -axo pgid=,rss=` inside the outer sandbox; the SDK uses this command to supervise worker memory. The `PermissionError` happened in the supervisor, before adapter acceptance. This is not an engine parse failure or evidence that the optional adapter sandbox is broken.

Reran with the supervisor outside Seatbelt. The SDK's optional AnyDoc/LiteParse/rendered-Office adapter workers applied their own native egress-denying sandbox and tokenizer import guard. A separate sandboxed native `libc.connect` control again returned errno `EPERM`. Built-in native Office workers did not apply the optional-engine guard in this measured SDK state; their source-level parsing is a different execution boundary. Do not describe this run as outer-sandbox compatibility or universal egress enforcement for every plugin.

### Normalized results

There were 26 returned canonical results and five errors. All 26 returned results converted successfully with `to_chunk_document`; original source SHA256 and every evidence source-version binding matched. All returned audit bundles reported `returned_only`, and local capture without upstream history remained partially complete provenance. No durable-storage or historical-lineage claim follows from these returned bundles.

| Candidate | Actual SDK observations | Qualification implication |
| --- | --- | --- |
| `liteparse_native` | Exact text on four native PDFs; numeric table cells and region geometry retained. Scan rejected for missing canonical content. | Native scans unsupported. Rotated logical order failed despite retaining all expected strings. |
| `liteparse_tesseract` | All five PDF fixtures retained exact expected strings; numeric cells were canonical `TableCell` records. | Scanned fixture succeeded with local model. Rotated logical order still failed; no broad passing profile. |
| `native_office` | DOCX merged span and numeric strings retained; PPTX slide evidence and note inclusion worked; XLSX preserved formula/cached separation and original string values. | Native fixture behavior passed, including strict cell precision after the container-evidence fix described below. |
| `anydoc_native` | DOCX and clean PPTX/XLSX normalized successfully with document-level evidence. Notes-bearing PPTX rejected by default, accepted with `include_notes=True`; formula XLSX rejected. | Fail-closed restrictions match provider output limits. Do not advertise original slide/cell precision. |
| `liteparse_office_rendered` | Five DOCX/PPTX/XLSX calls accepted with retained PDF renditions and conversion provenance. Strict slide/cell requests rejected. | Rendered region precision only; native source positions remain document-level. |

The LiteParse table golden produced six canonical cells, including exact `1,250.00` and `2,500.00`, with in-page region evidence. Both LiteParse configurations emitted the rotated fixture's logical line sequence as incident instruction, retention instruction, then title, opposite the source's intended title-first reading order. Both records explicitly carry `qualification_outcome="failed_reading_order"`; exact string recall must not override that result.

Native XLSX normalization retained the formula as source text `=1+2` and extension metadata `{"cell":"B4","formula":"1+2","cached_value":null}`; its raw numeric value remained `0.125`, distinct from rendered `12.50%`. Native PPTX default output excluded the presenter note, while explicit note inclusion added it with slide evidence. The initial strict-cell request exposed an overly broad validation rule: the table container had element evidence while its contents had cell evidence. The final SDK validates the individual cells for this requirement. The rerun with `include_hidden=True, required_precision="cell"` passed, preserved formulas/cached values separately, and included hidden sheet content only because it was explicitly requested. Regression tests also cover merged cells and hidden columns.

### Office conversion identity

For all five accepted rendered-Office results:

- `document.source` remained the original Office media type and SHA256, and every evidence record bound the original source version.
- Each evidence locator explicitly named `coordinate_space="rendered_pdf"`, the PDF rendition SHA256 and `original_source_precision="document"`.
- The retained rendition existed and its bytes matched `rendition_sha256`.
- Returned provenance contained captured, converted and parsed `ArtifactVersion` records, a converter `ProcessingDefinition` with observed LibreOffice version/config digest, a conversion event, and `converted_as` / `parsed_as` edges.

The rendered DOCX fixture returned four text blocks and no canonical table, despite the native adapter retaining that table. Converted XLSX changed formula evaluation/display through LibreOffice; its canonical table covered only part of the sheet content while other rendered text remained separate blocks. Conversion fidelity must therefore be measured independently of valid lineage.

The tiny raster image was accepted by the OCR adapter with region evidence but retained the earlier recognition errors. `quality.status="complete"` establishes structural processing completion here, not recognition accuracy. Unstructured and Marker were not activated or executed through the SDK: their earlier released-source/missing-dependency observations remain explicitly disabled candidates. Existing Docling/MinerU services and profiles were left untouched.

## Final profile receipts and reproducibility

The checked-in `benchmark_integrations.py` regenerates synthetic Office/image inputs and runs the SDK cases with preprovisioned assets. It performs no installation or asset download. The final SDK execution report contains 31 calls, 26 canonical returns and five explicit errors, with stable parser source hashes during execution. These returned results include two known rotated-reading-order failures; structural completion does not override recognition/order findings.

The independent `qualify_document_parser.py` additionally produced hash-bound receipts for:

| Profile | Exact installed version | Scope | Result |
| --- | --- | --- | --- |
| pypdf native text | 7.1.1 | Four native PDF goldens; exact text/numeric strings and rotated logical order | Local fixture passed |
| PyMuPDF native regions/tables | 1.28.2 | Four native PDF goldens; exact numeric cells, table shape, regions and rotated logical order | Local fixture passed |
| Anydoc native Office | 0.2.5 | One DOCX heading/merged-table fixture; text/cells/order/table shape | Local fixture passed |

Receipts are in `deployment/parser_sdk/results/{pypdf-native,pymupdf-native,anydoc-office}-profile.json`. They bind parser/shared SDK source, Pydantic version, engine version, behavior configuration, explicit asset hashes and platform. Qualification must be rerun when those inputs change. Both optional manifest-backed profiles were activated through `ParserClient` and parsed a fixture successfully after receipt verification. They are not automatically registered or enabled by installing dependencies.

These are narrow synthetic fixture receipts, not representative-corpus qualification. Native pypdf does not claim table structure or OCR. The Anydoc receipt establishes no original element/slide/cell positions or blanket Office fidelity. LiteParse's broad native/OCR candidates remain pending and disabled by default because rotated reading order failed. Rendered Office remains an explicit unqualified evaluation profile; its rendition lineage does not establish conversion fidelity. Docling/MinerU keep their earlier deployment evidence, without promotion to native-isolated standalone SDK profiles. Unstructured/Marker remain disabled/unqualified.

Reproduce an Office receipt in a provisioned environment:

```sh
PYTHONPATH=packages/chunk-embed/src:packages/document-parser/src python deployment/parser_sdk/qualify_document_parser.py --config examples/parser-anydoc-evaluation.json --manifest deployment/parser_sdk/goldens/anydoc-office.manifest.json --output /tmp/anydoc-office-profile.json
```

Numeric-cell fidelity is exact string comparison; text fidelity is expected-fragment coverage. Table shapes and reading-order checks are separate measurements. These measurements are deliberately not combined into a single accuracy score. Native egress controls were exercised; Python import guards do not instrument arbitrary native tokenization.
