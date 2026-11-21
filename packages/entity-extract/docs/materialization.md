# Protected graph write plans and recovery

`write` / `awrite` persist a complete immutable `WritePlan` before dispatching any
graph mutation. The protected plan includes the exact canonical extraction result,
manifest, mutation/result checksums, pinned baseline revision, operation IDs,
approval references, and partial-result opt-in. Graph operation markers remain the
authority for actual materialization. Metadata observations and coordinator state
do not establish graph writes or policy approval.

```python
from entity_extract.materialization import PostgresWritePlanStore
from entity_extract.writing import recover_write
from chunk_embed.provenance import ExecutionContext

plans = PostgresWritePlanStore(
    engine=existing_engine,
    tenant_id="tenant",
    authorize=host_plan_permission_check,
)
# Explicit installation: also creates the namespace-coordination table.
plans.initialize()
written = client.write(result, plan_store=plans, require_durable_plan=True)

# A fresh client can recover using only the protected plan ID and current context.
recovered = recover_write(
    fresh_client,
    written.plan_id,
    plan_store=plans,
    context=ExecutionContext(tenant_id="tenant", actor_id="current-actor"),
)
```

The same interfaces have memory and existing-host-ledger adapters. Memory is
nondurable, including the default per-client plan store. `WriteResult` reports
`plan_durable` and `coordination_durable`; require durable plan storage explicitly
when process-loss recovery is required. PostgreSQL initialization and packaged
`004_materialization.sql` are explicit; construction performs no schema writes.
`LedgerWritePlanStore` stores plans and decisions through the host's existing
`put_records` / `commit_claim` transaction and captured claim fences. Its explicit
initialization creates only its coordination table. No new approval authority or
source artifact store is created. Configure protected access and retention for
plan payloads, which contain original source text. They never enter audit telemetry.

A store's `get`, `accept`, `get_abandonment`, and `record_abandonment` recheck its
current host callback. Writer callbacks additionally recheck current graph access
and target-bound approval before dispatch, after audit/metadata I/O, and on every
resumed batch. Ordinary candidate persistence does not require human approval.
Incomplete results remain disabled unless explicitly opted in. A recovery of a
partial extraction also requires the current caller's explicit `allow_partial`.

## Namespace coordination

Memory coordination proves only local cooperation. Configured PostgreSQL/ledger
stores default to PostgreSQL session advisory locks and durable active-plan
reservations. The lock uses a dedicated unpooled connection to the same configured
database, avoiding starvation of the operational pool. Hosts using custom
connection creation can inject `PostgresNamespaceCoordinator(connector=...)` with
their existing auxiliary connector. Lock acquisition has a bounded timeout;
cancellation waits for the acquiring worker and releases any acquired lock.

All cooperating writers must use the same tenant/namespace coordinator. A lease
covers manifest planning and all bounded batches. A failed partial plan retains its
reservation across processes, allowing that exact plan to resume while preventing
another writer from consuming its pinned revisions. Successful authoritative
completion releases the reservation even if metadata persistence later fails.
A subsequent worker can also reconcile a completed reservation through graph
markers. No global transaction spans graph, plan store, metadata, and audit.
Out-of-band graph writes or connection failures may produce revision conflicts;
the SDK preserves the exact plan and refuses to silently rebase it.

The public coordinator interface is `acquire(namespace)` returning a lease with
`active_plan_id`, `reserve(plan_id)`, `complete()`, and `release()`. Host alternatives
retain their own lock/fence authority. An explicit `namespace` write option can
supply a stable host backend namespace; use the same value during recovery.
Default durable-adapter namespaces use adapter kind and graph name. Include endpoint
identity in an explicit host namespace when coordinating multiple installations.

## Failed acknowledgements and later observations

Exceptions expose `plan_id`, the exact `manifest` when available, `metadata`, actual
observed `receipts`, and plan storage state. A failed acknowledgement first records
an unknown observation; a readable matching graph marker can append a later applied
snapshot without turning the transport error into success. If permissions are lost
after a committed write, its observed receipt remains applied. Denial cannot make
an observed write unknown or erase it. Recovery uses the original mutation layout,
checksums and baseline and appends observations in an independent execution.

```python
try:
    client.write(result, plan_store=plans)
except Exception as failure:
    # Store these references in the host's protected operational recovery state.
    plan_id = failure.plan_id
    observed_receipts = failure.receipts
```

Metadata uses atomic bundle acceptance, including proposed/applied snapshot pairs.
A metadata outage cannot destroy the previously accepted plan or authoritative
graph marker. Synchronous stores, graph calls, coordination and audit checkpoints
are offloaded from the async event loop. No source text, vectors, provider request
bodies, credentials, or full mutation payloads are added to audit event details.

## Governed abandonment

A permanently failed or revoked plan need not reserve a namespace forever.
`abandon_write` / `aabandon_write` require an explicit current host
`graph_plan_abandon` authorizer. They reconcile every readable graph marker,
persist an immutable administrative decision bound to the exact manifest, retain
observed-prefix receipts and unobserved operation IDs, and release only that plan's
reservation. They never delete graph data, approve a claim, or run on a timer.
Future SDK resume of an abandoned plan is prohibited.

```python
from entity_extract.writing import abandon_write, reconcile_write

decision = abandon_write(
    client,
    plan_id,
    plan_store=plans,
    context=current_admin_context,
    reason_code="approval_revoked",
)
status = reconcile_write(
    client,
    plan_id,
    plan_store=plans,
    context=current_read_context,
)
```

If marker lookup itself fails, abandonment fails and retains recovery state.
An absent marker remains unobserved, not a fabricated failure. Already-dispatched
external requests may finish later; read-only reconciliation remains available
after abandonment and records the authoritative late receipt in its returned
observation. A later writer retains graph revision checks. The host must account
for unresolved external writes when choosing to abandon; abandonment is not a
distributed cancellation or a graph rollback.
