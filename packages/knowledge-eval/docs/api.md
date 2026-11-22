# API and operations reference

This reference complements the [guide](guide.md). Public root imports are the
contracts, evaluator, suite/metric abstractions, context/provenance, report,
comparison and export functions. Built-ins live in `knowledge_eval.builtin`;
judge types live in `knowledge_eval.judges`. Models support Pydantic
`model_validate`, `model_dump(mode="json")`, `model_dump_json` and
`model_validate_json`. Versioned schemas describe serialized structure; they do
not execute an evaluation or establish factual quality.

## Input contracts and source identity

`KnowledgeSnapshot(id, revision, ...)` groups `SourceBlock`, `Entity`, `Claim`
and `EvidenceSpan` records. IDs must be unique across all four collections and
upstream producer records, even across different item types. `Claim` requires
exactly one `object_id` or `literal`; optional datatype, language and JSON
qualifiers preserve its meaning. A predicate is an explicit string. No implicit
vocabulary, entity resolution or text normalization runs on ingestion.

A source requires `id` and `version`; provide inline `text`, a declared SHA-256,
and/or a protected `artifact_ref`. `source_resolver(source)` may return text or
an awaitable text value. It is invoked only for sources without inline text,
with explicit `resolve_evaluation_source` authority. The returned text is checked
against `content_sha256` when declared. Missing content stays unresolved; a
reference does not prove content is available or persisted.

Spans index the exact source using half-open Python Unicode codepoint offsets:
`text[start:end]`. UTF-8 byte offsets and JavaScript UTF-16 offsets differ for
some characters. No normalization, quote search or offset repair occurs. The
input deliberately permits dangling references and malformed ranges so integrity
metrics can report their defects; duplicate IDs and ambiguous claim object forms
are construction errors. Supply `quote` for source-span fidelity. A correct
quotation can still cite text that does not entail the proposed claim.

`ProcessingCoverage(expected, accepted, failed=0, pending=0)` requires the counts
to sum exactly to expected units. `OntologyConstraints(id, revision, ...)` accepts
explicit types, predicates, domains and ranges. These are neutral constraints;
there is no RDF loader or general OWL inference inside this SDK.

`EvaluationCase(id, snapshot, dataset_id="inline", dataset_revision="1",
reference=None, slices=())` binds predictions, reviewed labels and optional slices.
Evaluation requires a nonempty collection of cases with unique case IDs. It
materializes that collection before scoring; there is no streaming report API or
async-input iterator. Use bounded host batches for a very large dataset and
retain sufficient counts if combining results independently.

## Reviewed references

`ReferenceKnowledge` requires an ID and revision. Its `entities` and `claims`
represent reviewed targets; `entity_alignment` maps predicted entity IDs to
reference IDs, with `alignment_revision="1"` by default. Matching compares exact
predicate, aligned endpoints, literal, datatype, language and qualifiers. Entity
matching uses aligned identity and types, rather than approximate label similarity.

Set `exhaustive=True` only for a completely reviewed scope. Precision and F1
otherwise return `nonexhaustive_labels`; recall can measure known positive labels.
`scope_entity_ids` and `scope_claim_ids` select predicted IDs: `None` means all,
`()` means none. The supplied reference collections must describe the same
reviewed scope. An adjudicated reference requires `review_refs`; the default
review status is `reviewable`, with annotation schema
`knowledge-eval:references:1.0`. A label revision is a host assertion, not an
SDK review decision.

For example, extend the README's `snapshot` with a reviewed exact target:

```python
from knowledge_eval import EvaluationCase, EvaluationSuite, KnowledgeEvaluator, ReferenceKnowledge
from knowledge_eval.builtin import label_score

reference = ReferenceKnowledge(
    id="reviewed-payment",
    revision="2",
    exhaustive=True,
    entities=snapshot.entities,
    claims=snapshot.claims,
    entity_alignment={"zoe": "zoe"},
)
report = KnowledgeEvaluator(
    EvaluationSuite(
        metrics=(label_score(kind="claim", score="f1"),),
    )
).evaluate([EvaluationCase(id="payment-case", snapshot=snapshot, reference=reference)])
assert report.aggregates[0].value == 1
```

## Metric extension contract

`FunctionMetric(definition, scorer, reducer=None)` wraps a trusted callback.
`MetricDefinition` requires `id`, `revision` and human-readable `meaning`.
Defaults are unit `ratio`, direction `higher`, aggregation `mean`, item scope
`case`, empty requirements/config, and normalization policy `none`. Record
`implementation`, `package_version`, `code_revision` and `matching_policy` when
known. IDs must be unique within a suite. Configuration records describe supplied
code; deserializing configuration never imports arbitrary extensions.

Return one `MetricObservation`, a compatible mapping, or a list/tuple of either.
The default observation is `assessed`, denominator 1. Set a finite numeric value
or sufficient counts appropriate to the reducer. Missing required labels,
sources, coverage or ontology prevent invocation and yield `unassessed`.
Other domain preconditions belong in the scorer. Empty findings produce
`no_eligible_items`. An unassessed/failed finding cannot carry a numeric value.
Zero denominators and missing necessary scores become unassessed.

