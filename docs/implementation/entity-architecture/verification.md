# Architecture verification

Baseline `aaa2ba2` captures the prior source. New checks and red/green outcomes
are appended per ticket; prior SDK verification logs are historical evidence.

## ARCH-01 — shared metadata convergence

Merged `90b7ddc` from `codex/arch-01` with integration merge `5b6ebcd`.
[Ticket evidence](ARCH-01.md) records vertical red/green development and checks.

Integration verification: `.venv/bin/python /tmp/entity-arch-test.py packages/entity-extract/tests -q`
— **83 passed, 6 skipped**, 5 pre-existing SWIG deprecation warnings, 3.52s.
The helper supplies configured PostgreSQL privately. Skips are graph integration
cases requiring explicit graph test configuration. No unrelated untracked files
were staged. ARCH-01 is closed; ARCH-02 and ARCH-05 still await ARCH-04.

## Graph adapter baseline after ARCH-04

`ENTITY_EXTRACT_INTEGRATION=1 .venv/bin/python /tmp/entity-arch-test.py packages/entity-extract/tests/test_graph_backends.py -q`
— **6 passed**, against the existing local FalkorDB endpoint and an isolated
Neo4j 5.26.0 Community container. Each case creates and removes its own namespace.
These checks establish adapter compatibility before ARCH-05; materialization
recovery must be rechecked after that ticket. The temporary Neo4j instance has
usage reporting disabled and is removed at final cleanup.


## ARCH-03 — rich accepted runtime outcomes

Merged `bd86cdd` from `codex/arch-03` with integration merge `f09f9e4`.
[Ticket evidence](ARCH-03.md) records red/green checks at the accepted artifact and
compatibility projection interfaces.

Integration verification: `.venv/bin/python /tmp/entity-arch-test.py packages/entity-extract/tests tests/test_runtime_partial_extraction.py tests/test_document_stages.py -q`
— **103 passed, 6 skipped**, 5 pre-existing SWIG deprecation warnings, 21.86s.
The configured PostgreSQL helper remained in use. ARCH-03 is closed; ARCH-07 and
ARCH-08 are now ready. No unrelated untracked files were staged.

## ARCH-04 — indexed metadata and atomic bundle acceptance

Merged `28b32ef` from `codex/arch-04` with integration merge `f0878ed`.
[Ticket evidence](ARCH-04.md) records adapter red/green acceptance, lineage,
authorization, rollback, pagination, historical revisions, and concurrent CAS.

Integration verification: `.venv/bin/python /tmp/entity-arch-test.py packages/entity-extract/tests -q`
— **123 passed, 6 skipped**, 5 pre-existing SWIG deprecation warnings, 21.10s.
The configured PostgreSQL helper remained in use. The merge was conflict-free and
retains shared `metadata_references` authorization. ARCH-04 is closed; ARCH-02 and
ARCH-05 are now ready. No unrelated untracked files were staged.

## ARCH-07 and ARCH-08 — qualification and downstream projections

Merged `181b1a6` from `codex/arch-07` at `4db47e7` and `5268e02` from
`codex/arch-08` at `3a5db55`. Both merges were conflict-free.
[ARCH-07 evidence](ARCH-07.md) records pinned experiment, category scoring,
denominator, drift, and atomic evaluation acceptance checks.
[ARCH-08 evidence](ARCH-08.md) records both projection consumers, exact support,
deterministic round trips, drift, bounds, and current-permission checks.

Combined integration verification: `.venv/bin/python /tmp/entity-arch-test.py packages/entity-extract/tests -q`
— **153 passed, 6 skipped**, 5 pre-existing SWIG deprecation warnings, 21.77s.
The configured PostgreSQL helper remained in use. ARCH-07 and ARCH-08 are closed;
ARCH-09 remains blocked on ARCH-02, ARCH-05, and ARCH-06. No unrelated untracked
files were staged.

## ARCH-02 — bounded concurrent resumable extraction

Merged `234a897` from `codex/arch-02` with integration merge `0501455`.
[Ticket evidence](ARCH-02.md) records bounded overlap, mandatory budget reserves,
window checkpoint winner/restart semantics, host fencing, current authorization,
and off-thread atomic acceptance.

