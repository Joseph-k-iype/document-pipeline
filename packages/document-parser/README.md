# document-parser

Standalone Python 3.11+ document parsing with typed sections, exact canonical ranges and end-to-end lineage. It depends on lightweight `chunk-embed`, not `knowledge_docs`, a database or a model framework. Native text, Markdown, HTML and OOXML extraction use the standard library. Engine integrations are optional.

```sh
python -m pip install ./packages/chunk-embed
python -m pip install './packages/document-parser[pdf]'
# Explicit optional integrations:
python -m pip install './packages/document-parser[anydoc,liteparse,images]'
```

Optional integrations pin `firecrawl-anydoc==0.2.5` and `liteparse==2.19.0`. Installing them does not register or qualify their profiles. Constructors perform no downloads, network discovery, model loading or DDL.

```python
from document_parser import ParserClient
from chunk_embed import ChunkingClient

parsed = ParserClient().parse(
    b"# Retention\n\nKeep invoices for seven years.",
    media_type="text/markdown",
)
chunked = ChunkingClient().chunk(parsed.to_chunk_document())
print(parsed.sections[0].fingerprint_id)
print(parsed.provenance.context.ingestion_id)
```

`aparse`, `iter_parse` and `aiter_parse` preserve per-item results/errors and use bounded concurrency. Parsing runs in killable subprocesses, including when called from stdin or notebooks. Timeouts/cancellation terminate the process group and prevent late acceptance. Byte/page/archive/pixel limits are explicit; resident process-group memory is supervised on the qualified Unix platforms. No tokenizer is used for sizing.

## Configuration and routing

`ParserConfig` accepts a dictionary; `ParserClient.from_config(...)` accepts dictionaries, JSON or optional YAML. See [`parser-profile.json`](../../examples/parser-profile.json).

Strategies: `auto`, `native`, `layout`, `ocr`, `hybrid`. Engine selection is separate. Defaults are balanced routing, visible/final content, strict completeness and qualified profiles only. Explicit engine selection has no silent fallback. `allow_partial=True` returns labelled partial output; the strict default raises an error with `provenance` and `partial_result` where available.

Mixed native/scanned PDFs can route page by page. Original page numbers survive page selection; each subset has an artifact digest, each accepted page has producer evidence and the composite gets a new generation. Whole-document engine mode is also supported. Cross-page table/section continuity is not guessed.

Native Office preserves DOCX paragraph/table interleaving and merged cells, PPTX source z-order and slide/shape locators, and XLSX formulas separately from raw/cached values. It does not execute macros or recalculate formulas. Native comments, nested DOCX tables and requested unsupported content return explicit findings rather than silently claiming completeness. HTML scripts, active resources and remote fetching are excluded.

The built-in PDF profile is tested with `pypdf==7.1.1`, pinned by the `pdf` extra.
Other installed versions need explicit local evaluation. Artifact references require an
injected reader; size and SHA256 are verified before parsing, and supplied storage
versions remain separate from source revisions.

## Optional profiles

Configure optional engines through `profiles`:

```python
client = ParserClient.from_config(
    {
        "engine": "liteparse_tesseract",
        "profiles": [
            {
                "engine": "liteparse_tesseract",
                "tessdata_path": "/absolute/local/tessdata",
                "qualification_manifest": "/absolute/local/qualification.json",
                "qualification_sha256": "<64-character sha256 of that manifest>",
            }
        ],
    }
)
```

Qualification manifests bind engine version, SDK source, parser behavior configuration, explicit local assets, platform and observed checks. Files and assets are rechecked before worker execution. Routing strategy, page subsets and execution budgets can vary; extraction settings require requalification. Unqualified profiles stay pending and are excluded by default. `require_qualified=False` is an explicit local evaluation setting, not a qualification claim. `ParserRegistry.register(...)` supports trusted host-injected top-level serializable plugins; their `parse(payload, source, options)` returns the shared `DocumentArtifact`. Adapters must return actual source evidence; semantic validation also runs for injected outputs.

| Profile | Evidence and limitations |
| --- | --- |
| `anydoc_native` | Normalizes the native structured Office model. Lacks original slide/cell/element positions, so evidence remains document-level. PDF Markdown output is excluded. Hosted OCR is never called. PPTX with notes is rejected unless notes are requested; formula-bearing XLSX is rejected because formula/cache separation cannot be established. |
| `liteparse_native` | Spatial PDF text, blocks and tables; no OCR. Empty scanned pages remain unresolved. |
| `liteparse_tesseract` | Local OCR with explicitly provisioned `.traineddata` files and no OCR server URL. Missing assets fail before processing. |
| `liteparse_office_rendered` | Explicit `executable` and `artifact_directory`; converts Office in a private LibreOffice profile, retains the PDF by digest and records conversion lineage. Geometry belongs to the rendition, not original slides/cells. |
| `pymupdf` | Optional native layout/table adapter; no OCR. |
| `docling`, `mineru`, `unstructured`, `marker` | Explicit versioned loopback bridges and wire formats; require deployment qualification. Native normalizers and injected converter seams are available in `adapters.structured`. |

