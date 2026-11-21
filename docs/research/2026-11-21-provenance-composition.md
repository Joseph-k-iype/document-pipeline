# Provenance composition verification

Implemented [ADR 0010](../adr/0010-atomic-provenance-composition.md). The shared
`AuditSession.import_provenance(*bundles)` interface delegates to the pure
`chunk_embed.composition` module. Parsing, chunking, embedding, semantic child
processing, pipeline merging and host materialization use the same implementation.
Host reuse composes input and original-producer histories as one atomic batch.

Composition preserves immutable producer identities and the consumer's execution
context, status, output references and durability. It rejects conflicting record
or event identities and tenant scopes before changing consumer evidence. Unknown
and partial completeness cannot be upgraded by later complete evidence; known gaps
remain partial. No persistence, source-byte verification, authorization or implicit
reconciliation occurs during import.

Regression coverage includes the original embedding completeness loss, multi-input
and host-reuse rollback, duplicate conflicts inside a bundle, tenant mismatch,
source-gap retention, terminal-session rejection, nonfinite metadata that bypassed
model validation, invalid materialization history, and failed semantic-history
imports that must preserve the original processing failure.

## Executed checks

- Source-tree full local suite: **908 passed, 6 skipped**, with five upstream SWIG
  deprecation warnings. External integration tests were excluded; no production
  PostgreSQL claim is made.
- Ruff source/test checks and formatting passed; mypy passed for the application
  and both SDKs (123 source files).
- Both standalone wheels built. A fresh environment installed them entirely from
  local caches and verified import isolation, atomic rejection, and parse → chunk
  → embed completeness using an in-process embedding fixture without network I/O.
  Evidence and wheel digests: [wheel report](../../deployment/parser_sdk/results/provenance-composition-wheel.json).
- Refreshed exact-source qualification receipts: pypdf native **4/4**, PyMuPDF
  native **4/4**, and Anydoc Office **1/1**. These remain narrow local-fixture
  qualifications; no new recognition-quality or production-capacity claim follows.

The reference environment contains previously installed SDK wheels, so source-tree
tests explicitly set the import paths:

```sh
PYTHONPATH=packages/chunk-embed/src:packages/document-parser/src:src .venv/bin/pytest tests packages/chunk-embed/tests packages/document-parser/tests --ignore=tests/integration -q
.venv/bin/mypy src/knowledge_docs packages/chunk-embed/src/chunk_embed packages/document-parser/src/document_parser
.venv/bin/ruff check src tests packages/chunk-embed packages/document-parser
.venv/bin/ruff format --check src tests packages/chunk-embed packages/document-parser
```

Independent review identified the reuse-batch atomicity gap and lossy JSON
validation; both were reproduced with failing tests and corrected. Existing
document/chunk generation inputs and serialized contract fields are unchanged.
