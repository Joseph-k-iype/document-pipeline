# Entity SDK architecture implementation

Status: implemented and verified, 2026-11-21. All local tickets are closed;
[verification](verification.md) records configured checks and remaining test skips.

Origin: the eight opportunities in the architecture review accepted by the user.
The user authorized planning, implementation, testing, and repository-local tickets.
Integration branch: `codex/entity-architecture`. Baseline: `aaa2ba2`.

## Preserved invariants

Retain independent SDK ownership and no reverse dependencies. Original source
spans and generation-bound IDs remain canonical. Generated summaries never become
source evidence. Host permissions, artifact access, ledger acceptance, fencing,
review, publication, and graph receipts retain their authorities. Assessments and
resolution proposals never approve claims. Recheck permissions for attempts,
reuse, acceptance, reads, and writes. No implicit models, tokenizers, remote calls,
schema initialization, or new workbench behavior. PostgreSQL is the only durable
relational adapter (including tests); memory remains explicitly nondurable.
Honor ADRs 0008–0012, including PostgreSQL checkpoint deepening.

## Requirements and approved test seams

### A1. Shared metadata convergence

Extraction accepts the shared `UserFeedback`, `RunIssue`, and `StoreKeyMap`
contracts owned by chunk-embed, retaining identities, typed scoped references,
supersession, and current authorization. Previously serialized extraction 1.0
records remain readable without rewriting immutable payloads. Explicit legacy
projections retain historical record names, including `run_issue`; canonical
shared issues use `_run_issue`. New source-compatible names must distinguish
legacy projections from shared contracts. Mixed-version bundles report the
appropriate schema version. All 21 requested semantic record categories and
`chunck_vector` input compatibility remain available. Test public bundles,
lifecycle recording, serialization, and source-to-extraction composition.

### A2. Bounded, resumable execution

Built-in strategies execute independent windows concurrently up to the configured
limit, with deterministic result/coverage ordering. Keep per-window candidate and
assessment state isolated; preserve mandatory-stage transport reserves, global
attempt/tool/deadline limits, cancellation, exact grounding, and live permission
checks. Add typed accepted-window checkpoints with memory, PostgreSQL, and host
ledger adapters; immutable first acceptance wins, conflicting identities reject,
and reused results retain original producer evidence. The runtime SDK path uses
host-owned checkpoint acceptance/fences. Restart with a fresh client resumes
completed windows without fabricated calls. Storage work does not block the
async event loop. Test client extraction/batches and adapter acceptance/restart.

### A3. Rich accepted runtime outcomes

Retain the complete SDK result as a host artifact linked to the accepted candidate
and metadata. Compatibility projections remain available, preserve every mention
and relationship support span, and populate coverage/ontology/assessment fields
where equivalent contracts exist. No lossy projection before rich acceptance.
Legacy behavior stays compatible; cache reuse and retries read the accepted
winner under current permissions. Test runtime extraction and artifact reload.

### A4. Corpus-scale metadata storage

Memory, PostgreSQL, and host-ledger adapters share filtered pagination, revision
history, CAS, and authorization semantics. Indexed lineage uses explicit references
and edges, includes immutable historical snapshots when reached, and finds roots
beyond the first 1,000 records. Depth/node budgets bound traversal and report
truncation honestly. No unauthorized neighbor or reference is exposed. Add atomic
metadata bundle acceptance, validating all records before commit, with explicit
backend semantics; replace synchronous per-record loops in async processing with
bounded off-thread acceptance. Test public storage conformance, >1,000 rows,
denied neighbors, old revisions, pagination, rollback, concurrent CAS, and
event-loop responsiveness. Preserve current host transaction authority.

### A5. Durable graph materialization recovery

Persist an exact checksummed batch manifest before a graph mutation and expose it
on success/failure. Recovery loads the same plan after process loss, consults
authoritative graph markers, and appends actual metadata observations. Recheck
permissions/approval bindings on every resumed batch. Provide host-owned namespace
coordination to avoid interleaving pinned multi-batch revisions; do not imply a
distributed graph/metadata transaction. Preserve bounded mutations, no implicit
promotion, and partial writes disabled by default. Test writer plus memory and
real graph adapters, lost acknowledgements, metadata failure, and contention.

### A6. Dependency-scoped incremental reprocessing

Record source-window/context dependencies and plan changes using exact section
content fingerprints. Reuse only computation whose source, context, strategy,
model/prompt, ontology/class scope, reference data, and policy inputs remain valid.
Rebind and revalidate source spans to the new generation; never transplant old
canonical entity/assertion IDs. Include cross-window dependencies in invalidation.
Expose reviewable supersession/removal proposals; never delete/promote claims
automatically. Preserve coarse full invalidation when dependencies are unknown.
Test public planning/execution with local edits, shifted offsets, distant support,
changed vocabulary/model/context, and removed evidence.

### A7. Reproducible semantic qualification

Provide typed versioned reviewed datasets, strategy/configuration variants,
deterministic experiment execution, separate extraction/retrieval-evidence/answer
scorecards, denominators/failures, quality slices, actual usage/timing, and explicit
acceptance thresholds. Qualification fixtures cover negation, Unicode/repetition,
multi-span/distant evidence, temporal precision, and vocabulary modes. Labels are
reviewable; synthetic/offline checks establish mechanics rather than real model
quality. Host-provided scorers/judges retain their own governed external-call
evidence. Compare joint/staged/deep under identical inputs without automatic model
selection. Test public experiment execution and pinned dataset/variant changes.

### A8. Portable downstream GraphRAG projections

Implement a separate downstream module using stable extraction/evidence mappings,
with two concrete consumers: the existing host candidate/evidence path and a
documented GraphRAG table interchange export. Keep core dependencies lightweight;
exports are deterministic typed data, not implicit framework initialization.
Preserve source text permissions, all spans, source versions, and provenance;
derived retrieval structures must be explicitly identified and cannot approve
claims. Support stale projection checks, bounded entity neighborhoods, and
evidence-preserving round trips. Communities, summaries, and answering remain
downstream, consistent with ADR 0012. Document supported interchange scope and
verify against official primary documentation; do not claim general framework
compatibility. Test both consumers, source coverage, invalidation, and denied reads.

## Delivery

Each ticket records red/green checks and merged commit. Update SDK documentation,
examples, glossary/ADRs where new domain concepts require them, and generated
schemas after contracts stabilize. Run focused tests first, then full configured
PostgreSQL suite, lint, type checks, and package build/import checks. Run the
code-review skill against baseline and fix review findings before closing all
tickets. No benchmark or semantic-quality claim without measured evidence.
