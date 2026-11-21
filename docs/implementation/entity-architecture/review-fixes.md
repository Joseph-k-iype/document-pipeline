# Final review corrections

## Host Jena execution boundary

The three public Jena integration tests failed with `ModuleNotFoundError` because
SDK validation methods imported a host runtime that the independent package does
not contain. The SDK now accepts explicit protected-artifact and sandboxed-executor
factories. Missing capabilities fail closed with `CapabilityUnavailableError`.
The host compatibility adapter supplies its existing `LocalArtifactStore`,
`OntologyExecutor`, and unchanged resource limits. The process launcher, OS egress
denial, disk-backed staging, and source-scoped blank-node handling remain host-owned.
There is no SDK import of `knowledge_docs` or a runtime module.

Red: all three Jena tests failed on the nonexistent SDK runtime import.
Green: the same three tests passed, including real Jena 6.2.0 and the fake executable
that requires OS network denial. Tool binaries were used through an untracked
worktree symlink; no binaries or environment-specific paths enter the change.

## Failed evaluation evidence

A public experiment with two scorers now retains the validated failed child audit
bundle when the second scorer raises after the first imports actual governed judge
calls. The runner binds failure provenance to the exact evaluation execution,
revalidates typed payloads, record identities and tenant scope through shared
provenance composition, and requires current `read_evaluation_failure` authority
before returning it. Denial fails closed. Arbitrary exception attributes and
exception messages are not serialized.

The case remains failed and remains in score denominators. It has no completed
`EvalRun`, metric results, or invented scorer metadata. Failure before observed
judge evidence retains only the actual failed audit and has no external calls.

Red: the new multi-scorer experiment returned `provenance=None`, discarding observed
judge calls. Green: the regression retains original call identities and the failed
child execution; a second parameter denies current access and rejects the read.
The earlier invalid-score regression now checks truthful failed audit evidence and
absence of judge calls instead of requiring all failure evidence to be discarded.

## Focused verification

From this worktree, the disposable-PostgreSQL test helper with a private environment
selecting the worktree SDK and existing development dependencies ran:

- `tests/integration/test_ontology_worker.py`
- `packages/entity-extract/tests/test_experiments.py`
- `packages/entity-extract/tests/test_integration_contracts.py`

Result: **39 passed**, five existing SWIG deprecation warnings, 12.68 seconds.
Ruff checks and formatting passed for all four changed Python files. Mypy passed
for all three changed source modules. The private environment avoids the normal
shared development environment's older installed SDK wheel inside isolated worker
processes. Final installed-wheel qualification and the full suite remain integration
checks owned by the parent implementation task.

## Repeated coordinator cancellation

Red: a public `MemoryNamespaceCoordinator` waiter cancelled twice while its
acquisition thread was blocked discarded the acquired lease after the holder
released it. A subsequent namespace acquisition failed with the configured busy
timeout. The first shield protected acquisition only until the initial
cancellation; directly awaiting its task during cleanup exposed it to the next one.

Green: cancellation now transfers acquisition and its single release into one
cleanup task. The caller shields that task and continues waiting through repeated
cancellations. Cleanup retains ownership until the bounded acquisition either
fails or returns a lease and its release finishes, then preserves the caller's
original cancellation. It performs no retry or additional release.

The regression covers both releasing the holder before acquisition timeout and
leaving it held until the bounded timeout expires, followed by successful namespace
reuse. The full materialization recovery module, including the existing real
PostgreSQL advisory-lock cancellation case, passed: **23 passed in 3.86 seconds**.
Ruff, formatting and mypy passed for the changed module/tests. This follow-up is
based on integration `91fa9f0`; no coordinator policy or timeout configuration changed.

The same review also confirmed queued release cancellation in `awrite`'s `finally`
block. A public writer regression occupies a single-worker executor after final
audit acceptance, cancels the writer twice while its release is queued, then
attempts namespace reuse. Before the fix the next acquisition timed out; afterward
it succeeds and the graph retains its one actual committed revision.

A shared cleanup awaiter now protects both acquisition cleanup and each owned
lease release in write, reconciliation, and abandonment. It dispatches release
once, waits through repeated caller cancellation, consumes the cleanup outcome,
and then propagates cancellation. Existing synchronous release failures still
propagate when the caller was not cancelled.

After merging integration `260634d`, the recovery and graph adapter modules passed
with actual FalkorDB/Neo4j qualification enabled: **38 passed in 5.49 seconds**.
This includes all six real graph cases and the real PostgreSQL cancellation test.
Ruff and formatting passed for the three changed Python files; mypy passed for
both affected source modules. The two cancellation regressions were each observed
red through public coordinator/writer interfaces before their fixes.

## Shared accepted-window reconstruction (optional standards finding)

The two accepted-window-to-model-output conversions now share the pure
`checkpoints.restore_accepted_output` helper. Ordinary checkpoint reuse passes no
transformations; incremental rebinding supplies explicit span and reference
mappers. The helper preserves first-appearance entity order and last accepted
mention fields, all assertion qualifiers/quantities and source-time references.
Both callers retain their original source and canonical-identity validation; the
helper itself performs no access, I/O or identity assignment.

Existing public checkpoint, incremental and recovery tests passed before and after
this review refactor: **28 passed in 3.17 seconds** before and **28 passed in 2.45
seconds** after. The execution/cache suite also passed: **16 passed in 1.23
seconds**. Mypy passed for all three source modules; Ruff and formatting passed.
No internal helper tests or new behavior were added.
