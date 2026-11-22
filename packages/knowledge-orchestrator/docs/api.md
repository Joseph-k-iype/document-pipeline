# Core API and configuration reference

Use [the SDK guide](../README.md) for the end-to-end execution, evidence and recovery model. This reference describes the public Python contracts. Import core classes from `knowledge_orchestrator`; Temporal is explicitly imported from `knowledge_orchestrator.temporal`. The optional directory-to-product API has its own [product guide](products.md) and [semantic amendment guide](semantic-review.md).

## Constructing an orchestrator

`Orchestrator(config, **dependencies)` validates an `OrchestratorConfig`, mapping, JSON file or YAML file before running work. `Orchestrator.from_config(value, **dependencies)` is equivalent. YAML requires the `yaml` extra. Configuration models are frozen Pydantic models with extra fields forbidden, schema version `1.0`, and nonfinite numbers rejected. Use `model_copy` to derive configurations; pass the derived value through `Orchestrator` to revalidate it.

| Dependency | Default and purpose |
| --- | --- |
| `registry` | `builtin_registry()` with native parsing/chunking and structural assessment |
| `run_store`, `artifact_store` | `MemoryRunStore()` and `MemoryArtifactStore()`; process-local |
| `policy` | `ExecutionPolicy()`; remote processing consent is false |
| `authorizer` | Explicit callback, otherwise `policy.authorizer`; trusted local execution when omitted |
| `evaluator` | Use the workflow's `.evaluation` output when present, otherwise an empty assessment |
| `planner` | Stop when goals pass; otherwise try the next configured recipe, then request review |
| `selector` | Rank existing eligible candidates by satisfaction, unmet required gates, diagnostic count, attempts and recipe order |
| `sinks` | Empty tuple; explicit candidate staging adapters only |
| `monitor` | Active monitoring scope or SDK default |
| `batch_evaluator` | No corpus-level remediation callback |
| `sources`, `dependencies`, `withdrawal_handler` | Optional source synchronization integration |
| `attempt_authorizer` | Optional host callback reevaluated before every provider attempt |

Injected evaluator, planner, selector and batch evaluator callbacks have corresponding `*_revision` parameters. For durable stores, give each callback a stable revision or a `.revision` attribute. A callback may expose `.configuration_digest` as well. Unversioned local callbacks receive instance-specific pins; replacing the instance cannot establish resume equivalence. Each sink needs an `id` and `revision` and may expose a configuration digest.

`builtin_registry(parser=None, chunking=None, embeddings=None, extraction=None, evaluator=None)` accepts already configured SDK clients. Merely injecting an embedding/extraction client does not add a workflow step. Use `default_workflow(include_embeddings=True, include_extraction=True)` to request those steps explicitly. In particular, an embedding client cannot be inferred from a model name in orchestration JSON. Keep credentials in injected clients and protected host configuration; `from_config` rejects common credential keys recursively.

## Workflow and recipe contracts

`WorkflowDefinition(id, revision='1', steps=())` validates the DAG and provides `order()`. Each `StepSpec` has a nonempty identifier containing letters, digits, underscores or hyphens; `plugin`; `inputs`; `outputs`; `config`; `after=()`; `when=None`; and `optional_inputs=()`.

Input reference `$source` supplies bytes. Other references use `step_id.port`; only declared output ports are valid. `after` adds ordering without passing a value. `Condition(source=..., path=(), equals=True)` compares a referenced value, optionally traversing mapping keys. A skipped conditional step contributes no output. A downstream branch join must list a potentially missing port in `optional_inputs`; its value is `None`. Neither YAML nor JSON imports plugin code.

`Recipe(id, revision='1', parameters={})` overrides configuration by step ID. Unknown step IDs fail construction. `ProductSpec` defaults to retrieval and extraction goals, one `baseline` recipe, no required gates, no dataset/ontology references, and `allow_partial_outputs=False`. Recipes must have unique identities and goals/recipes cannot be empty. The controller chooses only from this catalog; it does not generate new configurations.

The following small workflow is entirely local and exercises both a registered plugin and two configured recipes:

