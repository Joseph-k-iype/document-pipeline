# Structured extraction

Select this strategy through the existing client. It creates atomic relationships
and values, with source-grounded entities and qualified assertions. It does not
replace facts with paragraph reports.

```python
from entity_extract import ExtractionClient

# provider implements complete_json and declares provider/model/remote capabilities.
client = ExtractionClient(
    {"strategy": "structured", "max_repairs": 2, "max_calls": 512},
    provider=provider,
    policy=policy,
)
result = client.extract(document, context=context)
for assertion in result.assertions:
    print(assertion.predicate_uri, assertion.qualifiers.semantic_status)
```

Use the same explicit remote-processing policy, model identities and monitoring
configuration as the other strategies. All generation, assessment, repair and
coverage calls use the existing execution budget, permissions and captured provider
protocol. A provider failure, incomplete response, missing assessment, or exhausted
budget fails the operation. At most two semantic repair rounds run, even if a
larger legacy `max_repairs` setting is supplied.

## What a claim preserves

The existing subject, predicate and object-or-literal contract remains authoritative.
`AssertionQualifiers` adds four optional fields. They are omitted entirely for
historical results that did not supply them, preserving old serialized identities.

| Field | Meaning |
| --- | --- |
| `context` | Typed `ClaimContext` entries: system, model, dataset, metric, threshold, parameter, value_role, unit, example, theorem, assumption and other explicit scope. Optional entity references must match the grounded value. |
| `conditions` | Existing individually grounded hypothesis clauses; conditional conclusions retain their assumptions here. |
| `field_support` | `FieldSupport` maps each subject, predicate, object/value, polarity, modality, condition and context field to indices in this claim's evidence spans. |
| `scope_id` | Original source block/table scope; repeated symbols in distinct scopes have separate identities. |
| `semantic_status` | `supported`, `needs_review`, or `rejected`; automatic support confers no human approval. |

The controlled vocabulary is versioned in `structured/vocabulary.py`. Authorship,
affiliation, parameter values and numbered conclusions have deterministic role
checks. A measurement requires explicit metric context. Unsupported predicates or
invented fields cannot enter the supported view. Contextual assertions cannot be
flattened into unconditional positive graph shortcuts.

## Pipeline and evidence

The SDK assembles supported native table layouts directly from cells: numeric
model/task result matrices and parameter/value tables. Each value retains its row,
column, header, source lexical value and available explicit caption/owner context.
Default and configured settings remain distinct. Unsupported/ambiguous cells are
accounted for with reasons. An unknown subject header remains unresolved rather than
being assigned a model kind. The subject column may occur anywhere; a numeric
column before it is still accounted for. All numeric value columns participate in
source-conflict checks, including single-word parameter names. Values from different systems or thresholds are not
merged. Decimal equality is used when comparing independently specified references.

For prose, bounded source catalogs include primary window text, complete numbered
statements and explicitly referenced assumptions. Models select catalog evidence
IDs. The SDK computes exact offsets; model-supplied offsets are never trusted.
Copied field values must occur in their own evidence. For mathematical conclusions
or hypotheses, a null wire value selects an atomic original fragment, avoiding
model retranscription of symbols.

Explicit numbered statements with source-selected hypotheses and a `Then` conclusion are also seeded as candidates, so an omitted generation response cannot erase them. Any model proposal with the same uniquely resolved numbered subject is normalized to that complete native conclusion, local premises and statement type before assessment. This prevents alternate predicates from bypassing theorem conditions. These candidates receive the same assessment and bounded repair as other prose. Ambiguous selections are recorded as skipped, rather than invented.

Generation is followed by deterministic validation, explicit per-candidate field
assessment and, where needed, complete replacement plus reassessment in batches of at most four. Assessment and repair wire schemas use objects keyed by every required candidate identity, preventing duplicate list IDs from replacing omitted records. Exact completeness is required. A separate
coverage pass can recover missing atomic facts through the same pipeline. It sees the final supported candidates; rejected originals do not count as represented facts. Explicit source numeric qualifiers such as `approximately`, `at least` and `at most` are retained in typed context before the exact candidate is assessed. OCR-only
fields lack automatic native corroboration and remain unresolved. Unmapped control/private-use/replacement glyphs also prevent automatic support. Conflicting
source parameter values remain unresolved rather than choosing a winner.

