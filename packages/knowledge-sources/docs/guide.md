# Source synchronization SDK guide

## Purpose and installation

`knowledge-sources` captures observed source bytes into immutable artifacts, maintains a resumable inventory and emits ordered `SourceChangeEvent` values. Its finite calls are suitable for host jobs, requests or command-line programs. It does not run a scheduler or decide whether downstream knowledge is approved or published. See [product integration](../../knowledge-orchestrator/docs/products.md) for composition with the other SDKs.

Python 3.11+ is required. Core dependencies are Pydantic 2, `monitoring-audit` and `chunk-embed`. From the repository root, install sibling local projects together as shown in the README when no published distributions are available. Extras are `s3` (boto3 1.35–<2), `postgres` (SQLAlchemy 2–<3 and psycopg binary 3.2–<4) and `dev` (pytest, ruff, mypy, build). Filesystem operation needs no S3 or SQL dependencies.

`client` owns sync/replay/acknowledgment; `contracts` defines immutable metadata; `connectors` implements filesystem/S3 listing and capture; `artifacts` stores captured bodies; `stores` owns atomic metadata/leases; `postgres` implements durable metadata. Public imports are listed in `knowledge_sources.__all__`. Optional libraries are used when their adapters are selected; import and construction perform no service discovery or migration. Monitoring uses an injected or existing monitor; OpenTelemetry exporter startup remains explicit host configuration.

## Context, registration and budgets

`SyncClient(*, store=None, artifact_store=None, connectors=None, authorizer=None, monitor=None)` defaults to `MemorySyncStore` plus `MemoryArtifactStore`. There is no global client or hidden background loop. `register(registration, *, context)` and `sync_once(source_id, *, context, limits=None)` validate the corresponding Pydantic contract or dictionary. Contracts are frozen, reject unknown fields and reject nonfinite numeric values.

`SyncContext` requires nonempty `tenant_id` and `actor_id` (maximum 128 characters). `workspace_id="default"`, `corpus_id="default"`, `policy_revision="trusted-host-v1"`. These labels describe the execution scope; an authenticated host supplies authority. When provided, `authorizer(action=..., target=source_id, context=...)` must return exactly `True`. Actions include `source.register`, `source.read`, `source.sync`, `source.accept`, `source.events`, `source.revoke` and `source.acknowledge`. Sync/acceptance recheck current host policy rather than treating initial registration as perpetual consent.

`SourceRegistration` fields:

| Field | Meaning / default |
| --- | --- |
| `id` | Required source ID, 1–128 characters |
| `kind` | Required `"filesystem"` or `"s3"` |
| `location` | Required absolute filesystem root, or bucket name without slash/colon |
| `prefix` | `""`; S3 key prefix; forbidden for filesystem registrations |
| `revision` | `"1"`; changed registration values need a new revision |
| `enabled` | `True`; disabled sync returns `state="disabled"` |

Registration resolves a host-chosen filesystem root alias once and returns the canonical registration. Use that returned value when constructing an injected connector. The root or bucket/prefix and workspace/corpus scope cannot be retargeted under the same source ID. Create another registration for a new location. A scan pins the registration revision; changing it mid-scan prevents continuation until the pinned configuration is restored. This prevents mixing inventories from different configurations.

`SyncLimits` values bound each finite call:

| Field | Default / bounds |
| --- | --- |
| `max_entries` | 100, range 1–10000; paged observation/work budget |
| `max_source_bytes` | 52428800 (50 MiB); one captured source |
| `max_capture_bytes` | 209715200 (200 MiB); aggregate capture budget |
| `max_seconds` | 30 seconds, >0 to 3600; checked between work/chunks |
| `lease_seconds` | 120 seconds, >0 to 7200; renewable ownership |

Bytes are actual streamed bytes, not token estimates. Directory entries also consume observation work. A call is not a frozen source snapshot. Set connector I/O timeouts separately because a deadline check cannot interrupt a host library blocked inside a read.

## Finite scans and typed results

`sync_once` begins a new scan when no scan exists or the prior one completed; otherwise it resumes listing/reconciliation/retry work. `SyncReport` contains `source_id`, `scan_id`, `state` (`partial`, `complete`, `disabled`), `inventory_complete`, per-call `events`, bounded `failures`, `observed`, `captured_bytes`, `durability` (`memory`/`durable`) and `continuation`. An inventory may be complete while capture retries remain pending. `continuation=True` means work remains, not that immediate retry will resolve an unavailable source.