```python
from knowledge_orchestrator import (
    Evaluation,
    GateResult,
    Orchestrator,
    OrchestratorConfig,
    PluginRegistry,
    ProductSpec,
    Recipe,
    StepPlugin,
    StepSpec,
    WorkflowDefinition,
)


async def transform(inputs, context, config):
    context.remaining_seconds()
    text = inputs["source"].decode("utf-8")
    return {"text": text.upper() if config.get("uppercase") else text}


async def assess(outputs, context):
    return Evaluation(
        gates=(
            GateResult(
                id="uppercase",
                category="retrieval",
                passed=outputs["transform.text"].isupper(),
                basis="heuristic",
            ),
        )
    )


registry = PluginRegistry().register(
    StepPlugin(
        id="transform",
        revision="1",
        execute=transform,
        inputs={"source": "bytes"},
        outputs={"text": "text"},
    )
)
workflow = WorkflowDefinition(
    id="local",
    steps=(
        StepSpec(
            id="transform",
            plugin="transform",
            inputs={"source": "$source"},
            outputs={"text": "text"},
        ),
    ),
)
config = OrchestratorConfig(
    workflow=workflow,
    product=ProductSpec(
        id="local-product",
        goals=("retrieval",),
        recipes=(
            Recipe(id="baseline"),
            Recipe(id="uppercase", parameters={"transform": {"uppercase": True}}),
        ),
    ),
)
engine = Orchestrator(
    config, registry=registry, evaluator=assess, evaluator_revision="uppercase-v1"
)
report = engine.run(b"Local synthetic source.")
assert report.selected.recipe_id == "uppercase"
assert report.quality_status == "assessed"
assert engine.result_outputs(report)["transform.text"] == "LOCAL SYNTHETIC SOURCE."
```

A heuristic gate makes this demonstration assessed, never benchmark qualified. The fuller [offline example](../examples/offline.py) demonstrates a conditional branch, join and Pydantic-backed schema. `register_schema(name, validator)` requires an unused schema name and a validator that returns exactly `True` or raises; use serializable mappings when recovered values must preserve that schema meaning.

## Resource budgets and units

`RunBudget` applies to the entire run. Batch parents additionally reserve shared provider attempts/spend and bound child deadlines.

| Field | Default | Meaning and admitted range |
| --- | --- | --- |
| `max_recipes` | `3` | At most 1–100 configured alternatives |
| `concurrency` | `2` | 1–128 batch documents; does not parallelize each DAG node |
| `max_remediation_waves` | `1` | Zero or one targeted batch remediation wave |
| `deadline_seconds` | `900` | Positive wall-clock deadline in seconds |
| `max_provider_attempts` | `256` | Nonnegative count of actual invocations, including retries |
| `max_spend` | `None` | Positive monetary reservation ceiling in the host's consistent units |
| `batch_max_documents` | `1000` | Positive finite manifest document bound |
| `batch_max_bytes` | `268435456` | Positive input bytes bound, 256 MiB |

`ExecutionPolicy` defaults to revision `local-v1`, no remote consent, empty exact-match provider/model allowlists, no authorizer and no cost estimator. Its `attributes` are host metadata. An authorizer receives keyword arguments `action`, `target`, `tenant_id` and must return exactly `True`. An `attempt_authorizer(info)` may be synchronous or asynchronous and must also return exactly `True`.

For a spend ceiling, supply `cost_estimator(info)` returning a finite nonnegative conservative reservation per invocation. Reservations accumulate conservatively; do not interpret them as reconciled invoices. The report's `usage` aggregates exposed nonnegative normalized provider usage; `cost` may be `None`. The core never fabricates token counts or prices.

## Lifecycle and return values

