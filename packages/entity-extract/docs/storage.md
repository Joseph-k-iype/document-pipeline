# Storage and recovery setup

Constructing an SDK storage adapter performs no schema initialization. Reuse the
host's configured PostgreSQL engine and initialize deliberately, using the host's
migration authority. Memory stores remain useful for local runs and have
`durable=False`.

```python
from entity_extract import ExtractionClient
from entity_extract.checkpoints import PostgresCheckpointStore
from entity_extract.postgres import PostgresMetadataStore

# existing_engine, provider, policy and these authorization callbacks are host-owned.
metadata = PostgresMetadataStore(
    engine=existing_engine,
    tenant_id=tenant_id,
    authorize=authorize_metadata,
)
windows = PostgresCheckpointStore(
    engine=existing_engine,
    tenant_id=tenant_id,
    authorize=authorize_checkpoint,
)
metadata.initialize()
windows.initialize()
client = ExtractionClient(
    provider=provider,
    policy=policy,
    metadata_store=metadata,
    checkpoint_store=windows,
)
```

For SQL-managed setup, apply metadata migrations [001](../migrations/001_metadata.sql)
and [002](../migrations/002_indexed_lineage.sql), and completed-window migration
[003](../migrations/003_windows.sql). `PostgresMetadataStore.initialize()` also
backfills references recoverable from old snapshots; bundle-only edges discarded
by older producers require replaying the original bundle. Current immutable
payloads are never rewritten. Filtered `query` uses bounded limit/offset pages;
`lineage(subject_id, max_depth=..., max_nodes=...)` reports truncation and unresolved
references rather than claiming a complete corpus traversal.

For an already initialized runtime ledger, use `LedgerMetadataStore` from
`entity_extract.ledger` and `LedgerCheckpointStore` from
`entity_extract.checkpoints`. Both take the existing ledger, `tenant_id`, `actor`,
current `authorize` callback and optional captured `claim`. They use the ledger's
acceptance/CAS and fencing authority; they do not create a second approval store.
The runtime SDK path wires these adapters itself. Retain current permission and
claim checks on protected reads as well as acceptance. Do not share a mutable
thread-local request session as a storage callback.

A completed-window checkpoint contains exact accepted candidates, support
assessments, admitted spans, context dependencies and original producer evidence.
A fresh client with the same configured store may reuse those records after
current authorization and identity checks. This skips provider work only when all
required source/configuration/context pins remain valid. A durable checkpoint does
not prove its audit bundle is durable; each audit receipt retains its own observed
state. Current consumer execution and usage remain separate from the producer.

Metadata `put_bundle` accepts all immutable records and explicit lineage edges
atomically within its backend transaction. A failed record or revision check
rejects the bundle. Graph commits use separate receipts and recovery boundaries;
see [graph materialization](materialization.md).

The metadata `authorize(action, subject)` callback receives each typed metadata
record for `write`, and each actual `chunk_embed.provenance.ProvenanceEdge` for an
explicit bundle-edge `write`. An edge has `parent_id`, `child_id`, and `relation`;
it has no record identity or independent tenant grant. Its namespace is the trusted
store tenant. The host must authorize the exact edge endpoints and relationship.
Returning false for `write` rejects all mutations, including edge-only bundles.
All record and explicit-edge checks finish before any batch mutation is accepted;
a denied edge rejects accompanying records as well. Existing scope-level reads
still pass `None`, and protected reference reads pass typed lineage references.