For a local finite input, resume while continuation is true and there are no unresolved failures. A production scheduler should apply its own bounded retry/backoff policy for failures rather than spin on a missing root or denied object. `checkpoint(source_id, context=...)` returns `None` before work, then `SyncCheckpoint` with scan ID, phase (`listing`, `reconcile`, `complete`), event sequence and pinned registration revision. It is an observation of stored progress, not a cursor callers edit.

`async_once` (spelled exactly this way) is the async wrapper:

```python
# Inside an async function, after registration:
# report = await client.async_once("policies", context=context)
```

It runs the finite operation in a worker thread. Cancelling the awaiting task does **not** stop an in-flight capture; the worker retains ownership until completion or loss of its fence. There is no async event generator or continuous watch API. Hosts choose scheduling and concurrency. A second worker for the same tenant/source encounters `LeaseBusy`; a stale worker cannot accept metadata after `FenceLost`. These exceptions are available in `knowledge_sources.stores`.

Connectors stream byte chunks during capture, but `artifact_store.read(...)` returns a complete verified byte string. The default memory implementation retains bodies and metadata in process, so use bounded datasets. PostgreSQL pages inventory work without loading the whole inventory; one returned listing page/report/event page is still materialized.

## Events, identities and downstream acknowledgment

`SourceChangeEvent` includes `id`, `tenant_id`, `source_id`, monotonic per-source `sequence`, `key`, `document_id`, `lifecycle_id`, `version`, `action`, `content_changed`, current/previous artifact, upstream revision, media type, registration revision and workspace/corpus/policy scope. Actions are `added`, `updated`, `deleted`, `revoked`. Added/updated events require an acknowledged captured artifact. Deleted/revoked events may have no current artifact; branch on action before reading a body.

An edit keeps `document_id` and lifecycle while incrementing the event version. Delete/recreate, including identical bytes at the same path, starts a new document identity. A rename/move is a deletion plus creation; two keys with equal content do not share logical identity. A changed upstream version can produce an `updated` event with `content_changed=False`. Byte SHA256, listing revision, actually captured storage VersionId, lifecycle/version, registration revision and execution observation are different concepts.

`event.source_record()` projects the shared `chunk_embed.provenance.SourceRecord` using the existing event/document identities; it does not recapture content or claim complete downstream processing. Capture metadata and source IDs do not grant content access. The source SDK returns reports/events rather than automatically constructing a parser's `ProvenanceBundle`.

Read outstanding work through `pending(source_id, *, context, after=0, limit=100, withdrawals_only=False)`. `after` is an exclusive **event sequence**, not a list offset. Pages are bounded to 1–10000 rows. Acknowledged history cannot hide an earlier unacknowledged item because the pending outbox is separately stored. Use `withdrawals_only=True` to prioritize unresolved deletion/revocation events.

After a real host-owned downstream outcome, call `acknowledge(event, *, context, receipt=...)`. Identical repeated receipt is idempotent; a conflicting receipt or modified event fails. Receipt must be serializable and free of secrets/content. Acknowledgment removes pending/withdrawal work but preserves immutable event history. An empty pending page does not itself prove successful serving withdrawal.

To pass captured bytes to the parser, explicitly read the artifact and bind logical/source identity:

```python
from document_parser import ExecutionContext, ParserClient


# `client`, `context` and an added/updated `event` come from a completed capture.
def parse_captured_event(client, context, event):
    payload = client.artifact_store.read(event.artifact, tenant_id=context.tenant_id)
    return ParserClient().parse(
        payload,
        media_type=event.media_type or "text/plain",
        document_id=event.document_id,
        source_records=(event.source_record(),),
        context=ExecutionContext(
            tenant_id=context.tenant_id,
            actor_id=context.actor_id,
            workspace_id=context.workspace_id,
            corpus_id=context.corpus_id,
        ),
    )
```

The fallback media type above is appropriate only when the host knows its input is text; select the actual type for unknown binary formats. Parser provenance keeps absent upstream observations explicit. The [offline integration example](../examples/offline.py) also shows staged orchestrator updates; native preparation makes no model requests. Embedding/extraction need explicitly configured clients and policies. Hosts own downstream activation and withdrawal, and repeated execution after interruption remains possible.

## Filesystem and safe deletion

