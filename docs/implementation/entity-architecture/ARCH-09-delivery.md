# ARCH-09 delivery artifacts

Status: delivery work in progress; full configured verification, final code review
and ticket closure remain owned by the integration task. This report does not
close ARCH-09 or establish production semantic quality.

The schema exporter selects public contract classes explicitly. It emits canonical
shared metadata and explicitly named historical `Legacy*` shapes, completed-window
snapshots, qualification datasets/reports, projection interchange and graph
materialization plans/reconciliation decisions. `schemas/entity_extract/README.md`
explains version selection and JSON Schema's limits alongside runtime grounding,
checksum and authorization checks.

The SDK README links the qualification/projection scope, documents explicit
extension revisions, distinguishes memory acceptance from durable storage, and
exposes graph plan recovery and abandonment. Storage setup describes explicit
PostgreSQL migrations and existing-ledger authority. ADR 0013 records coherent
source-bound acceptance and separate graph/metadata commits; glossary additions
name accepted windows, graph materialization plans and evidence projections.

The new offline materialization example uses a fresh client to recover an exact
accepted plan through graph markers without advancing graph revision. Optional
protected output includes the full plan and reconciliation artifact; stdout
contains counts and explicit nondurable states only.

Checks on the source imports (current project Python, not older installed wheels):

- Exported 65 schemas; every file passes `jsonschema.Draft202012Validator.check_schema`
  and a second generation reproduces the files byte-for-byte. System Python's
  `jsonschema` 4.26.0 validates artifacts; the project environment has no such extra.
- Real offline example artifacts validate against `ExperimentReport`,
  `GraphRAGExport`, `EntityNeighborhood`, `WritePlan` and `PlanReconciliation` schemas.
- Existing checkpoint example reports four initial provider calls and zero calls
  on fresh-client recovery. Pipeline and lifecycle examples complete successfully.
- Projection example reports an exact serialized-result round trip, three reified
  entity rows, two structural relationship rows and three original source excerpts.
- Qualification example produces 36 fixture outcomes and six passing mechanical
  thresholds, with `qualified=false` and `usage_complete=false`.
- Materialization example reports one observed receipt, zero reapplied mutations,
  `plan_durable=false` and `coordination_durable=false`.
- Ruff lint and formatting pass on the exporter and new example. Mypy passes on
  both changed Python files. Local documentation links resolve; `git diff --check`
  passes.

No extraction behavior changed in this delivery slice; existing approved public
seams supply the executable examples. Real-provider quality, durable multi-process
behavior and full integration verification are established only by their dedicated
checks, not these fixtures. Regenerate schemas if final review changes contracts.
