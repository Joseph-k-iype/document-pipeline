# Governed embedding operation verification

Verified 2026-11-20 against the local source and reference stores. This record
covers architecture candidate 1, implemented under [ADR 0009](../adr/0009-governed-embedding-operation.md).
Provider fixtures use synthetic vectors; no paid model requests were made.

## Delivered behavior

- Public `EmbeddingClient.operation(...)` binds exact ordered inputs, purpose,
  execution identity, host restrictions and sink. Sync/async execution returns
  the existing rich result. JSON envelopes serialize typed spans without sharing
  mutable result items.
- Explicit SDK denial and provider/model/classification restrictions remain a
  floor. Trusted host classification supplies the actual source classification;
  configured labels cannot relabel that source. Host and SDK authorizers receive
  actual query/document inputs, including at retry admission.
- Public dimension pinning validates and synchronizes trusted release dimensions
  without discovery or synthetic probes.
- Reuse returns current-consumer evidence, retains original producer history and
  records ordered input links. Cross-tenant producer proof and mismatched captured
  bytes are rejected. Missing producer history remains partial.
- Runtime outcomes carry vectors, envelope, current provenance, producer provenance
  and the actual accepted receipt explicitly. Inner and release-level CAS losers
  consume the winner and audit its lineage. Runtime acceptance stays in the
  existing ledger transaction. SQLite fixtures report `returned_only`; only the
  PostgreSQL adapter advertises durable audit.
- Legacy methods, DTO serialization, completion retry admission, exact source
  conformance and native-v3 generation identities remain compatible.

## Results

| Check | Result |
| --- | --- |
| Python regressions with SDK PostgreSQL opt-in enabled | **846 passed** |
| Reference-store integration suite | **54 passed, 8 optional skips** |
| Spawned library chunkers and PostgreSQL claim checks | **9 passed** |
| Ruff lint and formatting | Passed; 216 files formatted |
| Mypy | Passed; 95 source files |
| Structural schema regeneration | All 24 schemas byte-identical |
| SDK and host wheel/sdist builds | Passed using isolated, offline-cached build dependencies |
| Archive inspection | No `.env`, `.tools`, `.venv`, `.git` or `node_modules` contents |
| Wheel/source comparison | All packaged Python modules match current source |
| Fresh standalone SDK installation | Passed with only Pydantic's dependency closure |
| Standalone operation example | Passed with network and optional/provider/tokenizer imports blocked |
| Installed-distribution compatibility | Legacy chunk DTO and native-v3 generation equality passed |
| Independent read-only review | Two findings reproduced and fixed; scoped recheck found no remaining important issue |

Python runs emitted five dependency deprecation warnings concerning SWIG types.
Optional integration skips require separately enabled deployments; this does not
qualify those deployments, remote provider behavior or semantic retrieval quality.
No UI changes were introduced by this refactor.

## Reproduction

Use an approved test database for `CHUNK_EMBED_TEST_POSTGRES_URL` and running local
reference stores for the integration commands. Constructors perform no schema DDL
on behalf of the new public operation; existing explicit sink setup remains required.

```sh
make lint typecheck
PYTHONPATH=src:packages/chunk-embed/src .venv/bin/python -m pytest tests packages/chunk-embed/tests --ignore=tests/integration -q
PYTHONPATH=src:packages/chunk-embed/src KDOCS_INTEGRATION=1 .venv/bin/python -m pytest tests/integration -q
PYTHONPATH=src:packages/chunk-embed/src KDOCS_INTEGRATION=1 .venv/bin/python -m pytest tests/test_library_chunker_runtime.py tests/integration/test_claims.py -q
UV_OFFLINE=1 .venv/bin/python -m build --installer uv packages/chunk-embed
UV_OFFLINE=1 .venv/bin/python -m build --installer uv
PYTHONPATH=packages/chunk-embed/src .venv/bin/python examples/governed_embedding_operation.py
```

The offline build commands require cached build dependencies. The public operation
is a live client binding, not a wire DTO; existing serializable contract schemas
are unchanged. Usage is documented in the [SDK README](../../packages/chunk-embed/README.md#public-governed-embedding-operations),
with an [offline host fixture](../../examples/governed_embedding_operation.py).
