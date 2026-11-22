# knowledge-orchestrator

A standalone Python 3.11+ / Pydantic 2 SDK for bounded adaptive knowledge workflows. It composes `document-parser`, `chunk-embed`, `entity-extract`, and `monitoring-audit`; the core imports independently of the optional product, source and evaluation dependencies.

Read [How the Knowledge SDKs work, end to end](docs/end-to-end.md) for the complete seven-package architecture, source-to-product journey, evidence contracts, configuration profiles and recovery model. The [developer runbook](docs/operations.md) covers source navigation, testing, local services and schema packaging.

The default workflow runs the native parser, native chunking and a structural evaluator. It constructs no embedding or extraction provider, makes no model call, and cannot establish retrieval/extraction quality from structural checks alone. The default product requests retrieval and extraction, has one baseline recipe and no dataset. A successful native run is therefore normally **complete / provisional**, with full capture in process memory. The default budget allows at most three configured recipes, two concurrent documents, one targeted corpus remediation wave, 900 seconds and 256 provider attempts. Alternatives must be supplied explicitly; a planner cannot invent them.

Governed parsing supports isolated native engines. The existing HTTP parser bridges do not yet relay admission, deadlines and protected provider bodies across their subprocess boundary, so governed execution rejects those routes before I/O. Explicitly selected native routes can coexist with unused bridge registrations. Standalone parser behavior without an orchestration observer is preserved; bridge support requires an acknowledged worker capture protocol.

Read the [API and configuration reference](docs/api.md) for constructor dependencies, callback contracts, defaults and lifecycle details. For the higher-level directory-to-product API, install `knowledge-orchestrator[product]` and follow [Creating knowledge products](docs/products.md). Core workflow execution below remains independently usable.

## Install and run offline

```sh
pip install knowledge-orchestrator
# Optional capabilities:
pip install 'knowledge-orchestrator[yaml,postgres,temporal]'
```

For this checkout, install the local SDK dependencies first, then run `python -m pip install -e packages/knowledge-orchestrator` from the repository root. The package's dependencies contain no local tokenizer, model framework or mandatory database/Temporal client. Parser format extras belong to `document-parser`, HTTP provider extras to the relevant SDK.

```python
from knowledge_orchestrator import (
    Orchestrator,
    OrchestratorConfig,
    ProductSpec,
    default_workflow,
)

orchestrator = Orchestrator(
    OrchestratorConfig(
        workflow=default_workflow(),
        product=ProductSpec(id="my-product"),
    )
)
report = orchestrator.run(b"Northwind supplies sensors.")
outputs = orchestrator.result_outputs(report)
parsed = outputs["parse.result"]  # original SDK ParseResult
chunked = outputs["chunk.result"]  # source-preserving SDK ChunkingResult
print(report.execution_status, report.quality_status, report.capture_status)
```