The default admission policy is conservative for formal content. Symbolic maps,
functor/category relations, equivalences, extensions and model-interpreted formal
definitions remain `needs_review`; matching source text plus model agreement does
not establish their mathematical meaning. They retain their source evidence and
candidate history without spending repair calls on an interpretation that requires
a domain reviewer. Exact complete native conditional theorem conclusions, clear
computational growth bounds and atomic numeric measurements remain eligible.
A complete quotation of a theorem establishes what the paper states, not proof
correctness. This policy trades automatic recall for fewer false structured facts;
inspect the unresolved view when completeness matters.

Identity and relation checks reject full source sentences as entity names, including
self-relations whose endpoints were given different kinds. A containing system is
not `part-of` its component list. Constituent workflow steps belong in composition
relations, and repeated captions or selection rationale are not definitions. A
limitation must describe the affected resource; a remedy cannot inherit the
limitations it addresses. Independent properties of multiple systems cannot be
bundled into one limitation. Parameter choices use values and configuration context.

Measurements retain known native system/dataset/experiment roles. A prose value
referencing a table must carry its dataset and experiment scope or stay unresolved;
the model name and numeric value alone do not identify the experiment. Explicit
source table locators are retained before assessment. No missing dataset is invented.

Source qualifiers are part of meaning. Section assumptions retain their complete
containing sentences; fixed-parameter clauses use citation-aware boundaries.
Future modality applies to the relevant action clause. Potential limitations
retain `possible` modality, passive processing uses input/instrument roles, and
past comparative results cannot become task names or general capabilities.

`ExtractionResult.semantic_report` records canonical claim dispositions, native
cell accounting, source issues, rejected candidates and processing coverage.
Both supported/unresolved decisions and rejected candidates retain structured candidate histories with content IDs, predecessor links and complete fields. Normalized request/response captures retain the actual provider repair sequence. Rejected wire candidates retain their original fields and reason. A source uncertainty is not a
provider failure.

## Independent source admission

Model agreement alone cannot promote a relation. Supported processing, growth,
bound and limitation claims must match a source-selected atomic owner/value clause,
including its modality and explicit hypotheses. Coordinated passive clauses keep
separate input owners; scheduled or ambiguous processing remains reviewable.
Capabilities require the source to assign the action to that agent. A definition
must bind its exact subject, and a parameter value requires a source assignment or
matching native row/column roles. Native measurements must preserve their metric,
dataset, system and threshold roles. Ordinary descriptions belong in scope context,
not hypothesis fields. These deliberately narrow English rules reduce automatic
recall; unmatched valid interpretations remain available for review.

Source-selected candidates recover clear bounds, named processing instruments,
named task/model usage and atomic limitations when generation omits them. They use
the ordinary assessment and bounded repair pipeline; they are never automatically
supported merely because a pattern matched. Numbered-statement coverage counts
numbered statements separately from other candidate seeds.

The durable boundary validates candidate-history content IDs, predecessor chains,
repair rounds and terminal fields against the canonical claim. Native table
claims require matching cell accounting. Report status is derived from claims,
rejections, cells and completed windows; empty or incomplete processing cannot be
relabeled successful. Structured provider incompleteness fails even when a legacy
`allow_partial` setting is enabled.

## Views and evaluation

```python
from entity_extract.structured.views import select_view, validate_report
from entity_extract.structured.evaluation import evaluate_reference_cases

validate_report(result)
supported = select_view(result, "supported")
unresolved = select_view(result, "needs_review")
checks = evaluate_reference_cases(
    result,
    [
        {
            "id": "employment",
            "predicates": ["works-at"],
            "subject": ["Alice"],
            "object": ["Acme"],
            "expected": "supported",
        }
    ],
)
```

Views retain original claim identities and derive child provenance. GraphRAG
sidecars preserve qualifiers and field evidence. Persistence validates these fields
again. The optional `knowledge-eval` adapter carries the semantic report and source
pages into a neutral snapshot. `structured_reference_metric` evaluates explicit
reference cases against the actual tuple fields and qualifiers, never arbitrary
words in the embedded source. Polarity is checked explicitly; callers can require exact modality. Explicit inverse predicates can represent equivalent
relationship direction. Subject/object matching defaults to exact normalized identity.
Set `subject_match="contains"` or `object_match="contains"` only when an annotation
intentionally specifies a word-level criterion; this is a weaker identity check.
Reference scope, reviewed source identity and expected
source conflicts must be specified by the caller.