Integration verification: `.venv/bin/python /tmp/entity-arch-test.py packages/entity-extract/tests tests/test_runtime_partial_extraction.py tests/test_document_stages.py -q`
— **190 passed, 6 skipped**, 5 pre-existing SWIG deprecation warnings, 40.51s.
The configured PostgreSQL helper remained in use. The merge was conflict-free.
ARCH-02 is closed; ARCH-06 is now ready. ARCH-09 remains blocked on ARCH-05 and
ARCH-06. No unrelated untracked files were staged.

## ARCH-05 — durable graph materialization recovery

Merged `aa5508a` from `codex/arch-05` with integration merge `d488dc6`.
[Ticket evidence](ARCH-05.md) records immutable protected plans, authoritative
receipt recovery, namespace coordination, abandonment, actual graph adapters,
and current policy/approval rechecks.

Integration verification: `ENTITY_EXTRACT_INTEGRATION=1 .venv/bin/python /tmp/entity-arch-test.py packages/entity-extract/tests -q`
— **204 passed**, no skips, 5 pre-existing SWIG deprecation warnings, 29.60s.
This includes all six real FalkorDB/Neo4j conformance cases and all 21 recovery
cases, with configured PostgreSQL supplied by the helper. The merge was
conflict-free. ARCH-05 is closed; ARCH-09 still awaits ARCH-06, schema/documentation
qualification, and final review. No unrelated untracked files were staged.

## ARCH-09 — initial delivery slice (not closed)

Merged `ffb2497` from `codex/arch-09` with integration merge `b1fb390`.
[Delivery evidence](ARCH-09-delivery.md) describes initial documentation,
explicit schema exports, and the offline materialization example. This slice adds
no SDK runtime behavior and does not close ARCH-09.

Integration checks regenerated **65 JSON schemas** into
`/tmp/entity-arch-09-merge-schemas`; every generated JSON file matched its checked-in
counterpart byte-for-byte. The offline materialization example completed with
one observed receipt, zero reapplied mutations, `plan_durable=false`, and
`coordination_durable=false`. Protected example artifacts were written only to
`/tmp/entity-arch-09-merge-example`. ARCH-06 contract exports, full configured
verification, formal code review and review fixes remain pending. No unrelated
untracked files were staged.
## Broad service-enabled preflight

After ARCH-05, with ARCH-09 documentation only subsequently merged:
`KDOCS_INTEGRATION=1 ENTITY_EXTRACT_INTEGRATION=1 .venv/bin/python /tmp/entity-arch-test.py -q`
— **1,267 passed, 8 skipped, 3 failed**, 322.37s. All failures are the existing
Jena compatibility path importing nonexistent `entity_extract.runtime` modules.
The fake executable egress-denial case and two real pinned Jena cases reproduce
the defect. They are assigned to the final review-fix implementer; this is not a
passing release check. The final suite must rerun after this repair and ARCH-06.


## Initial known corrections — Jena execution and failed judge evidence

Merged `d0bf2c3` from `codex/arch-review-fixes` with integration merge `9a73ea9`.
[Correction evidence](review-fixes.md) records the real-Jena worker and
multi-scorer failure red/green checks. SDK Jena execution now receives explicit
host artifact/executor factories; observed failed evaluation evidence survives
under current authorization without inventing a completed EvalRun.

Integration-focused verification:
`.venv/bin/python /tmp/entity-arch-test.py packages/entity-extract/tests/test_experiments.py packages/entity-extract/tests/test_integration_contracts.py -q`
— **26 passed**, 5 pre-existing SWIG deprecation warnings, 4.02s.
The merger did not alter the shared virtual environment. Root integration must
refresh workspace packages before its installed-worker Jena and full configured
checks; those checks remain pending. Formal standards/spec review and ARCH-06
remain pending, and ARCH-09 is not closed. No unrelated untracked files were staged.

## ARCH-06 — dependency-scoped incremental reprocessing

Merged `102f53a` from `codex/arch-06` with integration merge `00363fc`.
[Ticket evidence](ARCH-06.md) records exact structural/range mapping, source-bound
rebinding and new identities, dependency invalidation, conservative fallbacks,
current permissions, host captured-plan execution and reviewable changes.

