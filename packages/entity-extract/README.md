# entity-extract

Python 3.11+ SDK for extracting entities and qualified relationship candidates
from original source text. It validates exact evidence, records versioned
provenance, and optionally writes candidates to a graph through recoverable plans.
Import `ExtractionClient` directly; no application server is required.

Dependency direction: `entity-extract → document-parser + chunk-embed +
monitoring-audit + pydantic`. Evaluation is an optional downstream integration;
`knowledge-eval` remains independently usable.

```sh
# From the repository root, in your virtual environment:
python -m pip install -e packages/monitoring-audit -e packages/chunk-embed \
  -e packages/document-parser -e packages/entity-extract
```

The [SDK guide](docs/guide.md) contains a complete offline deterministic example
and explains evidence and strategy mechanics. The [API reference](docs/api.md)
lists public methods, typed results, every extraction configuration default,
provider consent, extension contracts and troubleshooting. The
[ontology guide](docs/ontology.md) covers local RDF, scopes, retrieval and the
bounded SHACL subset.

| Need | Package documentation |
| --- | --- |
| Atomic structured facts, native tables, field evidence and automatic repair | [Structured extraction](docs/structured.md) |
| Accepted-window checkpoints, metadata stores and migrations | [Storage](docs/storage.md) |
| Reuse after source edits and proposed changes | [Incremental extraction](docs/incremental.md) |
| Graph plans, unknown acknowledgements, recovery and abandonment | [Materialization](docs/materialization.md) |
| Checked GraphRAG interchange and bounded neighborhoods | [Projections](docs/projections.md) |
| Independent custom metrics, judges, baselines and export | [knowledge-eval](../knowledge-eval/README.md) |
| Optional composition into a document-to-product workflow | [Knowledge products](../knowledge-orchestrator/docs/products.md) |

Optional extras are `http`, `ontology`, `falkordb`, `neo4j`, `postgres`, `yaml`
and `eval`; install only the adapters you select. Serialized contract schemas
live in [schemas/](schemas/). HTTP execution requires an
explicit provider/model, remote-processing consent and an allowed-model policy.
No tokenizer or model selection runs implicitly. The opt-in
[`QuoteGroundingProvider`](docs/guide.md#optional-quote-grounding) derives offsets
from uniquely matched source quotes while preserving strict final evidence checks.
Candidate writes preserve
candidate state. A support verdict or durable metadata record never grants
publication approval.

Run the complete offline parser → chunks → embeddings → extraction → memory
graph example from the repository root:

```sh
python packages/entity-extract/examples/pipeline.py
python packages/entity-extract/examples/checkpoints.py
python packages/entity-extract/examples/materialization.py
python packages/entity-extract/examples/projections.py
python -m pytest -c pyproject.toml packages/entity-extract/tests
```

The shared repository pytest configuration supplies PostgreSQL fixtures; use its
fixture prerequisites. From this package directory use
`python -m pytest -c ../../pyproject.toml tests`. These fixtures demonstrate
mechanics and recovery boundaries, not production model quality. The
[qualification example](examples/qualification.py) and its
[contract](examples/QUALIFICATION.md) keep that distinction explicit.