| Method | Result and boundary |
| --- | --- |
| `plan(source, tenant_id='local', context=None)` | `ExecutionPlan` containing config/source hashes and plugin/policy pins; no provider calls |
| `start(source, run_id=None, tenant_id='local', context=None)` | Run ID after source/config capture and initial state acceptance |
| `advance(run_id, tenant_id='local')` / `aadvance` | One accepted phase; mapping with `run_id`, `done`, `next_resource` |
| `run(source, **kwargs)` / `arun` | Start and advance until a `RunReport` |
| `resume(run_id, tenant_id='local')` / `aresume` | Continue accepted state and preserve earlier accepted work |
| `cancel(run_id, tenant_id='local')` | Fence the run against further result acceptance |
| `get_report(run_id, tenant_id='local')` | `None` while active; otherwise current report with projected capture availability |
| `result_outputs(report_or_candidate, run_id=None, tenant_id='local')` | Selected output port mapping; a candidate requires its run ID |
| `next_resource(run_id, tenant_id='local')` | Scheduling class for the next core phase |

Sources are bytes, filesystem paths (`str`/`Path`), or readable binary streams. A string is a path, not document text. Seekable streams have their initial position restored. Reads are bounded by `capture.max_artifact_bytes`; text streams fail. The host owns supplied streams, clients, database engines, executors and stores. `Orchestrator` does not expose a resource-closing context manager; manage injected clients using their SDK lifecycle APIs.

Synchronous facades use an event-loop runner and reject calls from a running event loop; use `await arun`, `await aresume` and `await aadvance` there. A phase can accept a step, evaluation, decision, decision application or staging effect. An `advance` call does not imply the full workflow completed. Leases default to 60 seconds and the active executor renews them. Cancellation of async work propagates `CancelledError`; core cancellation prevents stale acceptance but cannot undo a provider request or stop arbitrary synchronous code already executing in a thread.

`RunReport` exposes independent execution, quality, capture and durability statuses, selected/candidate records, stopping reason, attempt counts, usage, receipts, provenance, captures and `uncertain_effects`. A prior eligible candidate survives a later recipe failure; the result can therefore be partial execution with usable outputs. Inspect all statuses instead of treating presence of `selected` as publication approval.

## Protected artifacts and lineage API

`CapturePolicy` defaults to `mode='full'`, empty `exclude`, `required` and `redact_fields`, no retention expiry, and `max_artifact_bytes=67108864` (64 MiB per artifact). Exclusion/required entries support capture-kind patterns. Metadata mode records observations and references without retaining bodies. Required captures block acceptance when excluded, absent or otherwise unavailable. Durable construction requires full mode, a durable artifact store and explicit positive `retention_seconds`.

`MemoryArtifactStore` and `FileArtifactStore(directory)` implement tenant-scoped `put`, `get` and `delete`. Artifact references include SHA-256, byte size, kind, media type, expiry and redaction facts. Load through `orchestrator.load_artifact(ref, tenant_id=...)` to apply host authorization. Retention expiry denies reads; hosts must initiate physical deletion and manage backups. File artifacts and PostgreSQL metadata do not share a distributed transaction.

`capture_manifest` reports current availability. `purge_captures(..., expired_only=True, kinds=None)` deletes eligible artifact objects and appends tombstones after acknowledgement. `lineage(run_id, target=None, tenant_id='local', direction='upstream', max_nodes=1000, max_depth=8)` exposes bounded traversal with explicit truncation. `export_run(..., include_payloads=False)` returns JSON-compatible metadata; payload exports require distinct authorization. References/hashes are not an authorization mechanism.

## Extension and recovery seams

`StepPlugin` declares `id`, required stable `revision`, `execute(inputs, context, config)`, input/output schemas, `resource='native'`, `captures=('step_input', 'step_output')`, `effect='read'`, optional `reconcile`, `configuration_digest=''` and `dependencies_complete=False`. Synchronous execution runs in a worker thread; async functions are awaited. Configuration, schema, provider identity or implementation changes require new pins. `effect='idempotent'` or `'external'` must describe the actual effect and recovery behavior; an unacknowledged external effect without safe reconciliation suspends for review.

`StepContext` supplies `run_id`, `tenant_id`, `step_id`, `recipe_id`, `attempt_id`, `idempotency_key`, SDK producer context, `remaining_seconds()`, protected `capture`, and provenance `record`/`edge`. Use the admission/capture hooks in `monitoring_audit.attempts` for a custom provider; bypassing them forfeits attempt/deadline/capture accounting. Capture declarations advertise capability and do not prove arbitrary trusted code actually used it.