`mean` averages assessed observation values equally; `ratio` weights by
observation denominators, using `numerator` where supplied. `sum` sums values.
Precision, recall and F1 sum `tp`, `fp`, `fn` across observations before deriving
the score. They do not average per-case F1. A `custom` aggregation requires a
`reducer_revision` and callable reducer. It receives only assessed observations
and may return a value, `None`, or an awaitable of either.

```python
from knowledge_eval import FunctionMetric, MetricDefinition, MetricObservation


async def source_count(case, context):
    return MetricObservation(value=len(case.snapshot.sources), denominator=1)


async def total(observations):
    return sum(item.value for item in observations if item.value is not None)


metric = FunctionMetric(
    MetricDefinition(
        id="domain:source-count",
        revision="1",
        meaning="Sources per case",
        unit="count",
        direction="neutral",
        aggregation="custom",
        reducer_revision="sum-v1",
    ),
    source_count,
    reducer=total,
)
```

`MetricContext.source(id)` is async and records consumption. `checkpoint(finding)`
retains completed findings if subsequent work fails. On success return each
finding once, including checkpointed findings; the saved list is used on failure. `artifact(kind, content)` records protected in-memory
content and a content fingerprint, without claiming external persistence.
Extensions run in process with host privileges. An async timeout cannot preempt
blocking synchronous Python; use cooperative async I/O for work that needs bounds.

## Execution, failures and thresholds

`KnowledgeEvaluator(suite, authorize=None, source_resolver=None, monitor=None,
audit=None, code_revision=None)` supports `evaluate(cases, context=...)` and
`await aevaluate(...)`. The sync entry point raises inside an active event loop.
Execution is sequential in case and suite order. Every run gets independent
execution identity even when its input digest matches a prior run.

`EvaluationSuite` defaults are `metric_timeout_seconds=60`,
`judge_timeout_seconds=30`, `max_judge_calls=100`, `judge_retries=0`, and no
thresholds. Timeouts must be finite and positive; judge budgets nonnegative.
Metric and reducer failures produce failed observations/issues and a partial
report while retaining completed findings. Denial and cancellation stop work and
raise `EvaluationDenied` or `EvaluationCancelled`; their `.report` contains the
captured report. Scope errors detected before execution can raise ordinary
`PermissionError`. Do not catch cancellation as successful completion.

Aggregates exist for the whole dataset and each declared slice. They expose
`value`, `denominator`, sufficient `counts`, assessed/unassessed/failed totals,
contributing references and reducer identity. Inspect these alongside
`report.status`; a high value can have incomplete coverage.

`Threshold(metric_id, slice=None, minimum=None, maximum=None,
maximum_regression=None)` requires at least one explicit bound. Required missing,
failed or unassessed findings cannot pass. Regression requires `compare` with a
baseline; neutral direction cannot define regression. `report.passed` and
`comparison.passed` are false without explicit threshold results. Passing a host's
chosen thresholds does not grant graph approval or publish anything.

## Permission and persistence boundaries

`EvaluationContext` records run/operation/attempt, parent/rerun, actor, policy and
scope identities. Snapshot tenant/workspace/corpus values must match the current
context wherever declared. Host authorization uses `authorize(action, target)`
and must return exactly `True`. Evaluation checks `evaluate` on each case;
remote judges additionally require `judge_remote` and `accept_judge_response`.
Source resolution and export have their own checks. Local deterministic evaluation
can omit an authorizer. A remote judge requires one plus `JudgePolicy.allow_remote`.

The report includes protected source text, original producer artifacts and judge
artifacts. Monitoring/audit emit content-free operational facts through supplied
sinks. Report provenance defaults to `returned_only`; completeness, execution
status and durability are independent. `export_report` requires an explicit
existing parent directory and preserves an existing file unless `overwrite=True`.
It writes JSON or two-envelope JSONL atomically locally, returns a receipt hashing
the bytes, and does not mutate the original report's durability. `load_report`
validates either format. There is no built-in database or report-retention service.

## Troubleshooting

| Observation | What to inspect |
| --- | --- |
| `unresolved_source` | Inline text, authorized resolver, source ID and content hash. |
| `quote_mismatch` / `invalid_span` | Original Unicode text and codepoint ranges; avoid normalization. |
| `missing_labels` / `nonexhaustive_labels` | Reference presence, reviewed scope and exhaustiveness. |
| `metric_failed` / `metric_timeout` | Callback contracts, checkpointed observations and async cooperation; errors are summarized. |
| `context_budget_exceeded` | Judge citations plus surrounding context; excess is not silently truncated. |
| Incomparable baseline | Case/dataset/source/label versions, slices, ontology and scoring/judge identities. |
| Unknown usage or model revision | Preserve unknown state; absent telemetry is not zero cost or a reproducibility guarantee. |

Run representative reviewed datasets separately from fixture checks. An exact
reference check, ontology membership check, judge verdict and production approval
each answer a different question; none subsumes all the others.
