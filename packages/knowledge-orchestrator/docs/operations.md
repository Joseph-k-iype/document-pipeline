# Developer operations, testing and source map

This is the cross-package runbook for the seven Knowledge SDKs. Read the [end-to-end guide](end-to-end.md) for the runtime journey and the [unified handbook](../../../SDK-GUIDE.md) for all package contracts in one document. The [product glossary](../../../GLOSSARY.md) defines supported claims, product ontology, product shapes and shape conformance.

## Development and package boundaries

Run repository commands from the checkout root:

```sh
uv sync --python 3.12 --group dev
make lint typecheck test-unit
make build
```

`uv sync` installs the seven local projects using the editable source mappings in the root `pyproject.toml`. The root is tooling rather than an eighth Python distribution. Examples assume that installation; an old wheel in another environment can otherwise mask current source changes. Inspect an imported module's `__file__` when results disagree with the checkout.

The dependency graph below shows Python package requirements, rather than runtime data flow. Arrows mean "depends on". All packages also depend on Pydantic.

```mermaid
flowchart TD
    CE[chunk-embed] --> MA[monitoring-audit]
    DP[document-parser] --> CE
    EE[entity-extract] --> DP
    EE --> CE
    EE --> MA
    KE[knowledge-eval] --> MA
    KS[knowledge-sources] --> CE
    KS --> MA
    KO[knowledge-orchestrator] --> DP
    KO --> CE
    KO --> EE
    KO --> MA
    KO -. product or sources extra .-> KS
    KO -. product extra .-> KE
    EE -. eval extra .-> KE
```

Core evaluation does not depend on extraction. The extraction-owned `knowledge_evaluation.from_extraction` adapter supplies that integration. The product extra additionally installs layout parsing, HTTP providers, ontology/SHACL dependencies and dotenv support. Standalone parsing, chunking and core orchestration do not require a database or live provider.

Sources: [root configuration](../../../pyproject.toml), [package declarations](../pyproject.toml), [extraction dependencies](../../entity-extract/pyproject.toml).

## Commands and actual test selection

| Target | Actual behavior |
| --- | --- |
| `make install` | Runs `uv sync --group dev` |
| `make lint` | Runs Ruff lint and format checks on `packages` and `conftest.py` |
| `make typecheck` | Runs Mypy on all seven package source directories |
| `make test-unit` | Runs the PostgreSQL-only persistence guard, then plain `pytest -q` |
| `make test-postgres` | Requires `KDOCS_TEST_POSTGRES_URL`, then selects names matching `postgres or checkpoint or storage_conformance or materialization_recovery` |
| `make test-integration` | Runs `pytest -m integration` |
| `make build` | Builds each of the seven independent projects with `python -m build` |
| `make example` | Runs the deterministic product example into `.products/example` |

The name `test-unit` does **not** implement an integration/benchmark exclusion. Root pytest configuration declares marker descriptions but does not filter either marker. Plain pytest may collect marked tests, with unavailable integrations skipped according to their own gates. Likewise, the `test-postgres` name expression can include memory/checkpoint cases and is not a complete classification of every PostgreSQL-dependent test.

Choose explicit marker selection when required:

```sh
# Exclude marked integrations and benchmarks; individual unmarked service tests
# can still skip or run according to their own configuration.
.venv/bin/python -m pytest -c pyproject.toml -m 'not integration and not benchmark'

# Collect marked benchmarks explicitly.
.venv/bin/python -m pytest -c pyproject.toml -m benchmark

# One package, preserving the root fixtures and source paths.
.venv/bin/python -m pytest -c pyproject.toml packages/entity-extract/tests
```

From a package directory, use `python -m pytest -c ../../pyproject.toml tests`. The root configuration supplies `--import-mode=importlib`, asyncio settings, local source paths and shared support paths. It makes source importable; it does not supply third-party dependencies without installation.

Sources: [Makefile](../../../Makefile), [pytest configuration](../../../pyproject.toml), [persistence guard](../../monitoring-audit/scripts/check_postgres_only.py).

## Environment configuration

The product's `KnowledgeProductConfig.from_env` requires explicit values for `OPENROUTER_MODEL` and `OPENROUTER_EMBEDDING_MODEL`. `OPENROUTER_EMBEDDING_DIMENSIONS` is optional. The model names and dimension 1536 in `.env.example` are example choices, not fallback defaults supplied by this helper. `EmbeddingConfig` has its own standalone defaults; do not transfer those to product configuration.

