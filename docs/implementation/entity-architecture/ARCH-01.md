# ARCH-01 — shared metadata convergence

Requirement: [A1](spec.md#a1-shared-metadata-convergence). Test seams: public
metadata bundles, lifecycle recording, authorized serialization, and original-source
composition through `ExtractionClient`; these were approved in the spec.

## Delivered behavior

- `UserFeedback`, `RunIssue`, `StoreKeyMap`, `Interaction` and `LineageReference`
  are identical shared-contract imports. Canonical issue observations serialize as
  `_run_issue`, and mixed bundles promote to the highest contained schema version.
- Explicit `LegacyUserFeedback`, `LegacyRunIssue` and `LegacyStoreKeyMap` preserve
  extraction 1.0 payloads. Version-tagged parsing distinguishes historical feedback
  and mappings from canonical 1.2 contracts with the same record name.
- `legacy_projection` is an explicit, potentially lossy read projection, not a
  snapshot rewrite. It refuses unrepresentable ratings or invented receipt/version
  values. Original typed references and issue history remain canonical.
- Extraction retains imported shared observations, interactions, and lineage edges.
  Lifecycle recording validates scoped SDK references against supplied producer
  evidence, preserves immutable supersession, and emits its own execution.
- Lifecycle authorization checks protected references and predecessors before any
  write. Authorized serialization rechecks records, typed references, and every
  serialized lineage neighbor. `metadata_references` exposes the shared protected
  reference traversal for storage adapters to reuse in ARCH-04.
- Synthesized inline `SourceRecord` identities now bind logical document identity
  and source version under a new framed kind. Identical bytes in two logical
  documents coexist in an immutable store. Supplied upstream identities and
  document/chunk generation identities are unchanged.

## Red → green evidence

`packages/entity-extract/tests/test_shared_metadata.py` was built in vertical
slices. The initial shared bundle test failed with three incompatible-contract
validation errors. It passes after version-tagged union dispatch. Subsequent red
checks showed missing explicit projection, dropped source observations, unchecked
reference serialization, absent lifecycle supersession edges, denied reference
writes being accepted, exposed lineage neighbors, and immutable source-record
conflicts for identical bytes in distinct documents. Each now passes through the
approved public seam. Additional checks cover exact historical JSON round trips,
producer version mismatch rejection before storage, canonical issue recovery,
and mapping supersession target validation.

Final verification from this ticket worktree:

- `python3 /tmp/entity-arch-test.py packages/entity-extract/tests packages/chunk-embed/tests/test_related_metadata.py -q`
  — **112 passed, 6 skipped** (unconfigured graph integration cases), 5 existing
  SWIG deprecation warnings. The helper supplies the configured PostgreSQL URL
  privately and invokes the project interpreter with `-c pyproject.toml`.
- Project interpreter `-m ruff check` on all seven changed Python paths — passed.
- Project interpreter `-m mypy` on metadata, lifecycle, client and writing —
  **4 source files passed**.
- Updated standalone lifecycle example — passed offline.

The first direct package pytest invocation selected its independent pytest root,
so four persistence checks lacked the root isolated-PostgreSQL fixture. Rerunning
with the repository configuration/helper passed all four; no SQLite substitute
was introduced.

## Preserved limits

Automatic extraction issue and graph-materialization emission still uses explicit
legacy projections to preserve that historical output contract. New explicit
lifecycle inputs use canonical shared observations. The 21 requested semantic
categories and typo input alias remain, with `_run_issue` and `interaction` added
to the catalog. Schema regeneration belongs to ARCH-09. No storage adapter,
runtime authority, approval authority, or upstream SDK ownership was changed.
