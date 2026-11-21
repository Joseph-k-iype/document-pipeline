# ARCH-05: protected graph materialization and durable recovery

Approved seams: SDK write/recovery, immutable plan stores, namespace coordinators,
governed abandonment, and authoritative reconciliation. TDD reference:
`/Users/josephkiype/.agents/skills/tdd/SKILL.md`.

## Behavior and ownership

`WritePlan` persists the exact full result, checksummed `BatchManifest`, bounded
mutations, baseline, operation IDs, approval bindings and partial-write choice
before any dispatch. Memory, PostgreSQL, and existing-host-ledger adapters accept
immutable plans; the latter retains `put_records` / `commit_claim` and captured
claim authority. PostgreSQL migrations are explicit (`004_materialization.sql`),
and no connection, model, graph or schema is initialized by core imports.

`recover_write` / `arecover_write` load the accepted plan with a fresh client and
current context. They revalidate native grounding, canonical IDs, exact result and
mutation digests, batch layout, graph capacity, current access and approval. Graph
markers remain authoritative, including after lost acknowledgements, metadata
failure and later observations. Responses and failures expose plan references,
manifest, actual observed receipts, separate metadata, and truthful durability /
acceptance state. A post-write denial retains its observed applied receipt rather
than turning it unknown. Unknown acknowledgements retain their immutable history;
a later observed marker appends an applied snapshot. No assertion promotion occurs.

Metadata proposals/observations use bounded atomic bundle acceptance, preserving
ordered immutable snapshots; graph, plan, audit and metadata stores do not form a
global transaction. Every synchronous graph/store/audit operation runs off the
async loop. Per-batch observation persistence avoids repeatedly accepting the
entire accumulated metadata envelope. Audit details include only IDs, checksums
and counts; protected full results and mutation payloads stay in the plan store.

Namespace coordinators hold a lease across planning and every bounded mutation.
PostgreSQL uses a dedicated unpooled connection against configured infrastructure,
so a pool of size one can still accept plans and metadata. Session advisory locks
survive reservation commits; durable active-plan reservations survive process
failure. Other cooperating writers cannot consume a partial plan's pinned
revisions. Cancellation waits for bounded acquisition and releases any acquired
lock. Memory coordination and the default plan store remain explicitly local and
nondurable. `require_durable_plan=True` fails before dispatch without durable storage.

Explicit host-authorized `abandon_write` reconciles markers, retains the immutable
plan, observed prefix and unobserved IDs, persists a decision, prohibits future
SDK resume, and releases only that reservation. No timer, graph deletion, approval
or rollback is implied. A failed marker read prevents abandonment. Read-only
`reconcile_write` remains available after abandonment, so already-dispatched late
receipts remain observable. Graph revision checks still fence later writers.

New `write_plan_store` / `write_coordinator` client attributes are supplied by
ARCH-02; this ticket modifies no client or runtime source. Write kwargs also accept
these adapters directly. Hosts retain source access, claim fences, graph and
approval authority. User configuration and recovery examples are in
`packages/entity-extract/docs/materialization.md`.

## TDD and verification

Red: the first public recovery test failed on the missing plan-store module. The
later governed-abandonment test failed on the absent lifecycle interface. Each
feature was then implemented through the approved public seam.

Green: **21 recovery tests** exercise all three stores, actual PostgreSQL and host
ledger, immutable conflicts, accepted-before-apply plans, fresh-client/store
restart, metadata failure after commit, two contiguous competing writers, partial
reservation recovery, post-commit permission loss, revoked approvals, governed
abandonment, late unknown receipts, stale host claims, last-moment admission after
audit I/O, single-slot pools, and memory/PostgreSQL cancellation cleanup.

The existing real graph qualification suite also passes: **6 passed** across
FalkorDB `:16379` and isolated Neo4j `:17687`, using unique disposable graph
namespaces. Combined focused verification: **25 passed**, 3.95 seconds. Ruff,
formatting and mypy pass for the two SDK modules and recovery tests.

Merged integration `faaa150` in commit `9d3c28c`, including ARCH-02/07/08. The
complete entity SDK suite with real graph opt-in passed: **204 passed**, five
existing SWIG warnings, 29.04 seconds. This includes all 21 recovery cases and all
six real graph cases. Final host policy callbacks were also offloaded; the 21
recovery cases passed again after that final adjustment. Namespace contention now
runs identically on memory, PostgreSQL, and host-ledger plan stores.

## Limits

No throughput or fleet-availability claim is made. Cooperating writers must share
the namespace coordinator. Out-of-band writes and lost lock connections can
produce safe revision conflicts rather than silent rebasing. Administrative
abandonment cannot cancel an already-dispatched database request; unresolved
operation IDs remain explicit and late receipts can still be reconciled.
Default memory artifacts cannot survive process loss. Full source-bearing plans
require the host's protected storage/access/retention policies.

New ARCH-09 schema contracts: `WritePlan`, `PlanAbandonment`,
`PlanReconciliation`; `BatchManifest` is re-exported from its existing writing
import path. No master tracker changes were made in this worktree.
