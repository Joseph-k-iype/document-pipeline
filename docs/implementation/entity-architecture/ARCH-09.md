# ARCH-09 — delivery and verification closure

Status: closed, 2026-11-21. Integration branch: `codex/entity-architecture`.
All eight architecture requirements are implemented; ARCH-01–08 retain their
individual acceptance evidence. Final code merge: `0a85795`; subsequent integration
commits record documentation and evidence only.

- All 71 exported schemas regenerate byte-for-byte and validate as Draft 2020-12.
- Entity SDK sdist and wheel, and host runtime wheel, build successfully in
  isolated build environments. Installed core imports and all seven examples pass
  in a clean environment without optional backend packages initialized.
- Full configured repository verification: **1,302 passed, 8 skipped**, five
  existing SWIG warnings, 356.46 seconds. This includes actual PostgreSQL and
  FalkorDB/Neo4j cases. Optional infrastructure skip reasons are preserved in
  [verification](verification.md).
- Ruff lint and formatting pass for the required source, tests, SDKs and exporter;
  mypy reports no issues in 179 source files. Diff whitespace checks pass.
- Independent [Standards and Spec reviews](review.md) have no outstanding
  findings. One maintenance finding and two Spec defects were corrected by the
  same implementer; public regressions and independent confirmation cover them.

The qualification fixture establishes mechanics, not production model quality:
its 36 outcomes correctly retain `qualified=false` and incomplete usage status.
Production qualification requires reviewed representative labels and governed,
pinned real-provider/scorer observations. Incremental reuse remains conservative
when dependencies are opaque or upstream profiles cover a whole source. GraphRAG
exports provide the documented structural claim interchange; community indexing,
summarization and answering remain downstream. Memory examples explicitly report
nondurable state, and graph/metadata commits do not imply a distributed transaction.

SDK instructions and runnable examples are linked from the
[package README](../../../packages/entity-extract/README.md).
