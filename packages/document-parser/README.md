# document-parser

Python 3.11+ SDK for local document parsing with typed blocks, tables, source evidence, section fingerprints and processing provenance. Import `ParserClient`, pass bytes or a local file, and consume the returned document directly or hand it to `chunk-embed`. No application server is required.

From the repository root:

```sh
python -m pip install ./packages/monitoring-audit ./packages/chunk-embed ./packages/document-parser
# Add only the integrations you use:
python -m pip install './packages/document-parser[pdf,office]'
```

```python
from document_parser import ParserClient
from chunk_embed import ChunkingClient

parsed = ParserClient().parse(
    b"# Retention\n\nKeep invoices for seven years.",
    media_type="text/markdown",
)
assert parsed.document.quality.status == "complete"
chunked = ChunkingClient().chunk(parsed.to_chunk_document())
for chunk in chunked.chunk_set.chunks:
    print(chunk.text, chunk.spans)
print(parsed.provenance.context.run_id)
```

Text bytes require an explicit supported media type. A string is a **local path**, not inline text. Native text, Markdown, HTML and OOXML parsing use standard-library extraction; optional engine packages load when selected. Construction performs no network discovery, model downloads or database initialization.

Read the [SDK guide](docs/guide.md) for every configuration field, routing and qualification, sync/async batches, input/output contracts, resource ownership, partial failures and extension interfaces. Package-owned [examples](examples/), [schemas](schemas/) and [parser deployment assets](deployment/parser_sdk/) accompany the SDK. For composition into a portable knowledge product, see [product integration](../knowledge-orchestrator/docs/products.md).

A successful local parse establishes extracted-content evidence, not a complete upstream inventory. Canonical ranges address extracted block text; geometry is supplied only when an engine actually observes it. Strict completeness is the default, and optional engine availability alone does not establish qualification.

From the repository root:

```sh
python -m pytest -c pyproject.toml packages/document-parser/tests
python -m build --wheel --outdir dist/document-parser packages/document-parser
```

Tests for optional engines, qualified platforms and PostgreSQL require their corresponding dependencies and explicit fixtures. No live model request is needed for the native example.
