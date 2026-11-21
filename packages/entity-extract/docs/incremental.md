# Incremental extraction

`ExtractionClient.plan_incremental(previous, source, **extraction_options)` returns
an `IncrementalPlan`. `extract_incremental(previous, source, plan=plan,
**extraction_options)` returns an `IncrementalResult` containing the new SDK
result and reviewable change proposals. Async counterparts are
`aplan_incremental` and `aextract_incremental`. Options are the same context,
policy, ontology, class scope, reference data, entitlement definitions, and audit
sink used by extraction. No provider calls occur during planning. The offline
[example](../examples/incremental_reprocessing.py) demonstrates reuse mechanics;
it makes no model quality or cost claim.

```python
plan = client.plan_incremental(previous_result, edited_document, context=context)
outcome = client.extract_incremental(
    previous_result, edited_document, plan=plan, context=context
)
new_result = outcome.result
for proposal in outcome.changes:
    assert proposal.state == "proposed"
```

Both calls reauthorize the previous and target source reads. Execution recomputes
the plan from current authoritative checkpoints and current configuration; a
changed source, context, model, prompt, policy, ontology, class scope, reference
version, or checkpoint checksum rejects a captured stale plan. The caller's
execution context supplies scope, and extraction/rebinding use fresh child runs.
A plan does not grant permission, approve a claim, or authorize a graph write.

## Reuse eligibility

A target window can reuse only a completed accepted checkpoint with complete,
explicit dependencies and a matching computation fingerprint. Existing
source-bound cache fingerprints and generation identities retain their meaning.
The optional computation pin is separate; older results/checkpoints without it
use full extraction. Absent optional pins serialize in their legacy shape.

Mappings require the same logical document and unique source structural paths.
Parser `DocumentSection` ranges and `SectionFingerprint` records are verified
against exact source bytes and source-bound digests. Unique block section paths
provide whole-block mappings. When no path exists, an unchanged block identity
is accepted only within the same source descriptor/version. Repeated text alone
never identifies a section. Missing/ambiguous sections, edited consumed ranges,
or windows that split/merge differently require extraction. A verified range
mapping may relocate an unchanged section within a block; there is no quote
search or Unicode normalization.

All admitted source and context dependencies must map exactly. Deep extraction
consumes previews of every window, so source/layout changes conservatively
invalidate deep work. Opaque planners, verifiers, resolvers, context readers,
ontology retrievers, and custom strategies require full recomputation. Planning
never invokes an opaque ontology retriever. Its target context is explicitly
unresolved until ordinary extraction. Strict-mode checkpoints containing
out-of-vocabulary findings are re-extracted so separated proposals retain target
source support. These conservative decisions are visible on each window.

Chunk/embedding result fingerprints and profile metadata remain invalidation
inputs. Some upstream fingerprints bind the entire generation; edited pipeline
results with those fingerprints therefore fall back to full extraction. This
version does not promise section-level savings for every parser/chunk/embed
pipeline representation. Passing original, structurally mapped document artifacts
supports section reuse without replacing evidence with summaries or vectors.

## Validation, lineage, and change proposals

Reuse reconstructs the accepted output (including semantic repairs), validates
it against the original source, and maps every mention/assertion span to the
target. Qualifier, quantity, and lexical source-time references are rebound.
Ordinary extraction validation mints target-generation mention/entity/assertion
identities, support groups, and graph metadata. Assessments are remapped to those
assertions without being turned into approvals.

The configured checkpoint store accepts the rebound target window with its usual
first-winner/CAS/fence semantics; ordinary extraction reloads and validates that
winner. There is no second acceptance authority. Producer provenance remains
linked and unchanged, while content-free incremental reuse events describe the
new consumer. Reused calls are not reported as current provider usage. Original
producer action details remain in the previous protected artifact; current result
actions describe rebinding/cache consumption, not replayed agent calls.

`ChangeProposal` offers `supersede` only when semantic qualifications and exactly
mapped support agree with replacement candidates. Lost/edited evidence produces
`remove` proposals. Every proposal remains `proposed`. Extraction does not delete,
promote, approve, or otherwise mutate graph records.

## Host runtime

For SDK-configured extraction, `DocumentRuntime.preview_reprocessing` reloads the
accepted candidate/rich artifact pair under current authorization and captures a
protected incremental plan artifact. The public preview reports reuse/extract
counts. Submission retains existing consent, document revision, expiry, claims,
and dispatch checks. Execution loads the captured prior rich result and plan,
rechecks current inputs/policy, and stores the incremental outcome artifact beside
the accepted candidate/rich artifact pair. Cache conflicts reload the winning
association, including incremental artifact links.

Host reprocessing still operates on its captured immutable parse. Edited-source
reprocessing is the SDK API; this feature does not introduce a new host document
edit endpoint. Ontology/scope/config changes generally invalidate affected work.
Existing approved curation is preserved and change proposals do not replace host
review, release, or graph authorities.
