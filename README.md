# Knowledge SDKs

Seven Python SDKs for capturing documents, preserving source evidence, extracting knowledge, evaluating it, and orchestrating recoverable workflows. Install the packages you need and import their public interfaces. Package source, API documentation, examples, schemas, tests, and optional service assets belong to the packages; the repository root contains development tooling and the unified SDK handbook.

| Package | Python import | Detailed documentation |
| --- | --- | --- |
| [monitoring-audit](packages/monitoring-audit) | `monitoring_audit` | [Monitoring, audit, telemetry, and transactions](packages/monitoring-audit/docs/api.md) |
| [chunk-embed](packages/chunk-embed) | `chunk_embed` | [Chunk planning, embeddings, governance, and provenance](packages/chunk-embed/docs/guide.md) |
| [document-parser](packages/document-parser) | `document_parser` | [Parsing, canonical evidence, engines, and lineage](packages/document-parser/docs/guide.md) |
| [entity-extract](packages/entity-extract) | `entity_extract` | [Extraction, grounding, metadata, recovery, and graph projections](packages/entity-extract/docs/guide.md) |
| [knowledge-eval](packages/knowledge-eval) | `knowledge_eval` | [Metrics, thresholds, judges, comparisons, and reports](packages/knowledge-eval/docs/guide.md) |
| [knowledge-orchestrator](packages/knowledge-orchestrator) | `knowledge_orchestrator` | [Workflows, policies, capture, budgets, and recovery](packages/knowledge-orchestrator/docs/api.md) |
| [knowledge-sources](packages/knowledge-sources) | `knowledge_sources` | [Filesystem/S3 capture, outbox, checkpoints, and updates](packages/knowledge-sources/docs/guide.md) |

Packages support Python 3.11+. Development uses Python 3.12. There is no root distribution or application server.

For one document covering the entire SDK, read the [Unified SDK Handbook](SDK-GUIDE.md), including the end-to-end journey, all seven package references, configuration, storage, recovery and operations. The shorter [end-to-end guide](packages/knowledge-orchestrator/docs/end-to-end.md) follows one complete product through all seven SDKs.

The [developer runbook](packages/knowledge-orchestrator/docs/operations.md) covers source navigation, actual test selection, local services, schema packaging and the documentation accuracy review. Its content is also included in the unified handbook.

## Create and verify a product through imports

Install the optional product integration from built wheels or an available package index:

```sh
# After building this checkout's seven packages:
pip install packages/*/dist/*.whl 'knowledge-orchestrator[product]'
```

From this source checkout, `uv sync --python 3.12 --group dev` installs all seven local packages and development dependencies. It does not publish them. Then:

```python
from knowledge_orchestrator.products import (
    KnowledgeProductConfig,
    create_product,
    load_product_extractions,
    verify_product,
)

# Explicitly parse this file as configuration. It is never executed or modified.
config = KnowledgeProductConfig.from_env(".env")
manifest = create_product(
    source_dir="documents",
    output=".products/my-research",
    config=config,
    allow_remote=True,
    product_id="research",
)
verification = verify_product(".products/my-research", source_dir="documents")
print(verification["status"], verification["document_count"])
for result in load_product_extractions(".products/my-research"):
    print(len(result.entities), len(result.assertions))
```

The `from_env` profile enables layout parsing, local image OCR (install Tesseract traineddata), and atomic structured extraction with bounded repair. Native table cells become scoped measurements and parameters. Prose facts carry typed endpoints, field evidence, context and conditions. `load_product_extractions` loads supported claims; use `view="candidates"` or `view="needs_review"` for diagnostics. See the [structured extraction guide](packages/entity-extract/docs/structured.md). Live calls use your explicit models and credentials; `allow_remote=True` authorizes remote processing. `verify_product` reloads the portable bundle and replays recorded decisions without model calls. The [product guide](packages/knowledge-orchestrator/docs/products.md) covers bundle contents and historical profiles. Automatic support is separate from human or publication approval. Every new product also passes its bundled ontology through extraction and requires full SHACL Core conformance through pySHACL before success. Domain ontology/shapes extend the base contract; see the [ontology and SHACL guide](packages/entity-extract/docs/ontology.md).

The deterministic offline example composes the same SDK API with fixture providers:

```sh
.venv/bin/python packages/knowledge-orchestrator/examples/create_knowledge_product.py \
  --output .products/example
```

To run the live example explicitly with an existing environment file:

```sh
.venv/bin/python packages/knowledge-orchestrator/examples/create_knowledge_product.py \
  --mode live --env-file .env --allow-remote \
  --source-dir documents --output .products/live-research
```

Supply your own documents through `--source-dir` (for example, a local `documents/` directory) and choose an absent or empty output directory. The checked-in fixture corpus supports the local example without private files. Your `.env`, input documents, and generated products are local data, not SDK source. Structural verification establishes internal consistency and source fidelity. The [semantic review guide](packages/knowledge-orchestrator/docs/semantic-review.md) explains source-bound corrections, preserved execution evidence, and loading the effective knowledge view. Semantic recall, approval, and publication remain separate host concerns.

## Develop and build

```sh
uv sync --python 3.12 --group dev
make lint typecheck test-unit
make build
```

`make build` builds seven independent wheels and source distributions. Run a package suite from the repository root with `python -m pytest -c pyproject.toml packages/<name>/tests`. From a package directory use `python -m pytest -c ../../pyproject.toml tests` to load shared repository fixtures. PostgreSQL tests require `KDOCS_TEST_POSTGRES_URL` pointing to a disposable database with schema-creation privileges; each test isolates its own schemas. Other external integrations have explicit opt-in settings in package documentation.
