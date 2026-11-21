# Chunking and embedding SDK verification

Verified on 2026-11-20 in the local reference workspace. The implementation is
`packages/chunk-embed`; the consuming distribution is `knowledge-docs`. No
OpenRouter or gateway credentials were used and no paid model request was sent.
Provider tests use deterministic transports and an actual local HTTP server for
the trickling-response deadline test.

| Check | Result |
| --- | --- |
| Python regressions, SDK and explicitly enabled SDK PostgreSQL tests | 824 passed |
| Reference PostgreSQL/FalkorDB/Elasticsearch integration suite | 54 passed, 8 optional tests skipped |
| Spawned qualified library chunkers and PostgreSQL claims | 9 passed |
| Workbench tests | 23 files, 163 tests passed |
| Workbench production build | Passed; existing large-bundle advisory remains |
| Ruff checks and formatting | Passed, 213 files formatted |
| Mypy across both distributions | Passed, 94 source files |
| Independent SDK and consuming package builds | Both wheel and sdist builds passed |
| Fresh standalone SDK wheel installation | Passed without parser, HTTP, YAML or PostgreSQL dependencies |
| Fresh combined wheel installation | Passed; legacy chunk DTOs and generation IDs matched |
| Exported JSON Schemas | 24 valid Draft 2020-12 schemas; regeneration byte-identical |

The eight optional integration skips are the three Temporal test-server cases,
two cloud-emulator cases and three Jena cases whose separate opt-in configuration
was not enabled. The reference-store suite and SDK PostgreSQL tests used real
local services and unique test tenants. This does not qualify a production
deployment or a remote embedding model.

## Reproduction

Install both local distributions with the repository's development extras as
described in the root README. Set `CHUNK_EMBED_TEST_POSTGRES_URL` to an approved
test database to include the SDK's real PostgreSQL checks; leaving it unset skips
those cases. Schema initialization is an explicit test/setup action.

```sh
make lint typecheck
PYTHONPATH=src:packages/chunk-embed/src .venv/bin/pytest tests packages/chunk-embed/tests --ignore=tests/integration -q
PYTHONPATH=src:packages/chunk-embed/src KDOCS_INTEGRATION=1 .venv/bin/pytest tests/integration -q
PYTHONPATH=src:packages/chunk-embed/src KDOCS_INTEGRATION=1 .venv/bin/pytest tests/test_library_chunker_runtime.py tests/integration/test_claims.py -q
npm --prefix workbench test -- --maxWorkers=2
npm --prefix workbench run build
make build
PYTHONPATH=packages/chunk-embed/src .venv/bin/python scripts/export_chunk_embed_schemas.py
PYTHONPATH=packages/chunk-embed/src .venv/bin/python examples/chunk_embedding_sdk.py
PYTHONPATH=packages/chunk-embed/src .venv/bin/python benchmarks/chunk_embedding.py --output /tmp/chunk-embedding-native.json
```

Fresh wheel checks ran outside the repository with an empty `PYTHONPATH`. The
standalone check denied parser/framework/tokenizer imports and outbound socket
connections/DNS, then ran a sentence-chunking pipeline with a local async fixture
provider. The combined check installed both wheels and compared the original
`DocumentClient` chunk projection with the independent client. Imports and native
processing performed no external network access or implicit environment loading.

## Provenance and failure checks

The tests cover all nine typed metadata records, exact fingerprints across
source versions, supplied/generated execution IDs, staged-byte mismatches and
source/capture binding. They exercise positional batch mappings, shared immutable
parent RunItems, distinct vector identities even for identical vectors, per-call
attempt identities, causal retries and original producer/current consumer cache
lineage.

Real PostgreSQL cases cover idempotent delivery, rollback on conflicting IDs,
tenant isolation, protected-neighbor redaction, pagination, nonterminal attempts,
terminal-run protection and previously persisted upstream event reuse. Pipeline
tests include semantic child runs, failure before final acceptance and failure
after a child response; failures retain collected provenance without claiming
durable success. Cancellation has a separate terminal state, while uncertain
remote outcomes remain unknown.

Provider checks cover malformed responses, index/cardinality errors, finite
nonzero vectors, atomic dimension races, purpose mappings, bounded batches,
policy reevaluation/revocation, request retries and a total deadline enforced
while a real local server continues returning response bytes. No synthetic
embedding probe is sent for discovery or dimensions.

Runtime-specific regressions verify that injected consent, model/provider and
residency restrictions, durable-audit requirements and live authorization cannot
be relaxed by runtime composition. Runtime cache access checks policy revocation,
policy revisions change receipt scope, workspace identity reaches authorization,
and release receipt reuse supplies the current input/chunk references.

## Retrieval measurement

The saved [native benchmark report](2026-11-20-chunk-embedding-benchmark.json)
records the six-query fixture identity, exact source-span labels, resolved configurations,
representation fingerprints, runtime versions and measured timing samples for
five strategies. Its lexical baseline achieved evidence Recall@3 and MRR of 1.0
on this small authored fixture. Sliding-window duplication overhead was about
0.425; the four other reported strategies had zero source-character duplication.

These are measurement-mechanics results, not remote semantic-quality results.
The report explicitly leaves semantic qualification false and remote model
profiles absent. The opt-in remote benchmark path requires an embedding config
and consent; it was not executed. See the [research assessment](2026-11-20-chunk-embedding-sdk.md)
and [architecture decision](../adr/0008-independent-chunk-embedding-sdk.md) for
source references and design limits.
