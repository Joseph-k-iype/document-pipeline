# ARCH-06 — dependency-scoped incremental reprocessing

Implemented on `codex/arch-06`; integration tip `91fa9f0` merged before final checks.

## Public behavior

- `ExtractionClient.plan_incremental/aplan_incremental` pins the previous rich
  result, target source, computation context, exact structural maps, authoritative
  accepted checkpoint checksums, and each reuse/extract decision.
- `extract_incremental/aextract_incremental` recomputes the plan under current
  prior/target read authorization. A supplied stale plan conflicts. Rebinding
  uses a checkpoint-store adapter around ordinary extraction, retaining its
  evidence validator, new generation IDs, first-winner acceptance, producer
  provenance, host claim fences, and metadata lifecycle. No second acceptance
  authority or provider retry path was introduced.
- Verified `DocumentSection`/`SectionFingerprint` ranges support exact offset
  relocation. Unique source block section paths support whole-block reuse;
  ambiguous repeats and unknown mappings fall back. Multi-span assertion support,
  mention/entity links, qualifier/quantity references, lexical source time,
  precision, and support assessments are rebound to target source IDs.
- Optional computation pins are omitted when absent, retaining legacy serialized
  defaults. Existing source-bound cache/generation identities are unchanged.
- Current extraction/rebinding uses child execution contexts preserving caller
  scope. Previous provenance is imported unchanged, and content-free reuse events
  identify the consumer. Provider usage reflects current calls only.
- Reviewable `supersede`/`remove` proposals require exact mapped support for a
  replacement; they never approve, promote, or delete a claim. No new graph
  adapter calls were added. The host retains its existing governed draft-candidate
  staging behavior and preserves approved curation.
- Runtime preview reloads accepted candidate/rich artifacts, captures a protected
  plan artifact and prior SDK artifact, and publishes reuse/extract counts.
  Submission/execution retain existing consent, revision, expiry, claims, and
  dispatch controls; execution consumes the captured plan. Incremental outcome
  links follow the accepted winner rather than a losing artifact association.

Public contracts live in `entity_extract.incremental`: `SourceRange`,
`SectionMapping`, `WindowDecision`, `ChangeProposal`, `IncrementalPlan`, and `IncrementalResult`. The last two are exported
at SDK top level. Feature documentation:
`packages/entity-extract/docs/incremental.md`; runnable offline mechanics example:
`packages/entity-extract/examples/incremental_reprocessing.py`.

## Test-first evidence

The first SDK public fixture failed with missing `plan_incremental`, then passed
with one unchanged window reused and one changed window extracted. Qualified
multi-span/temporal fixture exposed source-time remapping/type fidelity during the
slice; its final assertions include target references, preserved precision,
remapped assessment IDs, distinct consumer run, and zero current provider usage.
The runtime public preview/submit/worker fixture initially exposed the host's
candidate artifact location; it now verifies captured-plan consumption, no extra
provider call, and unchanged immutable parse.

Additional public regressions cover:

- exact fingerprint/range relocation, new IDs, repeated/ambiguous structural paths;
- deep global-preview invalidation, versioned opaque planner fallback, and actual
  inspect-neighbor cross-block support invalidated by changed or removed distant
  source;
- source policy/model drift, stale plan rejection, current previous-read denial,
  and host ACL revocation after preview;
- legacy missing pins and absent-field serialization;
- strict-mode omitted proposals re-extracted with target evidence;
- lost evidence yielding proposed removal while all accepted claims remain
  candidates and no approval/delta/storage receipt is invented.

Final commands and outcomes are recorded below after the checks complete.

## Deliberate limits

Deep previews/global layout and opaque extensions conservatively invalidate work;
strict checkpoints with separated out-of-vocabulary findings are re-extracted.
No opaque retriever runs during preview. Whole-source upstream chunk/embedding
fingerprints remain conservative pins, so this release does not promise partial
reuse for every pipeline representation. Parser structural references that cannot
be mapped unambiguously across source versions likewise fall back. No fuzzy quote
relocation, edited-document host endpoint, graph deletion/promotion, or automatic
review decision was added. Offline fixtures demonstrate mechanics, not semantic
model qualification or measured production cost savings.

The initial RDF worker initialization failures were an environment packaging
issue affecting baseline host fixtures too. Root restored actual updated wheels;
subsequent broad SDK/host runs used healthy isolated RDF workers and real isolated
PostgreSQL. No launcher/security workaround was added to application code.

## Verification

Test-first slices used public SDK/runtime methods and external completion-provider
fixtures. Initial red: missing `plan_incremental`; exact range relocation red:
whole-block-only mapping invalidated a verified moved section. Green coverage:
unchanged/changed sections, fresh canonical identities, Unicode-safe original
span offsets, repeated structural ambiguity, source-policy/model drift, current
prior-source denial, stale plan rejection, opaque planner fallback, strict
out-of-vocabulary retention, qualified multi-span/source-time/assessment rebinding,
producer versus consumer executions, returned-only usage, and reviewable removals.
A deep inspect-neighbor fixture produces actual accepted cross-block support;
changing or removing the distant source invalidates the consuming window.

Commands/results:

- `python3 /tmp/entity-arch-test.py packages/entity-extract/tests
  tests/test_reprocessing.py tests/test_runtime_partial_extraction.py
  tests/test_disclosure.py -q`: **228 passed, 6 skipped**, 61.47 seconds. Skips are
  explicit live-backend integration tests, not expected failures. Real isolated
  PostgreSQL and isolated RDF workers were exercised. Five existing SWIG
  deprecation warnings remain.
- Focused incremental suite (including final Unicode offset regression): **12 passed**; no network/judge calls.
- Ruff check of every changed Python source/test/example: passed.
- Mypy of incremental/client and the three modified runtime modules: passed.
- Offline example: complete; window decisions `[reuse, extract]`, proposed changes
  `[supersede, remove]`; no semantic qualification or invented usage/cost.
- `git diff --check`: passed.

The first RDF worker rerun failed during isolated module initialization after an
environment editable-package refresh. Root repaired the environment by installing
updated wheels; the broad green run above includes the same runtime tests.

## Precision and scope limits

Reuse is intentionally conservative: whole-block structural equality is required
without verified finer ranges; deep previews, opaque/global consumers, unknown
legacy pins, strict omitted findings, and source-bound upstream generation
fingerprints can require full extraction. No claim is made that every pipeline
representation saves calls after an edit. Original action details remain in the
protected producer artifact rather than appearing as new consumer agent actions.

There is no new host edit endpoint, automatic graph removal, promotion, approval,
ontology change, retraining, tokenizer, or benchmark infrastructure. All model,
source, ontology, scope, reference/entitlement, prompt, policy, and upstream-profile
identity inputs use the shared original fingerprint builder; new computation
pins add source-policy context without changing existing cache identities.
