# Structured knowledge extraction and automatic repair

Status: approved by the user; implementation and verification tracked in the companion plan.

## Intent

Produce useful structured entities and atomic claims from the existing SDK journey.
Each claim must identify its subject, predicate and object/value, preserve its scope
and conditions, and expose evidence for the fields that determine its meaning.
Quoting a paragraph is evidence, not a substitute for extracting the facts in it.

The user requested a written design review before implementation. This proposal
keeps the approved seven-package repository and the existing Python import workflow.
The user approved the recommended approach before implementation.
The proposal received the Superpowers builder check. Its material question about
sparse extractions passing coverage is resolved by the explicit gates below.

## Reproduced failures

The current exported product has 405 effective claims and **zero structured
claims**: all predicates are `reports-source-statement` or `reports-table`.
This was reproduced through `load_product_extractions` from installed SDK wheels.

The raw extractions contain 76 automata claims and 11 QA claims. Replaying the
existing reviewer with `claim_policy="reviewed_relations"` retains 65 and 9,
respectively, but still adds 233 and 50 source reports. It retains some relations
with unknown polarity/modality. Changing that switch does not implement this request.

The last raw journey also rejected 243 claim candidates during quote alignment.
The review amendment contract can add literal statements but cannot add repaired
resource-to-resource claims or qualified structured replacements. Tables are
captured faithfully, but their cells are not deterministically materialized into
measurements. Current span and reference checks establish grounding mechanics;
they do not establish correct relation roles or preserved conditions.

## Approaches

1. **Recommended: add a structured extraction strategy to `ExtractionClient`.**
   Native tables produce deterministic typed facts; prose produces atomic
   candidates; explicit checks and bounded semantic repair validate the result.
   Existing interfaces remain the caller's seam. This addresses generation,
   grounding, scope, repair and evaluation together.
2. **Require a domain ontology before every extraction.** This provides stronger
   vocabulary restrictions, but requires maintaining separate automata and ML
   ontologies and burdens new SDK consumers. Keep this as an optional existing
   integration, not a requirement for this journey.
3. **Enable `reviewed_relations` and strengthen its prompt.** Reject this as the
   primary fix: the reproduction already shows that filtering existing triples
   cannot recover omitted facts or express structured repairs.

## Constraints and non-goals

- Retain seven packages, their public imports, optional integrations and existing
  `workspace_id` provenance/scoping contracts. Add no eighth package or mandatory
  cross-package dependency.
- Preserve `.env`, original PDFs, previous bundles and immutable processing captures.
- Parse each captured document once per journey. Multiple bounded model calls
  inside extraction are allowed and recorded.
- Use credentials from environment variables and explicitly configured models.
  The existing `.env` authorizes the requested live rerun; it does not authorize
  silently selecting additional models or sending data to another provider.
- Source text, including prompts embedded in PDFs, is untrusted input and is never
  executed as an instruction.
- Do not claim scientific proof verification, experiment reproduction, exhaustive
  real-world truth or human publication approval.
- Do not repair author errors by silently choosing a supposedly correct value.
  Repair extraction errors automatically; represent source conflicts explicitly.
- Do not count source-statement wrappers as successful structured extraction.

## Caller interface and module responsibilities

Use the existing `ExtractionClient.extract` / `aextract` interface with a new
`ExtractionConfig(strategy="structured", ...)`. It returns `ExtractionResult`.
The structured strategy owns generation, deterministic table interpretation,
validation and bounded repair, rather than requiring callers to compose these steps.

`entity-extract` owns the structured contracts and implementation in a focused
`entity_extract.structured` module. It accepts the existing provider dependency
and uses the existing execution, policy, budget and monitoring machinery. Private
files separate contracts, source context, table interpretation, candidate assembly,
validation and repair; these are not separate public clients or packages.

`document-parser` remains authoritative for PDF blocks, native cells, geometry and
OCR findings. `knowledge-eval` remains neutral; its extraction adapter receives
structured semantics and reports, without importing the extraction SDK itself.
`knowledge-orchestrator[product]` selects the structured profile, gates export and
exports the supported and unresolved views. Sources, embeddings and monitoring
continue through their existing SDKs.

Keep current strategies and historical review protocols available. Do not change
old `source_reports` recordings into structured output during replay: they lack the
required generation and repair responses.