Filesystem capture excludes symlinks. It opens root components/descendants relative to retained directory descriptors with no-follow semantics, preventing later ancestor symlink substitution from escaping the registered root. Captures check source metadata before/after streaming and hash actual bytes, including reconciliation when size/mtime are unchanged. Traversal resumes by directory offsets; concurrent directory modifications may only appear next cycle.

Deletion requires completed inventory traversal **and** a targeted current absence check. Truncated/failed listing, root failure, forbidden reads, symlink changes and timeout are uncertainty, not proof of deletion. Failed captures retain retry state; a never-captured source that disappears records a loss issue rather than fabricated bytes. `revoke(source_id, key, *, context)` explicitly denies an observed live source without deleting upstream content or physically erasing captured history. Repeated revocation is idempotent for the existing live lifecycle. Historical denial is not lifted by recreation.

Filesystem protections rely on supported host descriptor/no-follow primitives. The SDK does not translate filesystem or S3 ACLs into end-user entitlements. Use the live authorizer and protect artifact storage separately.

## Durable stores, S3 and extension interfaces

Durability requires both `PostgresSyncStore(host_engine)` and a durable artifact store such as `FileArtifactStore(directory)`. A durable metadata store paired with a memory artifact store is rejected. File artifacts use tenant-scoped content addressing, bounded copying, SHA256, temporary files, file/directory fsync and atomic replacement. Reads verify tenant fingerprint, size and digest. Hash-based paths are isolation checks, not encryption. Hosts provision filesystem permissions, encryption, retention and backup; stored bytes can be sensitive.

Call `store.initialize()` explicitly during deployment, or apply the package [migration](../migrations/001_sources.sql). No constructor runs DDL. `LedgerSyncStore` can use an existing host ledger engine; the table still owns source metadata only. PostgreSQL transactions serialize short metadata operations per tenant/source using advisory locks; external I/O happens outside those transactions. Renewable leases/fences prohibit stale acceptance. Cursor progress cannot pass an unrecorded capture or durable retry. Crashes may leave unreferenced blobs; a blob alone is not accepted inventory. PostgreSQL keys over 1500 UTF-8 bytes fail explicitly and remain unresolved.

For S3, construct a host-configured boto3 client and inject `S3Connector(registration, client=...)` through `connectors={registration.id: connector}`. The host owns credentials, endpoint, retry/timeouts, TLS/encryption and the client's lifetime. No connector client is created implicitly. The adapter uses `list_objects_v2`, `head_object` and conditional `get_object`; it pins a HEAD-observed VersionId when available, verifies ETag/version/length and hashes returned bytes. ETag is not a content hash. Unversioned reconciliation rehashes content. List/HEAD timestamp precision can differ, and listing is not a point-in-time bucket snapshot. A 403 is never absence. The package's MinIO reference stack is the qualified service; evaluate other S3-compatible endpoints for these operations and semantics.

A custom connector supplies `registration`, `list_page(cursor, *, limit, directory="") -> ListingPage`, `capture(entry) -> iterable[bytes]`, and `exists(key) -> bool`; optional `prepare_capture(entry)` binds stronger validators before capture. False absence is a deletion risk, so raise on uncertainty. Artifact adapters supply `durable`, `put_stream(chunks, *, tenant_id, max_bytes) -> SourceArtifact` and `read(ref, *, tenant_id) -> bytes`. Metadata adapters must implement transactional `get`/`put`/`delete`/ordered `page`, claim/renew/release and fenced transactions with the actual atomicity guarantees. Declaring `durable=True` is a host contract, not an SDK durability test.

No SDK-wide close protocol is provided. Operations close their own directory descriptors and S3 response bodies. Hosts close injected service clients and dispose SQLAlchemy engines after their work completes.

## Verification and troubleshooting

Run from the repository root:

```sh
python -m pytest -c pyproject.toml packages/knowledge-sources/tests
python -m build --wheel --outdir dist/knowledge-sources packages/knowledge-sources
```

Default tests exercise local behavior and injected service responses. MinIO integration is explicitly enabled with `KDOCS_SOURCE_S3_INTEGRATION=1` and host-provisioned test configuration; do not point disposable tests at production buckets. For repeated partial reports, inspect failures/checkpoint, restore source availability and retry with a host backoff policy. For scope mismatch, use the original context or a new registration. For lease failures, bound blocking I/O relative to renewal rather than running concurrent workers on the same source. For a parser rejecting source artifact references, read this SDK's bytes explicitly: `SourceArtifact.size_bytes` is not the parser artifact-reader reference's `size` interface.