`python packages/knowledge-orchestrator/examples/offline.py` executes this actual SDK default and a custom adaptive workflow with a conditional branch, join, Pydantic-validated custom schema and two recipes. It asserts retained outputs and full capture, printing only status metadata. Both parts run without network access. From a source checkout without editable installs, prepend the seven SDK package `src` directories to `PYTHONPATH` (see [API reference](docs/api.md#verification-from-a-checkout)).

## Configuration and trusted plugins

[examples/native.json](examples/native.json) and [examples/native.yaml](examples/native.yaml) describe the same workflow and produce equal validated `OrchestratorConfig` objects. YAML needs the `yaml` extra. These are data files: they cannot import arbitrary Python code or supply credentials.

```python
orchestrator = Orchestrator.from_config("examples/native.json")
# Equivalently: Orchestrator.from_config(mapping_or_typed_config)
plan = orchestrator.plan(b"Northwind supplies sensors.")
```

A `WorkflowDefinition` contains `StepSpec` nodes with named input references (`$source`, `parse.result`), named output schema IDs, ordering dependencies and optional `Condition` predicates. The registry rejects cycles, unknown plugins/ports, incompatible schemas and unsupported required capture capabilities before execution. A condition uses `source`, an optional mapping `path`, and `equals`. Joins list every input; a possibly absent branch must be named in `optional_inputs`. Skipped branches produce no invented outputs.

Register executable code explicitly with `PluginRegistry.register(StepPlugin(...))`; configuration names only registered plugin IDs. Plugins have stable revisions, declared input/output schemas, capture capabilities, resources and effect semantics. Use `register_schema(name, validator)` for custom schemas; validators must return exactly `True`, or raise. The runnable example uses Pydantic validation and serializable mappings so a recovered value retains the same schema meaning.

`execute(inputs, context, config)` can be synchronous or asynchronous. A plugin's declared ports must match its step exactly. Recipe `parameters` override each named step's config; only the configured recipe catalog is eligible. Evaluator callbacks receive `(outputs, context)`, planner callbacks `(candidates, available_recipes, context)`, and selector callbacks `(eligible_candidates, product_spec)`. Supply explicit `evaluator_revision`, `planner_revision`, `selector_revision` and `batch_evaluator_revision` for injected callbacks used durably. Local unversioned callbacks receive per-instance pins and cannot establish fresh-instance recovery equivalence. Pin plugin revisions and configuration digests whenever implementations, adapters, schemas or model identities change.

Python plugins, callbacks and injected clients are trusted host code. The SDK is not a sandbox. Capture declarations do not prove a custom provider emitted every transport byte. Use `inspect_capabilities()` to inspect the registered contract before execution. External-effect plugins must declare idempotency/reconciliation; an uncertain unrecoverable write suspends for review. Candidate-only sinks do not publish products.

## Execution, assessment, capture and durability

| Report field | What it establishes |
| --- | --- |
| `execution_status` | Whether the bounded workflow completed, failed, partially completed, was cancelled or suspended. |
| `quality_status` | `provisional`, `assessed`, `qualified` or `failed`, separately from processing success. |
| `capture_status` | Completeness of requested capture. `get_report` projects current expiry/deletion availability without changing accepted history. |
| `durability` | Whether the run store acknowledged durable state; it is independent of sink/graph durability. |

An eligible candidate is retained across a later regression. Incomplete extraction outputs are ineligible by default; set `ProductSpec(allow_partial_outputs=True, ...)` only when the product explicitly permits partial candidates. This opt-in does not establish quality or publication approval. Heuristics and model assessments can yield `assessed`; `qualified` requires matching dataset identity and passing benchmark gates for every requested goal and required gate. A dataset name alone, schema validity, nonempty output, or a model's confidence cannot establish qualification. `ready_for_review` means a selected candidate is available for explicit review; it is not publication approval.

`builtin_registry(parser=..., chunking=..., embeddings=..., extraction=..., evaluator=...)` adapts injected SDK clients. To execute embedding or extraction, include them explicitly with `default_workflow(include_embeddings=True, include_extraction=True)` and inject the matching clients. Existing labeled `entity_extract.evaluation.EvaluationClient` instances and generic evaluator callbacks are supported. The native evaluator checks source retention/completeness, nonempty chunks and SDK conformance; missing semantic gates stay unknown.

`RunContext` supplies per-run `actor_id`, `workspace_id`, `corpus_id`, `ingestion_id`, `source_refs`, `interaction_ref` and annotations. Pass `context=RunContext(...)` (or its mapping) to `plan`, `start`, `run` or `arun`. These are provenance identities supplied by the trusted host, not authentication. SDK producer runs have distinct identities parented to the orchestrator run; producer identity and per-run context survive capture/recovery.

```python
from knowledge_orchestrator import RunContext

report = orchestrator.run(
    b"Northwind supplies sensors.",
    context=RunContext(
        actor_id="reviewer-7",
        workspace_id="research",
        corpus_id="suppliers",
        ingestion_id="ingestion-1",
        source_refs=("source:example",),
    ),
)
manifest = orchestrator.capture_manifest(report.run_id)
```

## Authorization, provider usage and cost

`ExecutionPolicy` holds consent, provider/model allowlists, a revision, optional authorization and a conservative per-attempt cost estimator. `authorizer(action=..., target=..., tenant_id=...)` must return exactly `True`. The host supplies authenticated tenant identity and checks source access, execution, artifact reads, lineage, exports and sink writes. Omitting an authorizer uses the local trusted-host policy; it does not create a shared-service authorization boundary. Never accept a tenant string from an untrusted caller as authentication.

Remote attempts require explicit consent and exact allowed provider/model identities. No policy selects a paid model automatically. Existing SDK attempt hooks account for each actual provider attempt, including failed/retried calls; custom providers must use the context's provider-attempt contract. Deadlines and attempt budgets are shared through batch children. `max_spend` requires an injected conservative monetary reservation estimator and refuses construction without one. The SDK does not estimate tokens or infer unknown provider prices; `usage` comes from reported provider metadata and `cost` can remain unknown. No exactly-once provider execution guarantee is made: an interrupted call before result acceptance can repeat and each actual attempt remains chargeable.

## Full capture, metadata and queries

Full capture is the default. Tool observations retain explicit tool-call lineage linking the originating attempt, observation and protected artifact when available. Protected artifacts retain available source bytes, resolved configuration, intermediate inputs/outputs, normalized provider requests and visible responses, failures, evaluations, planner decisions and staging receipts. SDK HTTP providers can additionally expose raw HTTP capture; arbitrary injected providers advertise only their real capabilities. Infrastructure secrets are excluded; source documents can still contain sensitive content. Do not print payloads, raw exception text or unrestricted exports in application logs.

```python
from knowledge_orchestrator import CapturePolicy

metadata_config = orchestrator.config.model_copy(
    update={
        "capture": CapturePolicy(mode="metadata"),
    }
)
local = Orchestrator(metadata_config)
report = local.run(b"Northwind supplies sensors.")
outputs = local.result_outputs(report)  # live values in this process
view = local.lineage(report.run_id, max_nodes=50, max_depth=8)
export = local.export_run(report.run_id)  # metadata and references only
# Distinct host authorization is checked for include_payloads=True.
```

`result_outputs(report)` restores the selected outputs; pass `run_id` as well when passing a `Candidate` directly. Metadata mode retains live selected outputs until that orchestrator process ends, but provides no captured-body recovery promise. Exclusions, `redact_fields`, `required`, `retention_seconds` and `max_artifact_bytes` are configured through `CapturePolicy`. Missing/excluded/unavailable capture is visible; required capture failure blocks acceptance. Redacted source/output cannot be replayed as its unredacted original.

Field redaction applies to structured payloads and parseable JSON HTTP bodies. Opaque source bytes require exclusion or a host-supplied source sanitization policy; field names cannot safely redact arbitrary documents. Excluding source capture prevents durable source replay. Partial HTTP bodies that cannot be safely redacted are recorded as failed captures.

`lineage(run_id, target=..., direction=..., max_nodes=..., max_depth=...)` is bounded and authorized; truncation stays explicit. `export_run(..., include_payloads=False)` exports JSON metadata with references and hashes. Payload export checks separate permission and artifact availability. Metadata references can themselves be sensitive and require authorization.

`capture_manifest(run_id, tenant_id=...)` projects current retained, expired and deleted availability while preserving the original capture records. `get_report` reflects current gaps as partial capture. Explicit `purge_captures(run_id, tenant_id=..., expired_only=True, kinds=None)` performs authorized deletion, verifies acknowledgement and appends tombstone metadata; it returns deleted artifact IDs. Use `expired_only=False` only for an intentional pre-expiry purge. This deletes the configured artifact objects; it cannot claim complete source or backup erasure.

Retention expiry denies reads; it does not mean physical bytes have been deleted. Hosts must schedule actual cleanup and manage backups, filesystem/database permissions and encryption. File artifacts are stored separately from PostgreSQL metadata; their consistency is not a distributed transaction.

## Recovery and finite batches

`start(source)` captures/pins inputs and returns a run ID. `advance(run_id)` and `await aadvance(run_id)` advance one accepted controller phase. `run`/`arun` execute to a report, `resume`/`aresume` continue an existing run, and `get_report` reads it. Use async APIs inside an event loop. Leases and fencing prevent stale workers from accepting results; provider effects may still have happened before a crash.

```python
from knowledge_orchestrator import CapturePolicy, FileArtifactStore, PostgresRunStore
from sqlalchemy import create_engine

# database_url comes from the host's protected configuration, never workflow JSON.
engine = create_engine(database_url)
store = PostgresRunStore(engine)
store.initialize()  # explicit DDL; or apply migrations/001_run_state.sql
config = orchestrator.config.model_copy(
    update={
        "capture": CapturePolicy(retention_seconds=7 * 24 * 60 * 60),
    }
)
durable = Orchestrator(
    config, run_store=store, artifact_store=FileArtifactStore(protected_artifact_directory)
)
run_id = durable.start(b"Northwind supplies sensors.", tenant_id="tenant-a")
durable.advance(run_id, tenant_id="tenant-a")  # accept the parse checkpoint
# Simulate a new host without its predecessor's process-local output cache.
recovered = Orchestrator(
    config,
    run_store=PostgresRunStore(engine),
    artifact_store=FileArtifactStore(protected_artifact_directory),
)
report = recovered.resume(run_id, tenant_id="tenant-a")
```

The host owns database provisioning, engine disposal, protected directories and retention. Durable execution requires acknowledged durable artifacts, PostgreSQL run state, full replayable capture and explicit retention. Construction does not initialize PostgreSQL. Restore with the same stores and pinned configuration, plugins, callbacks, policy and injected provider dependencies; changing them is not a resume operation. Memory defaults are process-local even when a graph happens to be durable.

`iter_batch(sources, batch_id=..., tenant_id=...)` and `aiter_batch` retain independent document reports and bounded input manifests. Inputs are finite and bounded by configured document/byte limits. The async iterator yields outcomes as they complete; the synchronous facade collects the async result before yielding. Configured concurrency is document concurrency. An injected batch evaluator may request one bounded targeted remediation wave, within the same attempt/deadline budget. For fresh-host recovery of a sealed captured manifest, call `iter_batch(sources=None, batch_id=existing_batch_id, ...)`; do not resubmit a new generator under the same identity. Missing captured children are independent failures, not permission to invent replacement source bodies.

## Optional Temporal and candidate sinks

Import `TemporalExecutor` explicitly from `knowledge_orchestrator.temporal`; importing the package does not load Temporal, SQLAlchemy, model HTTP clients or provision infrastructure. `TemporalExecutor(client, orchestrator, task_queue="ko", resource_queues=...)` requires durable stores. `await executor.submit(source, tenant_id=..., run_id=..., context=RunContext(...))` returns a handle with `status`, `result` and `cancel`. `build_workers` returns unstarted workers; the host supplies the client, trusted factory, authorization and worker lifecycle. Shared workers require explicit host approval. Supplied context is captured by the host and stays outside workflow history. Workflow histories contain bounded identities/resource routing receipts, with protected source/provider bodies retained outside Temporal. Recovery uses the same core state machine and pinned dependencies. Cancellation fences the core before acknowledgement. Production namespace permissions, queue isolation and capacity remain host responsibilities.

`MemoryStagingSink` is tenant-scoped, idempotent candidate storage in memory. `GraphStagingSink` from `knowledge_orchestrator.sinks` uses an injected extraction client, explicit candidate namespace, protected write plan and graph marker reconciliation. It records logical namespace, physical graph identity and mutation receipts. The host must retain idempotency bindings, write plans and coordination state for recovery: a durable graph alone cannot recover the default process-local bindings. No sink performs promotion or publication, and no graph durability implies orchestrator durability.

## Source update orchestration

Install the `sources` extra and inject a `knowledge_sources.SyncClient` through
`sources=`. `plan_update(event, context=..., max_nodes=...)` records a model-free,
immutable preview with source, producer and dependency pins. `execute_update`
stages native processing outputs; `get_update_report`, `cancel_update` and
`resume_update` expose its lifecycle. Async variants have an `a` prefix.

`DependencyIndex` stores immutable versioned records and indexed reverse edges.
Complete matching metadata permits reuse; native extraction uses its existing
incremental window/evidence machinery. Opaque custom plugins default to incomplete
dependencies. Impact beyond the admitted 1–10,000-node budget blocks execution.
Additional wiki or external outputs may register `DependencyRecord` inputs against
source references or accepted output record IDs. They require explicit rebuilding.

Capture and run stores must both be durable for restart recovery. Dependency
acceptance is atomic and replayable after a lost acknowledgement. Withdrawal
requires an actual host serving-denial receipt. Processing does not publish or
approve claims. See [source setup and runtime activation](../knowledge-sources/README.md)
and the [native offline example](../knowledge-sources/examples/offline.py).

## Verification scope

Unit tests exercise bounded adaptation, typed branches, capture, provider policy/accounting, recovery, provenance and candidate staging. Optional PostgreSQL and Temporal integrations require explicit disposable services. Offline examples and replay checks do not establish representative semantic quality, production capacity, disaster recovery or exactly-once effects.

From the repository root, run `python -m pytest -c pyproject.toml packages/knowledge-orchestrator/tests`. From this package directory, run `python -m pytest -c ../../pyproject.toml tests`. Database and Temporal integration tests skip when their explicitly configured services are absent; inspect skips before claiming integration coverage.
