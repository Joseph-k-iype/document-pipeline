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
