# knowledge-eval

Python 3.11+ SDK for evaluating **saved knowledge**: entities, qualified claims,
source spans and processing coverage. Import it into your application, construct
an `EvaluationSuite`, and inspect a typed `EvaluationReport`. Deterministic metrics
run offline; optional model judges require an explicit provider and authority.

The dependency direction is `knowledge-eval → monitoring-audit + pydantic`.
It does not import entity-extract, parse documents, start a service, or own a graph.
The optional extraction adapter lives in `entity_extract.knowledge_evaluation`.

```sh
# From the repository root; use your existing virtual environment.
python -m pip install -e packages/monitoring-audit -e packages/knowledge-eval
# Add [http] only for HTTPJudgeProvider.
```

```python
from knowledge_eval import EvaluationCase, EvaluationSuite, KnowledgeEvaluator, KnowledgeSnapshot
from knowledge_eval.builtin import reference_integrity, source_span_fidelity

text = "Zoë paid €5."
snapshot = KnowledgeSnapshot(
    id="payment",
    revision="1",
    sources=({"id": "s", "version": "1", "text": text},),
    entities=({"id": "zoe", "label": "Zoë"},),
    claims=(
        {
            "id": "c",
            "subject_id": "zoe",
            "predicate": "paid",
            "literal": "€5",
            "evidence_ids": ("e",),
        },
    ),
    evidence=({"id": "e", "source_id": "s", "start": 0, "end": len(text), "quote": text},),
)
report = KnowledgeEvaluator(
    EvaluationSuite(
        metrics=(reference_integrity(), source_span_fidelity()),
    )
).evaluate([EvaluationCase(id="payment-case", snapshot=snapshot)])
assert report.status == "complete"
assert all(a.value == 1 for a in report.aggregates)
```

Those scores establish reference and quote consistency. They do not establish
whether a claim is supported semantically, whether every source fact was extracted,
or whether knowledge is approved for publication.

Read the [evaluation guide](docs/guide.md) for built-ins, semantic judges,
provenance, baselines and export, then the [API and operations reference](docs/api.md)
for typed inputs, reducers, thresholds, permissions and failure handling.
[external.py](examples/external.py) is a complete offline custom-metric example;
[sdk_adapter.py](examples/sdk_adapter.py) evaluates an existing extraction JSON.
The optional [knowledge product API](../knowledge-orchestrator/docs/products.md)
composes the SDKs for document-to-product workflows.

```sh
python packages/knowledge-eval/examples/external.py
python -m pytest -c pyproject.toml packages/knowledge-eval/tests
```

The shared repository test configuration supplies PostgreSQL fixtures; follow its
fixture prerequisites for tests. From this package directory use
`python -m pytest -c ../../pyproject.toml tests`. Export schemas are packaged under
[schemas/](schemas/). Tests demonstrate SDK mechanics, not production model quality.
