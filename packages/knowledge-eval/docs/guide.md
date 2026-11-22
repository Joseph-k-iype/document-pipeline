# Evaluation guide

An independently installable, offline-first Python SDK for evaluating saved
entities, relationships, source claims and their cited evidence. Custom metrics,
optional semantic judges and built-ins share versioned reports and detailed
provenance. Python 3.11+; the core needs only Pydantic and monitoring-audit.

```sh
uv pip install knowledge-eval
# Optional explicit HTTP completion provider:
uv pip install 'knowledge-eval[http]'
```

In this checkout install local dependencies instead:

```sh
uv pip install -e packages/monitoring-audit -e 'packages/knowledge-eval[http]'
```

## External knowledge and custom metrics

```python
from knowledge_eval import (
    EvaluationCase,
    EvaluationSuite,
    FunctionMetric,
    KnowledgeEvaluator,
    KnowledgeSnapshot,
    MetricDefinition,
)
from knowledge_eval.builtin import reference_integrity, source_span_fidelity

snapshot = KnowledgeSnapshot(
    id="invoice-knowledge",
    revision="1",
    producer={"name": "my-extractor", "revision": "2026-11"},
    sources=({"id": "block-1", "version": "1", "text": "Zoë paid €5."},),
    entities=({"id": "zoe", "label": "Zoë"},),
    claims=(
        {
            "id": "payment",
            "subject_id": "zoe",
            "predicate": "paid",
            "literal": "€5",
            "evidence_ids": ("span-1",),
        },
    ),
    evidence=(
        {"id": "span-1", "source_id": "block-1", "start": 0, "end": 12, "quote": "Zoë paid €5."},
    ),
)


def currency_retained(case, context):
    return [
        {
            "value": float("€" in (claim.literal or "")),
            "denominator": 1,
            "subject_refs": (claim.id,),
        }
        for claim in case.snapshot.claims
    ]


currency = FunctionMetric(
    MetricDefinition(
        id="finance:currency-retained",
        revision="1",
        meaning="Payment amounts retain their euro currency",
    ),
    currency_retained,
)
evaluator = KnowledgeEvaluator(
    EvaluationSuite(
        metrics=(reference_integrity(), source_span_fidelity(), currency),
    )
)
report = evaluator.evaluate([EvaluationCase(id="invoice", snapshot=snapshot)])
assert all(score.value == 1 for score in report.aggregates)
```

Run the complete [external/custom/baseline example](../examples/external.py):

```sh
python packages/knowledge-eval/examples/external.py
python packages/knowledge-eval/examples/external.py --output /authorized/path/report.json
```

Functions receive `(EvaluationCase, MetricContext)` and may be sync or async.
They return a `MetricObservation`, a matching mapping, or a sequence of either.
Objects implementing `Metric.definition` and `Metric.evaluate(case, context)`
work too. `await evaluator.aevaluate(...)` is required inside an event loop.

Define units, direction, config, requirements and reducer revision explicitly.
Requirements currently expose `labels`, `sources`, `coverage` and `ontology`.
Custom checks can return their own unmet-precondition observations. Choose
`aggregation="custom"` with a versioned `reducer_revision` and a `FunctionMetric`
reducer for domain aggregation. Built-in precision/recall/F1 use sufficient counts,
not averages of case F1. Reducers may be synchronous or awaitable and run under
the metric deadline. Each metric is invoked once per case, in suite order.
No plugin is imported or executed from a serialized report/configuration.

Extensions are trusted Python, not sandboxed. Async code must cooperate with
cancellation. Synchronous callbacks must return promptly: Python cannot preempt
arbitrary synchronous Python code. Use async metrics for bounded I/O. A metric can
call `context.checkpoint(observation)` to retain completed item findings if later
work fails. `context.source(id)` resolves inline or explicitly authorized host
sources and checks a declared content hash.

## Built-in measurements