Only an explicitly selected dotenv file is read; existing process variables take precedence. The helper can install `OPENROUTER_API_KEY` in the process environment when absent, without putting it in returned configuration. Credential availability is checked at execution. Reading valid configuration does not establish provider admission, useful quality or a successful request.

The current recommended product profile selects structured extraction, PyMuPDF layout parsing, native script/glyph handling and local image OCR. It sets `automatic_review=None` and `quote_grounding=False`. OCR requires local traineddata. Exact deadlines, call limits and model identities are in [configuration profiles](end-to-end.md#17-configuration-profiles-and-budgets) and the [configuration implementation](../src/knowledge_orchestrator/products/config.py).

## Local services and PostgreSQL isolation

The optional reference Compose stack in `packages/knowledge-sources/deployment/compose.yaml` includes MinIO, PostgreSQL and FalkorDB. Start only the service needed for a check, from the repository root:

```sh
docker compose -f packages/knowledge-sources/deployment/compose.yaml up -d postgres
# Or, for explicitly configured S3 integration checks:
docker compose -f packages/knowledge-sources/deployment/compose.yaml up -d minio
```

The checked-in ports bind to loopback: PostgreSQL 15432, MinIO API 19000/console 19001, FalkorDB 16379. The stack's named volumes retain data. Starting a service does not initialize every SDK schema, configure test credentials or enable test opt-ins. Hosts own the injected clients and their lifecycle.

Use a disposable PostgreSQL database and set `KDOCS_TEST_POSTGRES_URL` to its URL with schema-creation privileges. Root `conftest.py` wraps every test in `isolated_postgres_tests`, but a test schema is created only when a test requests a PostgreSQL URL. Each requested logical database key receives a unique `pgtest_...` schema and schema-only search path. Teardown disposes tracked engines and drops those schemas. This is schema isolation within the configured database, not a new database server per test.

If no database URL is configured, tests requesting it skip. The support helper also recognizes legacy `MA_TEST_DATABASE_URL` and `CHUNK_EMBED_TEST_POSTGRES_URL`, although `make test-postgres` specifically requires `KDOCS_TEST_POSTGRES_URL`. Source integration additionally needs its explicit `KDOCS_SOURCE_S3_INTEGRATION=1` opt-in and configured MinIO credentials/endpoint. Temporal integration has separate service configuration; no scheduler starts on SDK import.

Sources: [service stack](../../knowledge-sources/deployment/compose.yaml), [root fixtures](../../../conftest.py), [PostgreSQL isolation](../../monitoring-audit/tests/support/postgres_test_support.py), [source tests](../../knowledge-sources/tests/test_minio.py), [Temporal tests](../tests/test_temporal_integration.py).

## Source map and representative tests

Use module roles and current test paths to navigate. File counts and statements that a module is "new" or "untracked" are working-tree observations, not durable SDK contracts.

| Package | Implementation entry points | Representative tests |
| --- | --- | --- |
| `monitoring-audit` | `monitor.py`, `audit.py`, `attempts.py`, `telemetry.py`, `metadata.py`, `postgres.py` | [attempt hooks](../../monitoring-audit/tests/test_attempt_hooks.py), [audit](../../monitoring-audit/tests/test_audit.py), [telemetry](../../monitoring-audit/tests/test_telemetry.py) |
| `chunk-embed` | `client.py`, `chunking.py`, `embeddings.py`, `governance.py`, `provenance.py` | [chunk client](../../chunk-embed/tests/test_chunking_client.py), [strategies](../../chunk-embed/tests/test_import_and_strategies.py), [embeddings](../../chunk-embed/tests/test_embeddings.py), [governance](../../chunk-embed/tests/test_governance.py) |
| `document-parser` | `client.py`, `sources.py`, `registry.py`, `workers.py`, `validation.py`, `adapters/layout.py`, `adapters/native_glyphs.py` | [formats](../../document-parser/tests/test_formats.py), [resources](../../document-parser/tests/test_resources.py), [qualification](../../document-parser/tests/test_parser_profile_qualification.py), [math layout](../../document-parser/tests/test_math_layout.py) |
| `entity-extract` | `client.py`, `checkpoints.py`, `incremental.py`, `writing.py`, `structured/runtime.py`, `ontology/engine.py`, `ontology/product_schema.py` | [structured admission](../../entity-extract/tests/test_structured_admission.py), [recovery](../../entity-extract/tests/test_recovery.py), [Core engine](../../entity-extract/tests/test_shacl_core.py), [product schema](../../entity-extract/tests/test_product_schema.py), [ontology requests](../../entity-extract/tests/test_structured_ontology.py) |
| `knowledge-eval` | `evaluator.py`, `builtin.py`, `judges.py`, `comparison.py`, `export.py` | [metrics](../../knowledge-eval/tests/test_builtin_metrics.py), [execution edges](../../knowledge-eval/tests/test_execution_edges.py), [comparison/export](../../knowledge-eval/tests/test_comparison_export.py) |
| `knowledge-orchestrator` | `core.py`, `decisions.py`, `context.py`, `updates.py`, `products/builder.py`, `products/verification.py`, `products/schema.py` | [core safety](../tests/test_core_safety.py), [decision recovery](../tests/test_decision_recovery.py), [product schemas](../tests/test_product_shacl.py), [product example](../tests/test_product_example.py) |
| `knowledge-sources` | `client.py`, `connectors.py`, `stores.py`, `artifacts.py`, `postgres.py` | [sync](../../knowledge-sources/tests/test_sync.py), [stores](../../knowledge-sources/tests/test_stores.py), [S3](../../knowledge-sources/tests/test_s3.py) |

List the actual suite with `python -m pytest -c pyproject.toml --collect-only -q` after installation. Test module names alone do not establish coverage or a passing result. Test fixture labels and perfect programmed judgments do not establish live extraction accuracy.

## Product success and domain validation

Every new `create_product` call resolves a packaged ontology and product shapes before provider calls. Structured requests receive bounded ontology context and explicit domain bindings. After extraction, evaluation and effective-view construction, the builder projects qualified claims/evidence to RDF and runs full SHACL Core through a bounded pySHACL worker. A completed nonconforming report, invalid shapes or a validation execution failure prevents source acknowledgment and the success manifest. Retained diagnostics remain available.

`product_schema=` or `KnowledgeProductConfig.product_schema` supplies additive domain ontology/shapes. It cannot replace reserved base terms or weaken shared requirements. Literal lexical forms, negative polarity, modality, conditions and evidence remain on qualified claim records. SHACL conformance and source support answer separate questions.

`schema/` contains the effective graph, mapping, schema inputs and reports. The manifest's schema receipt binds policy, engine version, digests and outcome; source acknowledgments reference the validation ID. Offline verification reconstructs the graph and reruns the recorded engine version. Historical products retain their original protocol and report validation as not performed where applicable.

Sources: [product schema resolution](../../entity-extract/src/entity_extract/ontology/product_schema.py), [product builder](../src/knowledge_orchestrator/products/builder.py), [schema export/verification](../src/knowledge_orchestrator/products/schema.py), [ontology and SHACL guide](../../entity-extract/docs/ontology.md).

## Provider hooks, evidence and lifecycle interpretation

`monitoring_audit.attempts.provider_attempt` is an **async** context manager for one actual provider invocation. `attempt_scope` binds the observer; `capture_payload` and `capture_http_response` route bodies to protected capture. They do not append those bodies to the sanitized audit/telemetry stream. `capture_observation` records tool exchanges without inventing provider usage. `AttemptHookError` is an ordinary nonretryable exception; cancellation and `KeyboardInterrupt` are different control outcomes.

`EvidenceSpan` checks quote length at construction. Actual source equality, admitted-range bounds and native evidence references are checked separately by extraction/grounding validation. A span of the right length alone is insufficient. Chunk `SourceSpan` carries source ranges; reconstruct chunk text by concatenating slices rather than assuming every chunk span has an extraction-style `quote` field.

Extraction strategy determines which provider stages run: joint, staged, deep and structured are alternative protocols. Named stage identifiers do not define one seven-step pipeline. Structured semantic status (`supported`, `needs_review`, `rejected`) is separate from `AssertionRecord.state`. Extraction returns candidates; automatic support is not `policy_approved` or `human_verified`. These state values do not describe an enforced linear transition chain. Lifecycle/approval observations require their own host authority and target bindings.

Accepted extraction windows use `AcceptedWindow` and `MemoryCheckpointStore`, `PostgresCheckpointStore` or `LedgerCheckpointStore`. Their identities bind source, strategy, computation/configuration and dependencies; the orchestrator's plugin/config/input checkpoint key is a different mechanism. Incremental reuse is conservative: changed or ambiguous mappings, opaque extensions and whole-document dependencies can force full recomputation. Plans make no provider calls and do not promise minimum work.

Sources: [attempt hooks](../../monitoring-audit/src/monitoring_audit/attempts.py), [source validation](../../entity-extract/src/entity_extract/client.py), [semantic contracts](../../entity-extract/src/entity_extract/semantic.py), [lifecycle](../../entity-extract/src/entity_extract/lifecycle.py), [accepted windows](../../entity-extract/src/entity_extract/checkpoints.py), [incremental guide](../../entity-extract/docs/incremental.md).

## Schema exports and package builds

Schema export scripts are package-specific:

```sh
.venv/bin/python packages/monitoring-audit/scripts/export_schemas.py
.venv/bin/python packages/chunk-embed/scripts/export_schemas.py
.venv/bin/python packages/document-parser/scripts/export_schemas.py
.venv/bin/python packages/entity-extract/scripts/export_schemas.py
.venv/bin/python packages/knowledge-eval/examples/export_schemas.py
```

The source and orchestrator packages do not currently provide a `scripts/export_schemas.py`; do not substitute an arbitrary package into that path. JSON schema versions vary by contract. They must be checked against the owning model/exporter rather than described as one SDK-wide version.

`knowledge-eval` explicitly includes its generated `schemas/` directory in its wheel using Hatch `force-include`. The other wheel declarations select their `src/<import-name>` package; a top-level package `schemas/` directory is not universally included by that setting. Entity-extract's packaged ontology/shapes are resources inside `src/entity_extract/ontology/resources`, a distinct packaging case. Inspect built archive contents before depending on a resource being distributed. An sdist's explicit documentation/test inclusion is also distinct from wheel contents.

Sources: [evaluation wheel configuration](../../knowledge-eval/pyproject.toml), [extraction wheel configuration](../../entity-extract/pyproject.toml), [orchestrator build configuration](../pyproject.toml).

## Documentation and CI ownership

The maintained entry points are the root `README.md`, `SDK-GUIDE.md` and the package-owned docs. Update the relevant package contract and its consolidated handbook section together. Repository agent guidance points to these files. There is no scheduled documentation-regeneration workflow remaining in this checkout; no test/build GitHub Actions workflow is supplied by this cleanup. Run the appropriate local checks or add a separately reviewed CI workflow when the host needs one.

## Documentation accuracy review

The generated documentation was useful as a navigation outline but was not correct enough to preserve verbatim. The following corrections are integrated in the maintained documentation:

| Previous claim | Correct interpretation and evidence |
| --- | --- |
| Sample model IDs and 1536 dimensions are product defaults | `from_env` requires the two model names; dimensions are optional; see product configuration |
| The default orchestrator runs embedding and extraction | Bare `default_workflow()` parses/chunks/evaluates; product creation explicitly includes model stages |
| Every extraction runs seven named stages | Actual stages depend on the selected strategy; see `ExtractionClient.aextract` |
| Matching quote length proves source equality | Length and exact source/admitted-range checks are separate validators |
| Assertions automatically pass through a linear approval chain | Candidate lifecycle, structured support and host approval are separate contracts |
| There is a `CheckpointStorage` class using plugin checkpoint keys | Extraction uses `AcceptedWindow` stores; orchestration has different step keys |
| Incremental processing guarantees minimal re-extraction | Exact mappings and complete dependency pins determine conservative reuse |
| Full ontology/shape validation is only optional or a custom subset | Standalone ontology is optional; every new product requires the pySHACL Core gate |
| Native glyph recovery repairs arbitrary unmapped symbols | It uses recognized explicit font mappings and geometry, preserving ambiguous glyphs |
| All constructors perform no I/O and all models are frozen | Individual APIs differ: explicit config/schema helpers can read files; `ReviewConfig` is not frozen; frozen containers do not universally imply deep immutability |
| Audit is always required and provider bodies go to audit | Optional audit and required audit differ; bodies use protected capture |
| `test-unit` excludes integrations and benchmarks | It runs plain pytest; marker declarations do not apply exclusions |
| PostgreSQL isolation creates a database for every test | Schemas are created lazily per requested logical test database and cleaned up |
| Schemas ship in every wheel through `force-include` | Only evaluation explicitly includes its top-level JSON schemas that way |
| Every package has the same schema-export path | Four packages use `scripts/`; evaluation uses `examples/`; the others have no such exporter |
| Listed source paths and test counts are stable | The runbook now uses verified paths and collection commands instead of stale counts |

For native glyph limits, see the [parser guide](../../document-parser/docs/guide.md#native-scientific-glyph-recovery). For model mutability and required-audit semantics, see [review configuration](../../entity-extract/src/entity_extract/source_review.py) and [audit client](../../monitoring-audit/src/monitoring_audit/audit.py).
