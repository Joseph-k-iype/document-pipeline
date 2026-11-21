# ARCH-09 delivery artifacts

Status: delivery artifacts integrated. [ARCH-09 closure](ARCH-09.md) and
[verification](verification.md) record final configured checks and independent
review resolution. This delivery report does not establish production semantic
quality.

The schema exporter selects public contract classes explicitly. It emits canonical
shared metadata and explicitly named historical `Legacy*` shapes, completed-window
snapshots, qualification datasets/reports, projection interchange and graph
materialization plans/reconciliation decisions and all six incremental contracts. `schemas/entity_extract/README.md`
explains version selection and JSON Schema's limits alongside runtime grounding,
checksum and authorization checks.

The SDK README links the qualification/projection scope, documents explicit
extension revisions, distinguishes memory acceptance from durable storage, and
exposes graph plan recovery and abandonment. Storage setup describes explicit
PostgreSQL migrations and existing-ledger authority. ADR 0013 records coherent
source-bound acceptance and separate graph/metadata commits; glossary additions
name accepted windows, graph materialization plans, evidence projections and incremental extraction plans. The incremental README/ADR links document conservative dependency reuse, target-generation rebinding and reviewable change proposals.

The new offline materialization example uses a fresh client to recover an exact
accepted plan through graph markers without advancing graph revision. Optional
protected output includes the full plan and reconciliation artifact; stdout
contains counts and explicit nondurable states only.

Checks on the source imports (current project Python, not older installed wheels):

- Exported 71 schemas; every file passes `jsonschema.Draft202012Validator.check_schema`
  and a second generation reproduces the files byte-for-byte. System Python's
  `jsonschema` 4.26.0 validates artifacts; the project environment has no such extra.
- Real offline example artifacts validate against `ExperimentReport`,
  `GraphRAGExport`, `EntityNeighborhood`, `WritePlan`, `PlanReconciliation`,
  `IncrementalPlan` and `IncrementalResult` schemas.
- Existing checkpoint example reports four initial provider calls and zero calls
  on fresh-client recovery. Pipeline and lifecycle examples complete successfully.
- Projection example reports an exact serialized-result round trip, three reified
  entity rows, two structural relationship rows and three original source excerpts.
- Qualification example produces 36 fixture outcomes and six passing mechanical
  thresholds, with `qualified=false` and `usage_complete=false`.
- Materialization example reports one observed receipt, zero reapplied mutations,
  `plan_durable=false` and `coordination_durable=false`.
- The incremental example reports window decisions `[reuse, extract]`, change
  proposals `[supersede, remove]` and completion. Actual plan/outcome artifacts
  validate, including the optional computation/source-window pins.
- Ruff lint and formatting pass on the exporter and new example. Mypy passes on
  both changed Python files. Local documentation links resolve; `git diff --check`
  passes. Requested materialization/projection/storage Markdown code fences
  are formatted. The required source/tests/packages formatting check passes; an
  exploratory repository-wide check identified two unchanged historical research
  notes outside that check, left untouched by instruction.

No extraction behavior changed in this delivery slice; existing approved public
seams supply the executable examples. Real-provider quality, durable multi-process
behavior and full integration verification are established only by their dedicated
checks, not these fixtures. Regenerate schemas if final review changes contracts.