- `reference_integrity()`: endpoint/evidence references and source-span bounds.
- `source_span_fidelity()`: exact Unicode character offsets and quoted source text.
- `duplicate_rate(kind="claim" | "entity")`: exact claim duplicates; entities
  require the same explicit `attributes.canonical_id` to count as duplicates
  across different IDs. Identical names alone do not establish identity.
- `processing_coverage()`: accepted units from an explicit coverage manifest.
- `label_score(kind="claim" | "entity", score="precision" | "recall" | "f1")`:
  exact aligned, qualifier-sensitive comparison with `ReferenceKnowledge`.
- `ontology_conformance()`: explicit type/predicate membership and domain/range
  constraints, not a general RDF reasoner.

Reference labels carry their revision, entity alignment, reviewed scope,
annotation schema, completeness and optional adjudication references. Predicted
IDs map to reference IDs through `entity_alignment`. `scope_entity_ids` and
`scope_claim_ids` restrict the **predicted** items being evaluated; `None` means
all items, while an empty tuple means none. The provided label collections must
describe that same reviewed scope. Precision/F1 require `exhaustive=True`.
Positive-only labels support recall over known reviewed items. Missing labels,
unknown source content and zero denominators stay unassessed. Processing coverage
does not establish semantic completeness or recall.

## Detailed provenance

Every report returns immutable `EvaluationProvenance` containing typed records:

| Record | Retained metadata |
| --- | --- |
| Evaluation execution | Run/operation/attempt/parent/rerun IDs, actor/policy/scope, UTC times, monotonic duration, status/stopping reason, suite and budget configuration, SDK/Python revisions. |
| Input manifest and items | Dataset/case/snapshot/source identities and revisions, hashes, producer configuration, coverage, ontology digest, upstream manifests, original item IDs and evidence offsets. |
| Label manifest and items | Label digest/revision, reviewed scope, exhaustiveness, entity alignment revision, schema, review status/references, individually navigable reference entities/claims. |
| Metric definition/execution | Versioned definition/configuration, meaning, implementation, units, direction, requirements, reducer, consumed inputs, item findings, timings, call references and issue reasons. |
| Judge call | Actual attempt and retry identities, configured/reported model revision status, request/context hashes, exact context selection, rubric/prompt/schema revisions, settings, request ID, response artifacts, timing/outcome and reported usage. |
| Observation and aggregate | Evaluated item/evidence/label references, verdict/score/reason, protected explanation, sufficient counts, contributing findings, slice and reducer. |
| Comparison | Baseline/candidate IDs, scoring fingerprint, incompatibility reasons, threshold digest and metric deltas. |
| Artifact | Content hash/size/schema, protected reference, observed persistence status and actual receipt where available. |

Execution identity differs from content identity: identical reruns have equal
input fingerprints and independent executions. Explicit `used`, `generated_by`,
`derived_from`, `evaluates` and `compared_with` edges connect records.
Pass `code_revision=` to `KnowledgeEvaluator` to record a host-supplied execution
code revision; absent revisions remain unknown and no Git lookup is performed.

```python
lineage = report.provenance.lineage(report.aggregates[0].id, max_depth=12, max_nodes=1000)
assert not lineage.truncated
source_records = [r for r in lineage.records if r.record_type == "source"]
```

The traversal reports missing references and bounds. Composition
`consumer.provenance.compose(upstream.provenance)` returns a new bundle atomically;
conflicting immutable IDs and unauthorized tenant/workspace/corpus scopes fail.
Completeness (`complete`, `partial`, `unknown`), execution status and durability
are independent. Declared external history is not SDK verification. Known gaps
remain partial and unknown history never becomes complete through composition.

Source text, original producer bundles, judge requests/responses and explanations
remain protected content in the report/artifacts. Do not put full reports in
logs. Inject `monitor=` and optionally the host's existing `audit=AuditClient(...)`
to emit content-free execution facts. The evaluator creates no second audit store.

## Optional semantic judges

`source_support(provider)` and `meaning_preservation(provider)` evaluate each
claim against **its citations**, not outside knowledge. `JudgeProvider` receives
an explicit request/context and returns a `JudgeResponse`. Local providers declare
`identity.remote=False`; remote use needs both opt-in and current host authority.