Integration verification: `.venv/bin/python /tmp/entity-arch-test.py packages/entity-extract/tests tests/test_reprocessing.py tests/test_runtime_partial_extraction.py -q`
— **222 passed, 6 skipped**, 5 pre-existing SWIG deprecation warnings, 55.15s.
The configured PostgreSQL helper remained in use. Graph cases require explicit
live-backend opt-in; no new graph behavior is part of this ticket. The merge was
conflict-free. ARCH-06 is closed. ARCH-09 still awaits final contract exports,
full configured qualification, formal standards/spec review and review fixes.
No unrelated untracked files were staged.

## ARCH-09 — final delivery contracts (not closed)

Merged `7339c02` from `codex/arch-09` with integration merge `ca47bf3`.
[Delivery evidence](ARCH-09-delivery.md) now includes all six incremental contracts,
seven offline examples, runtime JSON artifact validation, and required formatting.
No SDK runtime behavior changed in this documentation/schema slice.

Integration regeneration produced **71 JSON schemas** in
`/tmp/entity-arch-09-final-merge-schemas`; all generated JSON files matched their
checked-in counterparts byte-for-byte. ARCH-09 remains open until formal
standards/spec reviews, correction integration and full configured qualification
finish. The separate cancellation correction was not merged during this operation.
No unrelated untracked files were staged.

## Cancellation-safe materialization cleanup corrections

Merged `5b2c9a5` from `codex/arch-review-fixes` with integration merge `b8af96c`.
[Correction evidence](review-fixes.md) records public regressions observed red for
repeated cancellation during namespace acquisition and queued writer release.
One owned cleanup task now protects the eventual release before cancellation
propagates; no lease-release retry or extra graph mutation is introduced.

Integration verification:
`ENTITY_EXTRACT_INTEGRATION=1 .venv/bin/python /tmp/entity-arch-test.py packages/entity-extract/tests/test_materialization_recovery.py packages/entity-extract/tests/test_graph_backends.py -q`
— **30 passed**, no skips, 5.19s. This includes all six real FalkorDB/Neo4j graph
cases, real PostgreSQL advisory-lock cancellation, and both new public cancellation
regressions. Formal review, full configured verification and package qualification
remain pending; ARCH-09 stays open. No unrelated untracked files were staged.

## Formal review corrections — lineage authorization and failed scorer metadata

Merged `2b92b67` from `codex/arch-review-fixes` with integration merge `0a85795`,
including shared accepted-window reconstruction `ee2b171`.
[Correction evidence](review-fixes.md) records explicit edge-write authorization
across all three stores and retained metadata-only scorer evidence under current
failure-read authorization. Public contract shapes remain unchanged.

Integration-focused verification:
`.venv/bin/python /tmp/entity-arch-test.py packages/entity-extract/tests/test_storage_conformance.py packages/entity-extract/tests/test_experiments.py packages/entity-extract/tests/test_checkpoint_storage.py packages/entity-extract/tests/test_incremental.py packages/entity-extract/tests/test_recovery.py -q`
— **92 passed**, no skips, 18.68s, against configured PostgreSQL/host adapters.
ARCH-09 remains open for the final full configured run, installed-package checks
and reviewer confirmation. No unrelated untracked files, including root
`review.md`, were staged.

## Final integration qualification and ARCH-09 closure

Final code merge `0a85795` includes all eight architecture changes and all formal
review corrections. The full run used documentation/evidence tip `3772a3b` with
the same source, freshly rebuilt installed SDK/runtime wheels, and configured
PostgreSQL, FalkorDB and the task's isolated Neo4j 5.26.0 Community instance.

`KDOCS_INTEGRATION=1 ENTITY_EXTRACT_INTEGRATION=1 .venv/bin/python /tmp/entity-arch-test.py -q -ra`
— **1,302 passed, 8 skipped, 5 existing SWIG deprecation warnings**, 356.46 seconds,
exit 0. The helper sets the configured PostgreSQL URL privately and selects
workspace source through `PYTHONPATH`; root pytest configuration provides isolated
test schemas. Isolated workers also have refreshed installed wheels available.
All six real FalkorDB/Neo4j adapter cases passed. The runtime ontology worker cases,
including real pinned Jena execution, passed.

