# ADR 0012: PostgreSQL-only checkpoint persistence

Date: 2026-11-21. Status: accepted by the user's selected architecture direction.

## Context

Audit checkpoints repeatedly submitted accumulated provenance through per-record
SQL in both the SDK and runtime adapters. This increased database round trips on
protected external-attempt and accepted-output paths. The user selected checkpoint
deepening and explicitly required PostgreSQL throughout, including tests, with
fresh development/test databases and no existing workbench-data migration.

## Decision

Keep full public provenance snapshots and the existing checkpoint interface.
Concentrate immutable acceptance in an optional PostgreSQL implementation shared
by neutral audit, chunk provenance and runtime adapters. Compare existing evidence
in bounded batches, insert only missing identities in consistent key order, and
validate winners after concurrent insert conflicts. Derive acceptance from the
current transaction on every call; keep no process-local persisted watermark.

Keep neutral audit, historical evidence and accepted application state inside one
authoritative transaction. Host staging never commits or closes its connection.
Retain tenant checks, imported-event policy, terminal-run protection, original
producer evidence, legacy serialization and runtime first-revision update events.
Batch limits cover row count, bind parameters and encoded payload bytes; an
indivisible record larger than the payload batch limit is submitted alone rather
than introducing a new public record-size restriction.

PostgreSQL is the only first-party relational implementation. Runtime requires an
explicit DATABASE_URL or injected PostgreSQL ledger. Remove embedded-database
fallbacks and port persistence tests to real PostgreSQL with disposable per-test
schemas. Expected search-projection accumulation uses session-local PostgreSQL
temporary rows, bounded row/byte limits and streaming reads; its engine remains
host-owned. This supersedes ADR 0008's portability-test allowance. Earlier research
and verification notes remain historical observations, not current setup guidance.

## Alternatives and consequences

Caller-managed deltas would shrink snapshots but expose persistence ordering and
rollback knowledge to every producer. A local acceptance watermark could skip
checks after rollback or miss conflicting replays. An asynchronous durability
queue could acknowledge evidence before the protected state commits. Those options
are rejected; this refactor reduces round trips without changing commitment.

Development and database tests now require PostgreSQL rather than a local embedded
substitute. Test roles require schema-creation privileges in an explicitly selected
disposable database. Existing databases/files are preserved, not opened or migrated.
Temporary projection accumulation reserves one dedicated unpooled PostgreSQL connection while active, using the ledger's existing auxiliary connector to avoid nested-read starvation of its operational pool.
These costs are accepted in exchange for exercising the actual locking, conflict
and transactional behavior used in deployment.

Statement-count regressions establish batching behavior; they do not establish
fleet throughput, availability, retention guarantees or a production capacity target.