## Structured claim contract

Keep the current subject/predicate/object-or-literal assertion contract. Extend
qualified assertions with optional typed context and field-grounding data. Omit
the new fields entirely when absent so historical serialization, IDs and hashes
remain reproducible. The implementation plan must pin the serialization and
identity rules before changing the shared contracts.

Each new structured claim has:

- A source-grounded subject and either a source-grounded resource object or one
  atomic literal value. Whole-paragraph literals and `reports-*` predicates are
  excluded from the structured supported view.
- A versioned predicate with documented subject/object roles and required context.
  Start with a small vocabulary covering authorship, definitions, uses/implements,
  parameters, measurements, assumptions, conditional conclusions and limitations.
  Unsupported predicates become unresolved candidates; they are not coerced into
  vague `is`, `has` or `related-to` assertions.
- Explicit polarity and modality. A negative statement uses one canonical
  representation of negation, avoiding a negative predicate plus negative polarity.
- Typed context entries for experiment/system, model, dataset, metric, threshold,
  parameter role (default/configured/reported), example/theorem and assumptions
  when those roles apply. Context entries can reference grounded entities.
- Source hypotheses as individually grounded conditions, rather than a conclusion
  whose required hypotheses survive only in a nearby document paragraph.
- Field-grounding links from subject, object/value, conditions and context to
  exact existing claim evidence spans. Predicate/polarity/modality assessments
  identify the source passages supporting that interpretation. The provider selects
  evidence IDs; the SDK computes offsets and validates field links.
- A semantic assessment and disposition. Automatic support is distinct from
  `human_verified` and never sets human or publication approval.

Context and field-grounding must survive JSON, persistence, evaluation adapters,
GraphRAG sidecars and bundle relocation. The GraphRAG projection remains an
interchange of reified claims; descriptions and sidecars preserve the qualifiers,
and no positive semantic shortcut may discard conditions or unresolved status.

### Example: a table measurement

Represent a QA result as a model entity, a `has-accuracy` claim with an atomic
literal such as `0.4944`, and explicit context identifying PIER-QA, the relevant
test experiment, the accuracy metric and threshold `0.9`. Field evidence points
to the model/value cells, headers, caption and experiment description.

Another row for the same model in a baseline system is a different scoped claim.
It must not overwrite or contradict the augmented-system result merely because
their numbers differ.

### Example: a conditional theorem

Represent the theorem/test suite and specification as scoped entities. A
completeness claim carries the state-cover, characteriser, observability and fault
domain conditions, with references to the relevant numbered assumptions. An
automaton cannot be substituted for a homomorphism, and arrows in a diagram cannot
be converted into an object equality without an explicit supporting statement.

## Processing stages

### 1. Build source context

Reuse the captured parsed document. Group paragraphs and numbered statements with
their continuations; attach headings, captions, native tables and explicitly
referenced assumptions/definitions. Resolve references by exact identifiers.
Ambiguous or missing references are reported instead of guessed.

Track context separately from the request window. A conclusion near a page or
window boundary must not lose hypotheses merely because their blocks were in a
previous window. Preserve existing script normalization and OCR warnings.

### 2. Interpret native tables deterministically

Use `TableArtifact` cells, not a model transcription of the table text. Classify
supported layouts by explicit headers: numeric result matrices and parameter/value
tables. Derive row, column, headers, captions, cell evidence and applicable scope.

Produce one measurement per numeric result cell and one setting per parameter
value. Preserve source lexical values and compute normalized numbers with Decimal
where applicable. Default and configured values are different roles. Do not infer
counts or denominators from decimal percentages.

If merged cells, headers, units or scope cannot be resolved, record an unresolved
table fact and the reason. Do not drop the table or silently invent its meaning.
Every data cell in an admitted supported table is accounted for as accepted or
unresolved, so selecting only easy rows cannot make coverage look complete.

### 3. Generate atomic prose candidates

Use bounded schema-constrained generation with a controlled predicate vocabulary.
Separate entity evidence from relation evidence; predicates are not required to
be literal source words, but their interpretation must be supported.

Return field evidence IDs and typed context rather than forcing the model to copy
every qualifier verbatim into one span. The SDK grounds source-derived fields
individually. Preserve original surface text alongside any deterministic numeric
normalization; never turn a paraphrase into a fake quotation.