Optional native libraries execute in workers with inherited macOS Seatbelt egress denial and tokenizer import guards. The supervisor stays outside that sandbox so it can observe process-group memory. Other platforms fail closed for these profiles until an equivalent qualified native egress mechanism is supplied. Loopback bridge workers need their own deployment isolation/qualification; denying client egress does not establish server isolation. Legacy bridge APIs retain their existing behavior, while the standalone client's endpoint policy is strictly loopback.

## Metadata and lineage

`ParseResult` carries the canonical document, sections, resolved configuration, profiling/routing receipts, parsed artifact and `ProvenanceBundle`. Canonical source spans refer to extracted block text, not PDF bytes. Missing geometry stays document/element/page evidence; rendered coordinates are labelled.

The shared metadata includes `SourceRecord`, `DocumentSection`, `SectionFingerprint`, `RunItem`, `ArtifactVersion`, `ProcessingDefinition`, `DerivationMapping`, `ExternalServiceCall` and `OutputMaterialization`, plus existing source, ingestion, staging, document-inspection and reconciliation records. Local capture records `IngestEvent(event_type='local_capture')`; it does not invent upstream connector history. Inspection is not malware scanning.

Both SDKs also export identical `UserFeedback`, `Interaction`, `RunIssue` and
`StoreKeyMap` contracts using schema 1.2. `DocumentSection` retains schema 1.1.
Use `AuditSession.record_related` for atomic in-run observations or
`attach_metadata(bundle, *records)` for a new consumer run after processing.
Warnings, rejected attempts and failures produce content-free `_run_issue`
observations; successful fallback adds actual recovery evidence. Host feedback,
turns and mappings never approve evidence, save interaction memory or perform
storage writes. See [wire contracts and examples](../../docs/related-metadata.md).

Supply `source_records=` for host-declared row/file/API-to-document mappings. When
importing a batch provenance bundle, automatic association follows matching logical
document identity, content digest and existing ancestry; unrelated batch records are
retained as history without becoming inputs to this document. Unknown associations
remain partial. One-hop and bounded storage traversal require host `read_lineage` authorization
for every returned neighbor, plus `read_source_metadata` for full metadata.

Source-record versions, byte hashes, storage versions, document/chunk generations, embedding representations and execution IDs remain separate. Fingerprints hash exact text and framed boundaries without whitespace/Unicode normalization. Heading text stays in protected artifacts; audit sections contain references rather than source text.

```python
from document_parser import DocumentPipeline
from document_parser.lineage import trace_lineage

result = DocumentPipeline().process(b"Keep invoices.", media_type="text/plain")
chunk_id = result.chunking.chunk_set.chunks[0].chunk_id
upstream = trace_lineage(result.provenance, chunk_id, direction="upstream", max_depth=12)
```

Pass an existing governed `EmbeddingClient` as `DocumentPipeline(embeddings=...)` to add embeddings. That stage retains its existing consent/live-authorizer policy; parsing remains local. Stage audit snapshots remain nonterminal until final pipeline acceptance. Every stage retains upstream completeness rather than manufacturing complete history.

Optional `PostgresProvenanceSink` uses the existing append-only, tenant-bound schema and explicit initialization. New record types fit existing metadata tables. `sink.traverse(...)` provides bounded upstream/downstream impact queries and stops at denied neighbors. `record_materialization(...)` attaches a host-observed destination receipt in a new run without performing an index write. Raw content, vectors and credentials stay outside audit records. Artifact references do not grant access.

`to_openlineage_events(...)` exports pipeline/stage events and artifact versions with content-addressed custom facet schemas; no transmission occurs. Historical producer events are not relabelled as execution by a new consumer. Stored cross-run imports retain the existing rule that historical events must already be persisted under the trusted tenant.

## Verification and qualification

```sh
PYTHONPATH=packages/chunk-embed/src:packages/document-parser/src python examples/document_parser_sdk.py
PYTHONPATH=packages/chunk-embed/src:packages/document-parser/src python scripts/export_document_parser_schemas.py
PYTHONPATH=src:packages/chunk-embed/src:packages/document-parser/src python -m pytest packages/document-parser/tests
```

Use [`qualify_document_parser.py`](../../deployment/parser_sdk/qualify_document_parser.py) for an explicit profile/fixture evaluation. A failed case disables activation; changing engine/adapter/platform requires requalification. Reports distinguish library observations, SDK normalization, native isolation, tokenizer instrumentation and measured fidelity. Synthetic fixtures establish neither production accuracy nor throughput SLOs.

See the [engine research](../../docs/research/2026-11-20-parser-engine-qualification.md) and [SDK integration evidence](../../deployment/parser_sdk/results/sdk-integrations.json). Existing Docling/MinerU deployment evidence remains scoped to its pinned local profiles. Unstructured/Marker missing dependencies or incompatible profiles are recorded as blocked, not passed.

The [verification record](../../docs/research/2026-11-21-document-parser-verification.md)
contains installation, compatibility and review results. The checked-in Anydoc and
PyMuPDF receipts cover narrow local fixtures on the recorded platform; rerun the
qualifier for your environment before binding a profile to them.