The core evaluator callback receives `(outputs, context)` and returns `Evaluation`; the planner receives `(candidates, available_recipes, context)` and returns `Decision`; the selector receives `(eligible_candidates, product_spec)` and must return an existing eligible candidate. Evaluation/planner execution can be repeated after interruption before acceptance; accepted decisions and candidate allowance are committed together. Version callback behavior and make any external effects recoverable.

`iter_batch(sources=None, tenant_id='local', batch_id=None)` and `aiter_batch` execute finite manifests. Async yields completed document reports; the sync facade collects before yielding. Recover a sealed batch using `sources=None` and the existing batch ID. This does not admit a replacement generator under the same identity. A batch evaluator receives `(reports, batch_context)`, where the context mapping contains `batch_id`, `tenant_id` and `execution_context`. Return a diagnostic mapping with `document_ids` containing existing child run IDs and optional `diagnostics`. Each targeted child may try its next unused configured recipe, within the original budget, for at most one remediation wave. Unknown targets fail validation; no unused recipe means no additional work. See [batch recovery tests](../tests/test_batch_recovery.py) for interruption and failure boundaries.

Source integration uses a `knowledge_sources.SyncClient`, `SyncContext`, and emitted source event: `plan_update(event, context=..., max_nodes=1000)` returns `UpdatePlan`; `execute_update(plan, context=...)` returns `UpdateReport`. Async execution/planning/resume APIs have an `a` prefix; reporting and cancellation remain synchronous. Plans pin source/configuration/dependency revisions and become stale after incompatible changes. `DependencyIndex.record_many(..., expected_revision=...)` atomically accepts immutable records; `impact` traverses at most 1–10000 nodes and marks incomplete dependencies. The update controller blocks incomplete impact instead of silently rebuilding a subset. External downstream records still require a host rebuilder; withdrawal needs an actual serving-denial receipt. See the [source SDK guide](../../knowledge-sources/README.md).

`PostgresRunStore(engine, table_name='ko_runs', schema=None).initialize()` explicitly creates schema state. Construction performs no DDL. `MemoryRunStore` is useful for local execution and is never restart durable. `GraphStagingSink` writes candidate namespaces and reconciles markers using an injected extraction client; durable graph storage alone does not retain its default process-local idempotency bindings and write plans.

`TemporalExecutor(client, orchestrator, task_queue='ko', resource_queues=None)` requires durable core stores. `submit` returns an async handle supporting `status()`, `result()` and `cancel()`. `build_workers(client, orchestrator_factory, authorize=None, shared=True, task_queue='ko', resource_queues=None, max_concurrent_activities=2)` returns unstarted workflow/resource workers. Hosts own client/worker startup and shutdown; workflow and resource queues must differ. Shared workers need explicit host authorization. Protected bodies stay outside workflow history. Temporal retries reuse the core acceptance state and cannot create exactly-once provider effects.

## Verification from a checkout

Install the seven local SDKs or set `PYTHONPATH` to their `src` directories. From the repository root:

```sh
export PYTHONPATH="packages/document-parser/src:packages/chunk-embed/src:packages/entity-extract/src:packages/monitoring-audit/src:packages/knowledge-orchestrator/src:packages/knowledge-sources/src:packages/knowledge-eval/src"
python packages/knowledge-orchestrator/examples/offline.py
python -m pytest -c pyproject.toml packages/knowledge-orchestrator/tests
```

From the package directory, use `python -m pytest -c ../../pyproject.toml tests`. Optional integrations need explicitly configured disposable PostgreSQL/Temporal services. Check the skipped test reasons. For a resume mismatch, compare workflow, policy, callback and plugin pins before changing data. For missing outputs, inspect selection and capture availability. For provisional quality, supply relevant evaluation evidence rather than relabeling structural success. These checks validate implementation behavior; they do not establish representative semantic quality or production recovery capacity.

Process-local run metadata is normalized JSON. Memory store snapshots use JSON round-trip copies to preserve independent mutable state efficiently as capture/provenance graphs grow. Mutation callbacks still run under the store lock, preserve reserved fields and fencing, and roll back on callback or serialization failure. Provider bodies remain in the artifact/capture store.
