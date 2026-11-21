# Reproducible extraction experiments

Run `python packages/entity-extract/examples/qualification.py` with the SDKs on
`PYTHONPATH`. This offline example replays synthetic responses for six reviewable
cases through joint, staged, and deep extraction in guidance and strict modes.
The 36 case outcomes exercise experiment and grounding mechanics; they do not
measure real model quality. The fixture labels are editable for review and have no
adjudication or representative-corpus claim. Retrieval and answer scorecards stay
unassessed because this example supplies neither downstream observations nor judges.

Use `entity_extract.qualification.ExperimentRunner` with explicit clients,
`ExtractionVariant.from_client`, a `QualificationDataset`, category-specific
`EvaluationClient` instances, current host authorization, and explicit
`AcceptanceThreshold` records. `run` and `arun` preserve ordered cases/variants.
Client configuration/provider identity is checked before each case and after the
SDK returns. Changing a prompt, model identity, source, ontology, class scope,
labels, scorer, threshold, or variant revision changes the comparison identity.
Model revision remains unknown unless the configured provider reports one. A reported
revision becomes a qualification pin only when the host provider explicitly marks
`revision_status=pinned`; a model display name does not establish immutability.

The default `MemoryExperimentCatalog` rejects changed immutable revision pins in
one process and reports `catalog_durable=false`. Share it across local runners, or
supply a host adapter implementing atomic `pin_many(pins)` to retain immutable
scoped pins across process restarts. The adapter must compare all proposed pins
before accepting any, reject a changed digest, and declare its actual `durable`
capability. No migrations, durable acceptance, or host approval is implied by the
memory catalog. Revisions for source/case changes and label changes are pinned
separately, so updating a label revision cannot overwrite a source revision.

Full reports retain original SDK results, exact source spans, hashes, metadata,
and producer provenance. They contain protected source content: store them only in
an authorized host artifact destination. The example prints a content-free summary;
`--output` writes the full report only to an explicitly supplied path. Authorization
receives typed datasets/cases for experiment, read, observation, evaluation, case
acceptance, and final acceptance; permission is not transferred by the report.

An optional explicit `observer(case, result)`, with a required pinned
`observer_revision` included in comparison identity, returns `ExperimentObservation`
with retrieval-evidence or answer data and its actual provenance/metadata. Missing
observations, labels, or evaluators remain unassessed. Each actual category
assessment has an independent evaluation execution. Host scorers can return their
legacy numeric tuple or `ScoredObservation` containing actual governed judge
provenance/metadata. Import checks scope and immutable identities. External judges
remain host-controlled; the experiment runner invokes no hidden judge or model.
`judge_refs` retains supplied identities and does not invent judge evidence.

Scorecards report case counts, labeled/assessed/failed counts, metric denominators,
and declared quality slices. Missing extraction/scoring results receive an explicit
zero penalty in aggregate metrics, rather than disappearing; no synthetic EvalRun
or external call is created for them. `failure_denominators[metric_id]` declares
units for a failed case (default one case). Mean/macro aggregate per case; micro
uses returned denominators; sum/count sum returned observations. Partial SDK output
and scorer failures prevent a threshold from passing, even when its numeric value
would pass. Unassessed/zero-denominator metrics do not pass thresholds. Threshold
direction must match the pinned metric definition.

Durations are measured with the monotonic clock. Usage totals include only actual
SDK-returned extraction measurements; missing measurements stay unknown. Completeness
requires the same reported keys across complete cases. Costs are absent unless
returned by the producer. Downstream/judge usage stays in its own governed evidence
and is outside `usage_scope=extraction_only`.

`qualified` applies only to explicitly thresholded categories in the host-declared
representative scope. It requires adjudicated-label review references, explicit
model-purpose variants with explicit pinned model revisions, passing thresholds, and no
case failures. The SDK does not adjudicate labels or verify representativeness from
a reference string. Fixture datasets/variants always remain unqualified, even when
all mechanics thresholds pass. Feedback does not change labels or qualify a model.


Failed scorer evidence remains protected evidence. `EvaluationClient` validates
and authorizes each `ScoredObservation` using `import_scorer_evidence` before
importing its provenance or metadata. Metadata may be supplied independently of
provenance. If a later scorer fails, the original exception receives `.metadata`
containing only already-observed metadata (or `None`), after a current
`read_evaluation_failure` check whose subject is that typed `MetadataBundle`.
A denied check raises `SecurityPolicyError`; it does not return the protected bundle.

`ExperimentRunner` independently checks `read_evaluation_failure` for the failed
child `ProvenanceBundle` and, when present, the `MetadataBundle`. Callbacks must
handle these actual typed subjects. The runner revalidates exact child execution
scope and metadata tenants before returning either. Failed `CaseEvaluation`
outputs retain those observations with `metrics=()` and no synthesized completed
`EvalRun`. Judge calls are absent when none were observed. Scorer exception
messages and arbitrary exception attributes are not copied into reports.