Entity identity includes local semantic scope. Symbols such as `S`, `C` and `Q`
in different examples must not merge on label alone. Named entities can be reused
only with compatible kinds and evidenced identity. Coordinated people remain a
group or separate people, not one person. Applied functor objects are not blindly
typed as functors.

### 4. Validate and repair

Run deterministic checks before semantic assessment: endpoint existence and roles,
literal/quantity fidelity, context requirements, polarity consistency, evidence
ranges, entity scope and source-reference integrity.

Then assess small batches against the relevant source context. Use an explicit
typed outcome (`supported`, `repair_required`, `insufficient`, `source_conflict`),
not an overloaded retain/exclude decision. Assess the exact tuple and each essential
field. A repair response supplies a complete structured replacement with field
evidence; it cannot merely explain why the original looked wrong.

Allow at most two repair rounds per candidate within the shared call/time/request
budgets. Revalidate repaired output and reassess changed semantics. Replacement
endpoints must be rechecked, and repaired claims receive their own content IDs and
lineage back to their candidates. A model explanation is diagnostic evidence,
not a validated fact or a numeric calculation.

Candidates that cannot be supported become `needs_review` or are rejected with a
specific reason. A provider failure, incomplete response or exhausted operation
budget fails the operation; it cannot be mislabeled a semantic abstention.

### 5. Recover missing structured facts

Inspect represented sections/pages for absent important definitions, methods,
measurements, theorem conditions and limitations. Generate missing atomic
candidates through the same grounding, validation and repair stages. Do not add
paragraph quotes to satisfy this coverage pass.

Separate processing coverage, table-cell accounting, represented source topics,
accepted structured facts and unresolved facts. None is a substitute for the others.

## Source conflicts and OCR

Retain the existing exact numeric observations. When the source supports competing
values for the same scoped parameter, preserve both as structured unresolved
claims linked to the observations. Do not choose a winner. Differences between
systems, datasets or defaults versus overrides are not automatically conflicts.

OCR-derived symbol/code fields and diagram-only interpretations cannot obtain
automatic support from matching OCR text alone. They remain unresolved unless
corroborated by native text or exact structured source data. Record the limitation
at the affected field/claim, not just as a document-wide warning. Natural-language
OCR passages may contribute context with their warning preserved; critical symbols
or code punctuation are not silently corrected by guesswork.

## Product export and failure behavior

The structured strategy's `ExtractionResult` preserves all assembled candidates,
their dispositions, field evidence and semantic validation report. The product's
default effective view contains supported structured claims, with the necessary
grounded entities. The bundle separately includes unresolved and rejected
candidates, reasons, repair history and source-conflict links. Nothing is silently
lost, and unresolved candidates are not presented as supported facts.

`load_product_extractions` continues loading the manifest's effective view. Add an
explicit view selector for structured candidates/unresolved output, while keeping
the existing default and historical bundle behavior compatible.

Export all current sources, parsed blocks, chunks, vectors, projections,
evaluations, lineage and audit records. Add versioned semantic validation and
candidate artifacts and include their checksums in the manifest. Recompute the
supported extraction/projection IDs; never edit immutable raw processing receipts.

Mechanical export success and semantic status are separate fields. A completed
product may declare `passed_with_source_conflicts` when known source contradictions
are fully represented as unresolved and excluded from the supported view. It may
not declare semantic success if required validation/coverage gates fail. Provider
or evaluation failures produce no success manifest and no source acknowledgement.
Publication approval remains unassessed.

An unresolved important fact that is not an explicitly expected source conflict
does **not** qualify for `passed_with_source_conflicts`. It blocks semantic success.
The SDK may retain diagnostic artifacts (`semantic-validation.json` and a run
report) with `semantic_status="needs_review"`, but the requested verified-live
deliverable is not complete at that point. In the recommended product profile,
these semantic gates are required evaluations: a failed gate prevents both the
final success manifest and source acknowledgement. A permitted source-conflict
receipt records successful processing with explicit unresolved source statements;
it conveys no expert or publication approval.

## Verification that measures structured accuracy

### Before implementation

