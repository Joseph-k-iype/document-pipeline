# chunk-embed

Python 3.11+ SDK for exact-source chunking and governed embeddings. Import a client and use its typed result in your own application. Native chunking uses character and UTF-8 byte budgets; it loads no local model or tokenizer. HTTP embeddings, PostgreSQL, YAML and library planners are optional integrations.

From the repository root:

```sh
python -m pip install ./packages/monitoring-audit ./packages/chunk-embed
# Optional integrations:
python -m pip install './packages/chunk-embed[http,postgres,yaml]'
```

```python
from chunk_embed import ChunkConfig, ChunkDocument, ChunkingClient

source = ChunkDocument.from_text("Invoices are kept for seven years. Legal holds suspend deletion.")
result = ChunkingClient(
    ChunkConfig(strategy="recursive", target_chars=40, max_chars=80, max_bytes=320)
).chunk(source)
blocks = {block.block_id: block for block in source.blocks}
for chunk in result.chunk_set.chunks:
    reconstructed = "".join(blocks[s.block_id].text[s.start : s.end] for s in chunk.spans)
    assert reconstructed == chunk.text
    print(chunk.chunk_id, chunk.text)
print(result.provenance.context.run_id)
```

A default `GovernancePolicy` denies remote processing. `EmbeddingClient(...)` construction makes no discovery request; `from_config` and `afrom_config` deliberately perform advisory discovery. Actual model requests require host consent and can incur provider charges.

The [SDK guide](docs/guide.md) documents configuration/defaults, strategies, sync/async batches, embeddings, provider policy, identities, caching, persistence, extension interfaces, errors and ownership. See package [examples](examples/), [schemas](schemas/) and [product integration](../knowledge-orchestrator/docs/products.md).

From the repository root:

```sh
python -m pytest -c pyproject.toml packages/chunk-embed/tests
python -m build --wheel --outdir dist/chunk-embed packages/chunk-embed
```

Native examples require no credentials or network calls. PostgreSQL integration tests require an explicitly configured test database; optional planners require their pinned extras.
