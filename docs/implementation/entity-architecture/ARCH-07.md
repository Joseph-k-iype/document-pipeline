# ARCH-07 — Reproducible semantic qualification

Status: implemented and verified on `codex/arch-07`; awaiting integration.
Requirement: [spec A7](spec.md#a7-reproducible-semantic-qualification).

## Delivered behavior

`entity_extract.qualification` supplies typed versioned datasets/cases, explicit
provider/configuration variants, immutable scoped pins, thresholds, case outcomes,
category scorecards, and experiment reports. The public runner supports sync and
async execution with stable ordering and comparison identities. It retains full
accepted SDK results and their exact evidence, hashes, metadata, and original
provenance. Child executions preserve caller tenant/workspace/corpus/actor/policy
and source scopes. Client/provider drift and conflicting metric snapshot identities
reject acceptance under the original pins.

Scoring reuses `EvaluationClient`; extraction correctness, retrieval evidence, and
answer quality remain separate executions and scorecards. Explicit downstream
observers may supply actual retrieval/answer outputs and evidence. No downstream
model/judge is selected or invoked implicitly. `ScoredObservation` extends legacy
numeric scorer tuples with actual host-governed provenance/metadata; existing
atomic provenance composition retains original producer IDs and durability, checks
tenants/conflicts, and keeps the consumer's execution independent. Evaluation
metadata now accepts its entire bundle atomically through `put_bundle`.

Failed and partial cases remain in totals, denominators, and quality slices.
Failures use a declared zero-penalty aggregation policy, not fabricated score or
EvalRun records. Threshold directions bind to metric definitions; micro metrics
use denominators. Durations are measured, usage is the actual returned extraction
usage, and missing usage/cost remains unknown. Model revisions are never inferred.

The explicit offline example compares three strategies in two vocabulary modes
across reviewable fixtures for negation, Unicode/repeated quotes, distant multi-span
support, year precision, and ontology guidance/strict mode. Its labels are not
adjudicated. All mechanics thresholds can pass while `qualified` remains false.

See [example contract and limitations](../../../packages/entity-extract/examples/QUALIFICATION.md).

## Red/green evidence

The approved seam is public experiment execution plus evaluation metadata acceptance.
Red checks observed absent experiment interfaces, failed cases disappearing via an
exception, missing category thresholds/usage, mutable revision reuse, NaN scorer
results escaping the report, incorrect micro averaging, tenant-only child scopes,
mid-case client drift, conflicting metric IDs, partial output passing thresholds,
and absent governed scorer evidence transport. Each was followed by its focused
implementation and passing public check. The atomic-store check first observed a
metric definition persisted before a denied EvalRun; whole-bundle acceptance now
leaves the store unchanged.

Final verification after merging the current integration tip:

- `python3 /tmp/entity-arch-test.py packages/entity-extract/tests -q`:
  **139 passed, 6 optional graph-backend tests skipped**, five existing SWIG warnings.
- `python3 /tmp/entity-arch-test.py packages/entity-extract/tests/test_experiments.py
  packages/entity-extract/tests/test_lifecycle.py -q`: **24 passed**.
- Standalone experiment suite: **16 passed** (including 36 fixture outcome combinations).
- Ruff checks/formatting and mypy for both implementation files passed.
- Offline example: 36 outcomes, six mechanics thresholds met, `qualified=false`,
  `usage_complete=false`; no external model selected or called.

The final experiment checks also bind downstream evaluations to the exact observed
artifact digest, pin the downstream observer revision, and keep model revision
status reported/unknown unless the configured host provider explicitly supplies a
pinned revision. No expected failures remain.

## Limits

Default pin storage is process-local and explicitly nondurable; host adapters own
durable pin authority. Full experiment reports are protected content artifacts,
not metadata-only telemetry. Host-declared review/representative-scope references
are not proof that the SDK performed adjudication. Missing retrieval/answer
observations remain unassessed. No benchmark capacity or real model-quality claim
is made. Scorer/judge usage remains in its governed evidence, outside the explicitly
extraction-only usage totals.