Structural fidelity, automatic model assessment, bounded reference recall and
human adjudication are different results. Same-model assessment has correlated
failure risk. Neither a perfect reference score nor a copied quote proves global
semantic completeness or mathematical correctness.

## Knowledge-product integration

`KnowledgeProductConfig.from_env` selects this strategy, layout parsing and local
OCR. Supply `semantic_reference={"sources": {source_sha256: {"cases": [...]}}}`
to require all annotated facts before export. Missing mandatory support or conflict
alternatives prevents source acknowledgement and the success manifest. References
are exported with their recomputed evaluation. Without references, semantic status
is explicitly `model_assessed` for remote providers. The deterministic local example records `fixture_structured_checks`; fixture results demonstrate mechanics and do not establish semantic quality.

The product retains `extraction.json` as the raw processing receipt and exports
`validated-extraction.json`, `unresolved-extraction.json`, `semantic-validation.json`,
`validated-graphrag.json` and evaluations. Load them through
`load_product_extractions(path, view="effective" | "candidates" | "needs_review")`.
`verify_product` reconstructs supported/unresolved views and replays captured
structured calls with network access unnecessary. It cannot recreate absent model
responses. Legacy `apply_product_review` amendments cannot be mixed with a structured bundle policy; structured corrections belong to extraction and recorded repair. Existing strategies and historical source-report bundles keep their
original protocol; they are not upgraded by relabeling old output.

The recommended parser profile opts into `recover_native_glyphs`. It resolves only recognized punctuation from explicit Type1 font `Encoding/Differences` records, joins touching inline fragments geometrically, and preserves raw text, font xrefs and fragment evidence. It adds no guessed symbols or OCR-based proof. The option is omitted from historical configuration serialization when disabled.

## Source quantities and reference resolution

The strategy also seeds explicit prose counts, chunk lengths, top-k retrieval counts,
and prose values for parameters named in native tables. These are candidates, not
an admission shortcut: every one goes through field assessment and repair. Units
and the source clause remain in context. Explicit approximation/bound qualifiers
are retained. Unsupported grouped numerals are skipped rather than converting a
trailing group such as `000` into a new count.

References use a typed `(kind, identifier)` identity. `Definition 1` cannot resolve
to `Theorem 1`; integer, decimal and appendix-letter identifiers remain distinct.
Only explicit heading matches supply definitions. Missing or ambiguous local
references appear in coverage diagnostics, and essential unresolved references
prevent automatic support. References explicitly attributed to external citations
are recorded as external instead of guessed from a local statement with the same
number.

## Relation roles and assessment

A copied surface is necessary evidence, but does not establish a correct relation.
The SDK rejects unresolved pronoun endpoints, task-as-instrument roles, caption-only
property claims, and parameter assignment lists used as a single value. Long
non-JSON parameter descriptions are conservatively rejected as non-atomic; this
length guard is a heuristic, not a definition detector. Parameter definitions use
`defined-as`; conditional assignments require one `has-value` claim per value with
its own conditions. JSON collection settings remain legitimate single values.

The model supplies a source relationship explanation before its verdict. It checks
subject identity/kind, predicate direction, the object **or literal** (`value_correct`),
modality, scope, conditions and polarity separately. Any false check prevents
support and its name reaches the repair request even if the accompanying prose
sounds positive. `might`/`may` limitations retain possible modality. The SDK owns
generation identities; assessment and replacement maps must cover every supplied
identity exactly. Corrected candidates are reassessed, and exhausted candidates
remain in rejection history or the unresolved view.

These checks are intentionally conservative. Same-model generation and assessment
can share semantic mistakes. Validate a new domain against independently annotated
references and inspect complete tuples, entity kinds, all qualifiers and the
original pages. Checking only that a literal occurs in a quote misses role reversal,
missing conditions and wrong entity identity.

Native table identifier recovery uses in-cell native span order for displaced underscore glyphs. It requires an identical character multiset and one identifier token, preserves original detector text and cell geometry in `native_table_identifier_recoveries`, and introduces no character substitutions. Parameter and string-setting identifiers keep their original underscores.

