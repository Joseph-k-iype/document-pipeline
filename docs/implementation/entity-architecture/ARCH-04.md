# ARCH-04: indexed metadata and atomic acceptance

Approved seams: `MemoryMetadataStore`, `PostgresMetadataStore`, and
`LedgerMetadataStore` public acceptance, query, history, and lineage interfaces.
TDD reference: `/Users/josephkiype/.agents/skills/tdd/SKILL.md`.

## Behavior

`put_bundle(bundle, expected_revisions=None)` validates all schemas, tenant scope,
authorizations, immutable identities, ordered revisions, predecessors, and CAS
expectations before accepting the whole bundle. It returns the validated bundle.
An explicit expected-revision mapping binds the first new snapshot of each logical
identity; subsequent snapshots in the batch advance from that snapshot. Identical
immutable retries retain the original stored payload. The existing `put` delegates
to this interface.

Memory acceptance publishes only after validation under its lock. PostgreSQL uses
one transaction, sorted logical-history advisory locks, head CAS, and the existing
bounded immutable bulk-acceptance primitives. Host-ledger acceptance submits all
snapshots, heads, indexes, and CAS checks through its existing `put_records` or
`commit_claim` transaction; host fencing remains authoritative. No distributed
transaction or graph-write guarantee is implied.

Lineage indexes declared reference fields, shared scoped references, logical
identity/snapshot associations, and explicit bundle edges. It resolves historical
snapshots without querying an arbitrary first 1,000 current rows. Traversal is
bidirectional and bounded by depth and visited graph identities. `truncated`
reports reached limits; `unresolved_references` reports identities for which no
stored snapshot was resolved. Unknown external references remain unknown.
`reference_ids` includes only resolved, currently authorized snapshot/logical IDs.
A reached denied record fails the entire read, including directly referenced known
records outside the traversal depth, so a partial response cannot disclose IDs.

Queries filter by record type before pagination and order by canonical snapshot
ID across all three adapters. Durable host keys longer than the host's physical
limit use deterministic hashes; canonical IDs and immutable payloads remain intact.

## Explicit migration

Apply packaged `migrations/002_indexed_lineage.sql` after version 1, or explicitly
call `PostgresMetadataStore.initialize()`. Initialization creates missing indexes
and backfills declared field references from existing snapshots. Host ledgers can
explicitly call `LedgerMetadataStore.initialize()` to backfill their index records.
Old bundle-only edges were never retained by the previous implementation and
cannot be reconstructed; replay those bundles idempotently to install their links.
No schema initialization occurs on construction. PostgreSQL is required for the
relational adapter. Memory remains nondurable. SDK async callers must offload
these synchronous interfaces; ARCH-02 and ARCH-05 integrate bounded acceptance.

## Evidence

Red: public conformance tests initially failed on missing `put_bundle`; a later
long-identity test exposed the host key limit, and equivalent mapping-order replay
exposed overly strict PostgreSQL payload-string comparison. Each was fixed at the
public adapter seam.

Green: 33 adapter-conformance cases cover all three adapters, including actual
PostgreSQL and the host PostgreSQL ledger: ordered revisions, rollback, whole-batch
revalidation, filtered pagination, 1,007 stored snapshots with historical lineage,
explicit edges, bounded traversal, denied neighbors, concurrent CAS with rollback
of the losing prefix, long canonical IDs, equivalent immutable replay, scoped reference authorization, and nested metric/stage
references.

After merging integration tip `24ae8b2` (including ARCH-01), focused adapter, metadata,
safety, runtime-integration, and shared-metadata regressions passed: **65 passed**,
5 existing SWIG deprecation warnings, 15.96 seconds. Ruff checks and formatting
passed for all changed Python files; mypy passed for all five changed SDK modules.
Memory traversal sampling was then made deterministic and its 11 conformance
cases were rerun successfully.

Limits: synchronous interfaces require bounded off-thread orchestration; no throughput
claim is made. The host ledger deliberately retains its authoritative per-record
transaction machinery rather than bypassing audit/claim checks for bulk SQL.
Unresolved source references are deliberately omitted from `reference_ids`, replacing
the former permissive behavior; the legacy safety test now checks the explicit
unresolved coverage flag.
