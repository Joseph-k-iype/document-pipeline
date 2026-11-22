# knowledge-sources

Python 3.11+ SDK for recoverable filesystem and S3-compatible source synchronization. Import `SyncClient`, register a source, execute finite sync operations and consume immutable change events. The host owns scheduling, credentials, authorization and downstream processing.

From the repository root:

```sh
python -m pip install ./packages/monitoring-audit ./packages/chunk-embed ./packages/knowledge-sources
# Optional adapters:
python -m pip install './packages/knowledge-sources[s3,postgres]'
```

This complete offline example writes only inside a temporary directory:

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from knowledge_sources import SourceRegistration, SyncClient, SyncContext

with TemporaryDirectory() as directory:
    root = Path(directory).resolve()
    (root / "policy.txt").write_text("Keep invoices for seven years.", encoding="utf-8")
    context = SyncContext(tenant_id="example", actor_id="local-example")
    client = SyncClient()  # Process-local metadata and artifacts.
    client.register(
        SourceRegistration(id="policies", kind="filesystem", location=str(root)),
        context=context,
    )
    report = client.sync_once("policies", context=context)
    while report.continuation and not report.failures:
        report = client.sync_once("policies", context=context)
    assert report.inventory_complete
    for event in client.pending("policies", context=context):
        payload = client.artifact_store.read(event.artifact, tenant_id=context.tenant_id)
        print(event.action, event.document_id, payload.decode("utf-8"))
```

Construction starts no network client, scheduler, background worker or migration. Default memory stores are not durable. A source location and workspace/corpus scope become immutable at registration. Edits preserve document identity; deletion/recreation starts a new lifecycle.

The [SDK guide](docs/guide.md) explains all configuration fields, typed events, pagination, safe deletion, async cancellation, leases, source evidence, durable adapters, S3 and extension contracts. See the package [offline integration example](examples/offline.py), [deployment assets](deployment/) and [product integration](../knowledge-orchestrator/docs/products.md).

From the repository root:

```sh
python -m pytest -c pyproject.toml packages/knowledge-sources/tests
python -m build --wheel --outdir dist/knowledge-sources packages/knowledge-sources
```

PostgreSQL and MinIO integration tests need explicitly configured test services; the example above needs neither.
