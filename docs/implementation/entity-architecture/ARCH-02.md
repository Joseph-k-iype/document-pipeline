# ARCH-02 — bounded, resumable extraction

Requirement: [A2](spec.md#a2-bounded-resumable-execution). Approved seams: extraction,
batch iteration, checkpoint acceptance/restart, and runtime injection. Based on
ARCH-01/03/04; merged current integration `20affaf` before final verification.

## Delivered

- Independent windows actually overlap at the configured limit, with source-order
  merging. Candidates, support assessments, optional ontology selections and audit
  sessions belong to their window. Custom completion fanout is serial within one
  window so it cannot race that window's audit snapshot.
- `execution.ExecutionBudget` owns one shared attempt/tool/deadline governor and
  provider semaphore. Mandatory worst-case transport capacity is reserved before
  optional repair; in-flight retry capacity stays reserved until completion.
  Completed/failed windows release unused reservations. Fatal policy, conflict,
  audit and global-budget failures cancel and drain siblings; actual completed and
  unknown receipts remain in returned failure evidence.
- Typed `AcceptedWindow` snapshots bind source generation/digest, exact original
  admitted ranges, separate source context dependencies, accepted canonical values,
  assessments, contexts, concise actions and original producer provenance. Completed
  deep windows resume in a fresh client without verification/critique calls. Their
  spans, identity mappings and full payload checksums are revalidated before reuse.
- Memory, explicit PostgreSQL and host-ledger adapters return the first immutable
  winner. Competing clients use that winner instead of their local losing values.
  PostgreSQL construction performs no DDL; `initialize()` and packaged
  `003_windows.sql` are explicit. Host reads and accepts recheck the captured claim;
  current policy checks also run on the event-loop thread before/after IO.
- Metadata uses ARCH-04 atomic `put_bundle`, retaining explicit edges. Synchronous
  storage/audit work runs on a bounded execution-owned executor. Audit sessions
  persist independent immutable snapshots and adopt durability only after an
  acknowledgement. Abandoned backend IO may still finish; it never mutates live
  session state or upgrades checkpoint producer audit durability. Cleanup and sync
  deadlines do not wait for the default event-loop executor to drain.
- Runtime SDK extraction supplies host checkpoint acceptance under the existing
  ledger/admission/fence and carries original prepare provenance into the rich
  outcome. Legacy runtime extraction and ARCH-03 rich artifact acceptance remain.
  Batch items get independent child executions even with a caller-supplied context.
- Cache identity includes actual prompt/schema content, RDF bytes, selected context,
  model/configuration and policy inputs. Unversioned extensions disable reuse.
  A declared extension revision must cover full behavior/configuration; optional
  `configuration_digest` and `cache_identity` are also bound. The shipped RDF
  retriever declares algorithm/index/RDF revision identity.
- Provider numeric usage rejects negative, nonfinite and Boolean measurements,
  invalid names, oversized numeric catalogs and nonfinite aggregation. Nonnumeric
  detail objects remain outside the numeric usage projection. Write plan/coordinator
  constructor slots are supplied for ARCH-05, with no eager writer imports.

## Red → green evidence

The barrier-controlled first test timed out with sequential windows, then passed
with actual bounded overlap. Fresh-client deep recovery initially called verify
and critique again, then passed with zero new calls. The supplied batch context
initially reused one run ID, then passed with independent item contexts. Adapter
restart checks initially failed on missing PostgreSQL/ledger implementations,
then passed against all three adapters. Cancellation initially lacked typed
cancellation metadata; it now preserves completed and unknown receipts plus a
cancelled KG execution. Slow audit IO initially escaped as a timeout and forced
sync executor drain; bounded owned IO now returns within the total deadline.
Invalid numeric usage originally disappeared or produced the wrong failure; all
four invalid classes now raise the SDK validation failure. Built-in ontology
retrieval initially disabled cache reuse and now resumes under its explicit
version declaration.

Additional public checks cover per-window critique assessments, mandatory retry
capacity under optional repair pressure, actual attempt receipts under custom
fanout, CAS competition, source/context corruption, retained repair assessments,
stale host claims, current read denial, and event-loop responsiveness with slow
storage/audit sinks. The runtime integration check observes a typed accepted
window through the host ledger interface.

## Verification

- Broad check after integration merge:
  `python3 /tmp/entity-arch-test.py packages/entity-extract/tests tests/test_runtime_partial_extraction.py tests/test_extraction.py tests/test_extraction_windows.py -q`
  — **190 passed, 6 skipped**, 5 existing SWIG deprecations.
- Final focused check after terminal window-audit handling:
  `python3 /tmp/entity-arch-test.py packages/entity-extract/tests/test_execution.py packages/entity-extract/tests/test_checkpoint_storage.py packages/entity-extract/tests/test_recovery.py packages/entity-extract/tests/test_integration_contracts.py -q`
  — **40 passed**, 5 existing SWIG deprecations.
- Ruff checks/format on changed Python paths; mypy on seven changed source modules
  — passed. Offline `examples/checkpoints.py` reports **4 initial calls, 0 resume
  calls**, explicitly demonstrating mechanics rather than model quality.

No throughput or semantic-quality benchmark is claimed. Uncancellable external IO
can complete after caller timeout and requires authoritative acceptance recovery.
Custom extensions remain trusted host code, not a Python security sandbox. Schema
exports, full-suite qualification and final review remain ARCH-09.