```python
from knowledge_eval.judges import HTTPJudgeProvider, JudgePolicy, source_support

judge = HTTPJudgeProvider(
    model="your-model", base_url="https://your-gateway/v1", api_key_env="JUDGE_API_KEY"
)
support = source_support(
    judge,
    policy=JudgePolicy(
        allow_remote=True,
        surrounding_chars=0,
        max_context_chars=16000,
    ),
)
# Supply your application's real current authorizer:
# evaluator = KnowledgeEvaluator(EvaluationSuite(metrics=(support,)), authorize=host_authorizer)
```

Authority is checked for evaluation, source resolution, each remote call, and
response acceptance. Judge identity is captured when the suite is constructed and must remain stable
on the provider. Actual reported response model/revision is retained in call
provenance, including when it differs from the requested model; the evaluator
does not share extraction's response-model alias allowlist. Pin and review your
gateway routing when reproducible comparisons matter.

Default budgets: sequential execution, 60 seconds per async
metric, 30 seconds per judge attempt, 100 judge attempts per run, zero retries.
Configure budgets on `EvaluationSuite`. Opt-in retries apply only to explicitly
retryable transport failures, with a separate provenance record for every attempt.
Too much cited context is unassessed rather than silently truncated. Insufficient
evidence stays distinct from contradiction. Existing extraction verdicts remain
producer observations, not independent judge findings. No provider/model discovery
or remote calls occur on import, construction or deterministic evaluation.

## Baseline comparisons, CI and export

```python
from knowledge_eval import Threshold, compare, export_report

comparison = compare(
    report,
    report,
    thresholds=(
        Threshold(metric_id="finance:currency-retained", minimum=0.95, maximum_regression=0.02),
    ),
)
assert comparison.passed
# An explicit destination is required. Existing files are preserved by default.
# receipt = export_report(report, "/authorized/path/report.json")
```

Comparisons pin case IDs, dataset/source/label versions, slices, ontology and
scoring/judge configuration, including observed model identities. Extraction
producers may differ. Missing model revisions stay unknown: comparable does not
mean a stochastic or unpinned model run is reproducible. Unknown/unassessed/failed
required scores never pass thresholds. There is no default overall quality score
or production qualification certificate.

`export_report(..., format="jsonl")` emits two versioned envelope lines: report
and provenance. `load_report(path)` reads both formats. A separate export receipt
hashes the final bytes after an explicit atomic local write; the original report
remains `returned_only`. The receipt proves the observed local write, not remote
replication or approval. Host persistence is explicit and remains host-owned.

## SDK integration

Install `entity-extract[eval]`. Import
`entity_extract.knowledge_evaluation.from_extraction(result)`. Supply an independent `EvaluationContext`
matching the producer's tenant/workspace/corpus when the result is scoped.
The adapter preserves original IDs, evidence/qualifiers/coverage, upstream
manifests, typed original records and the full producer metadata/provenance.

Run [sdk_adapter.py](../examples/sdk_adapter.py) against a saved `ExtractionResult`
JSON file. No extraction rerun is performed.

`adapt_legacy_metric(definition, scorer, predicted_adapter=..., labeled_adapter=...)`
explicitly adapts tuple/`ScoredObservation` scorers. Missing labels never receive
invented gold. `project_legacy(report, artifact_ref=..., authorize=..., store=...)`
exports authorized, loss-aware aggregate summaries. Full provenance remains in
the referenced report; legacy summaries must not be reaggregated. A report
reference alone is not a materialization receipt. Existing legacy evaluator and
experiment APIs remain unchanged.

## Validation and limits

```sh
python -m pytest -c pyproject.toml packages/knowledge-eval/tests
python -m build packages/knowledge-eval
```

Versioned structural schemas live in [schemas/](../schemas/). Fixture tests demonstrate
mechanics, not real-world model quality. No extraction execution, retrieval or
answer evaluation, graph mutation, automatic publication gate, general reasoning,
autonomous repair, implicit caching or durable scheduler is provided.