Explicit `For/If/When condition: name = number` clauses seed separate conditional parameter-value candidates with original condition and assignment spans. They are still assessed and repaired normally. The declared-table parameter seeder skips the same numeric positions so it cannot introduce a second unconditional version.

## Entity identity and relation direction

Bare citation markers and table/figure locators are evidence context rather than
scientific entities. First-person source sentences cannot be entity names.
Coordinated model lists are split; an explicitly source-defined singular name may
retain its conjunction. Evidence catalogs keep `et al. [year]` with its antecedent.

`uses` expresses usage, including explicit dataset conventions. `processed-with`
expresses a passive input-to-processor relation; a chunk embedded using a model
is not the agent using that model. The deterministic role guard requires an
explicit passive construction rather than banning dataset subjects universally.
`has-capability` requires a grounded task/method resource object and forbids a
self-capability. Source-report paragraphs are not capability values.

Parallel explicit counts retain their respective source clause in scope, so two
50-question cohorts about different tasks do not collapse into one undivided
count context. These typed safeguards supplement assessment and do not establish
semantic truth for arbitrary domains.

## Scientific conditions and focused coverage

Explicit section-wide declarations are carried into numbered theorem conditions,
with their original evidence. Both “throughout this section” and “for the rest of
the section” declarations are recognized; numbered section boundaries prevent
assumptions leaking into a later setting. Declarations split across nearby source
blocks retain their complete native text. Applicable declarations are reapplied
before each assessment/replacement, and persistence rejects supported conclusions
that omit them. Evidence ordering follows document order for reproducible replay.
A proof heading or a visibly truncated enumeration cannot serve as a conclusion.

The existing coverage pass prioritizes original source passages about explicit
complexity, bounds and limitations. It does not add an untracked provider stage.
Bounds and limitations keep explanatory original scope; automatic `For …` and
fixed-parameter conditions come only from the candidate's evidenced clause, never
an unrelated sentence in the same paragraph. Scientific result signals such as
quadratic growth use `has-complexity`; numeric cardinalities use `has-size`.
Bibliographic titles are excluded from primary scientific-fact generation, while
subsequent appendix material remains eligible. Generation may abstain; required
reference gates still fail if a necessary fact is missing.

The vocabulary excludes the generic `has-property` relation. Capability claims
require an actual capable agent and a task/method object. Source-supported
precision/configuration facts can use the parameter contract instead of a prose
property wrapper. The assessment request has its own skeptical instructions,
separate from generation. Explicit aims/plans/future capabilities retain planned
modality; these safeguards still need independent source review for a new domain.

Source-selected prose conclusions remain distinct from mathematical diagrams. A
conditional conclusion involving a composite, tensor/map arrows or a diagram is
retained for domain review even when its copied native text is exact: PDF text
ordering can omit or reorder endpoints. Explicit test-suite/W-suite noun surfaces
are normalized to `test-suite` before assessment; that transformation is captured
in candidate history. A later sentence's fixed-parameter qualifier is not attached
to an earlier bound. Deictic example counts such as “again” require review of their
antecedent and fixed parameters rather than a guessed scope.

Clear passive embedding/storage operations can be source-selected when generation
omits them. They still undergo the same model field assessment, deterministic
validation and bounded repair. The selector admits a sentence-initial input and
an unambiguous bounded instrument name; it abstains on negation, planned processing,
ambiguous multiword names and clipped name boundaries. A matching supported
processing relation is not duplicated by this selector.

Prose recovery also selects explicit nominal tasks that use a source-named model
and single-sentence negative properties of named algorithms/tools. Each retains
its own owner and modality. Positive, negated or merely planned model usage is
not invented. A source-owned alias such as “our system” is bound only when the
document contains exactly one explicit first-person named declaration of that
resource kind; duplicate names or competing declarations remain unresolved.
The declaration enters the bounded native context and field evidence, and the
normalization is recorded before assessment.

`defined-as` requires explicit defining language; a copula, a contribution report
or a selection rationale is insufficient. A model's output/application expression
is not its model identity. Test-suite typing follows the noun phrase head, so
“constructing test suites” remains a task. Growth assigned to a later result cannot
be attached to its earlier components. Source-explicit plural library/model lists
require individual identities rather than certification as one named resource.
Comparative capability claims require the experiment and comparator scope.