To repeat without the temporary helper, configure `KDOCS_TEST_POSTGRES_URL` with
the existing test database and the graph endpoints documented by the SDK, then run:

```sh
KDOCS_INTEGRATION=1 ENTITY_EXTRACT_INTEGRATION=1 PYTHONPATH=src:tests:packages/entity-extract/tests:packages/entity-extract/src:packages/chunk-embed/src:packages/document-parser/src:packages/monitoring-audit/src .venv/bin/python -m pytest -c pyproject.toml -q -ra
```

Refresh installed workspace wheels first when testing isolated runtime workers.

The eight skips are explicit remaining infrastructure/configuration gates:

- One artifact deletion case needs reference MinIO credentials in its test environment.
- One separate Jena CLI smoke case needs `KDOCS_JENA`; the runtime worker Jena cases ran.
- Two object-store cases require their explicit compose-profile test configuration.
- Four provider/workflow cases require the official Temporal test server and/or
  `KDOCS_TEMPORAL_INTEGRATION=1` plus reference stores.

Required static checks on final source:

```sh
.venv/bin/ruff check src tests packages/chunk-embed packages/document-parser packages/monitoring-audit packages/entity-extract scripts/export_entity_extract_schemas.py
.venv/bin/ruff format --check src tests packages/chunk-embed packages/document-parser packages/monitoring-audit packages/entity-extract scripts/export_entity_extract_schemas.py
.venv/bin/mypy src/knowledge_docs packages/chunk-embed/src/chunk_embed packages/document-parser/src/document_parser packages/monitoring-audit/src/monitoring_audit packages/entity-extract/src/entity_extract
```

All pass: **362 files formatted**, **179 source files type-checked**. No broad
formatting changes were made to unrelated historical research notes.

Build and installed-artifact checks:

- `python -m build --outdir /tmp/entity-arch-dist packages/entity-extract` builds
  both sdist and wheel (wheel from sdist) using isolated Hatchling 1.33.0.
- `python -m build --wheel --outdir /tmp/entity-arch-dist .` builds the host wheel.
- Fresh wheels installed into the normal test environment before the full run,
  and into `/tmp/entity-arch-install`, a clean core-only environment. All five
  package imports resolve from site-packages. Import checks find all four packaged
  SQL migrations and 23 wire metadata types covering the 21 requested categories;
  Neo4j, FalkorDB, SQLAlchemy, Maplib and PyOxigraph are not initialized by core imports.
- All seven examples pass using the clean installed environment with empty
  `PYTHONPATH`: pipeline, lifecycle, checkpoints, materialization, projections,
  qualification and incremental reprocessing. Fresh-client checkpoint recovery
  reports zero new calls; materialization reports zero reapplied mutations.
  The qualification example reports 36 fixture outcomes, six mechanical thresholds
  met, `qualified=false`, and `usage_complete=false`.
- Exported all **71 schemas** again from final workspace source; filenames and
  bytes match checked-in schemas, and system Python's Draft202012Validator accepts
  every schema. No optional schema-validation dependency was added to the SDK.
- Final SDK wheel/sdist are copied to `packages/entity-extract/dist`; the refreshed
  host wheel is in `dist`. These local build artifacts remain ignored by Git.

The independent Standards reviewer confirmed the P3 shared reconstruction finding
resolved. The independent Spec reviewer confirmed both defects resolved and reran
storage/experiment tests: **64 passed**, 16.28 seconds. The complete reports and
separate-axis outcomes are retained in [review.md](review.md): no outstanding
Standards or Spec findings. ARCH-09 is closed; fixture checks make no production
semantic-quality claim.

Cleanup completed after verification: all ten clean task implementer worktrees
were removed, retaining their branch references. Only the task-created
`codex-entity-arch-neo4j` container was removed; existing user services and unrelated
workspace files were preserved. No deployment, remote push or publication occurred.

Final status inspection also found concurrent uncommitted provider-instrumentation
edits in the chunk/embed and extraction clients/providers. These were not made by
this implementation task and remain untouched and unstaged. The checks and built
artifacts above cover the committed architecture implementation, not those edits.