Write a small independently specified regression set, using synthetic source
snippets and reviewed PDF examples. Pin expected types, endpoints, atomic values,
context, conditions and evidence. Run it against the current strategy to observe
the failure before changing production code. A test that merely finds words in a
paragraph or searches the full embedded source is not a structured-accuracy test.

### Required regression families

- Table values and headers, including the same model across baseline/augmented
  systems, thresholds and repeated values in different rows.
- Reported learning-rate disagreement; equivalent scientific notation must not
  produce a false difference. Defaults and overrides remain distinguishable.
- Theorem hypotheses, fault-domain scope, assumptions outside the current window,
  and field-only bounds that must not become unconditional integer bounds.
- Wrong relation direction/type, automaton-versus-map errors, diagram-as-equality
  errors and double negation.
- People/groups, incomplete tokens, applied functors, repeated symbols in distinct
  examples and unsupported entity merges.
- Missing fact recovery that produces atomic facts, not source-report wrappers.
- Repair that changes endpoints or invents a field; it must be revalidated or fail.
- OCR symbol uncertainty, unknown predicates, incomplete provider output, missing
  consent, provider/budget failures and existing nonempty output destinations.
- Historical bundle identity/serialization, GraphRAG round trips, persistence,
  evaluation qualification and evidence/lineage tampering.

### Live audit and acceptance

Rerun the whole source-capture → parse → chunk → embed → structured extraction →
semantic evaluation → export journey on both original test PDFs using `.env`.
Use a fresh destination and preserve every earlier product.

Check all native table data cells independently against the PDFs. Check a bounded
reference set of important structured facts for theorems, assumptions, examples,
methods, datasets, parameters, results and limitations. Report exact supported,
incorrect, missing and unresolved counts, including per-field/context failures.
Measure recall only within the explicitly annotated reference scope.

Freeze the reference set before changing extraction behavior. Each reference case
specifies its expected disposition: `supported` with the full expected tuple and
context, or `needs_review` with the competing source-supported alternatives and
reason. Every mandatory `supported` reference must appear with matching essential
fields in the supported view: **100% recall within this critical reference set**.
Every expected conflict must preserve its alternatives and remain excluded from
that supported view. Turning an expected supported fact into an unresolved result
does not satisfy the gate. The reference set must cover every regression family
above, all supported native table layouts/cells, and both PDFs' main contributions
and limitations. Its exact cases and expected fields are pinned in the subsequent
implementation plan and fixtures, not embedded as corpus patches in SDK code.

Also assess a fixed, deterministically sampled set of supported claims that was
not used as repair feedback. Compare complete tuples with original PDF pages.
Use up to 50 claims per PDF, selecting all when fewer than 50 are supported;
sample by a recorded stable hash rule so selection is reproducible. A zero-claim
sample cannot pass the gate. If an audit discovery is used for repair, treat it as
a regression case and report the subsequent check as a rerun, not as an untouched
held-out accuracy measurement.
Record assessed counts and failures; do not imply a global quality guarantee or
expert-adjudicated gold reference. If the same configured model assists extraction
and evaluation, label that shared-model limitation. Do not silently configure a
different judge model.

Acceptance requires every critical regression to pass, complete exact accounting
of supported native tables, no known material error left in audited supported
claims, explicit unresolved source conflicts, and zero `reports-*` wrappers in the
structured effective view. Unsupported or missing important facts must be counted
and investigated, rather than hidden by accepting fewer claims.
Any missing mandatory reference, incorrect essential field or unexpected unresolved
mandatory fact fails the semantic gate; it is not waived by high structural scores.

Run the complete package suite and configured PostgreSQL checks, lint/format,
type checking, all seven builds, clean wheel installation, and relocated bundle
verification/replay with network blocked. Replay must reconstruct recorded
structured decisions, repairs, numeric facts and validation; it must not manufacture
missing model responses or make hidden provider calls.

## Builder decisions and approval

The builder may choose private file layout, batching, deterministic stable ordering
and narrow internal helpers. Public contract names and the exact versioned schema
will be pinned in the implementation plan after this design is approved.

Decisions proposed for approval: the structured strategy and typed context; native
table materialization; bounded automatic repair; explicit unresolved claims;
supported claims as the effective product view; and semantic verification that
checks tuples and scoped recall rather than paragraph presence.

Implementation and live verification follow the approved design in the companion plan.
