# Portable evidence projections

`entity_extract.projections` is a downstream module. It imports no GraphRAG,
network, model, tokenizer, RDF, graph engine, or dataframe implementation. Canonical
entity/assertion IDs, original source spans, source versions, metadata, and producer
provenance remain in a typed `EvidenceProjection` sidecar. Its digest pins the
entire serialized result; its source digest independently pins document content,
structure, native evidence, and generation identity. Neither digest grants access
or authenticates an untrusted producer.

```python
from entity_extract.projections import GraphRAGExport, ProjectionClient

projection_client = ProjectionClient(authorize=host_current_permission_check)
projection = projection_client.project(result, context=current_context)

# Consumer 1: the candidate/evidence compatibility DTO.
candidate = projection_client.to_candidate_set(projection, context=current_context)

# Consumer 2: a typed GraphRAG BYOG table interchange.
exported = projection_client.export_graphrag(projection, context=current_context)
wire = exported.model_dump_json()
parsed = GraphRAGExport.model_validate_json(wire)
restored = projection_client.import_graphrag(
    parsed, source=trusted_original_document, context=current_context
)

status = projection_client.status(
    projection, source=current_document, result=current_result, context=current_context
)
```

`to_candidate_set` delegates to `ExtractionResult.as_candidate_set`; it preserves
all mention and relationship support spans. Import reconstructs no claims from
lossy tables: it checks the full sidecar, source binding, canonical IDs, exact
quote ranges, qualifier support, and deterministic table/mapping reconstruction.
A changed source raises `ConflictError`; inconsistent tables or source grounding
raise `ValidationFailure`. Call `status` with the current extraction to detect a
new model, prompt, ontology, reference data, or strategy fingerprint even when the
source text has not changed. The host decides which result revision is current.

## Supported interchange

The explicit scope is `graphrag_byog_structural_claims_v1`. Official Microsoft
GraphRAG documents BYOG entity/relationship tables plus optional text units,
normally stored as Parquet. Its minimum graph table fields are reproduced here.
[GraphRAG BYOG documentation](https://microsoft.github.io/graphrag/index/byog/)

Each canonical entity becomes an entity row. Each assertion becomes an additional
`source_claim` entity row retaining its exact semantic JSON and source quotations.
Relationship rows connect that claim to its subject and, for resource-valued
claims, object. They express structural roles. A negative, conditional, attributed,
temporal, uncertain, or literal claim therefore cannot silently become a positive
entity-to-entity relationship. Literal values and datatype/language stay on the
claim and in the full sidecar; they are not invented resource identities. Source
support assessments and candidate/publication state remain separate fields.

Canonical mappings identify every table row and assertion role. Entity titles use
collision-safe canonical aliases because GraphRAG relationships identify endpoints
by their titles. Table IDs remain canonical IDs or deterministically derived role
IDs; the implementation does not invent UUIDs. Text-unit rows are exact original
support excerpts, with separate mappings for their document, generation, source
version, block, offsets, and native evidence references.
[GraphRAG output schema](https://microsoft.github.io/graphrag/index/outputs/)

All weights are explicitly **structural unit weights of 1.0**, never confidence or
model strength. Human-readable numeric IDs are deterministic per-table ordinals.
No token count, generated description, embedding, community, report, approval,
model call, or storage receipt is invented. No GraphRAG runtime is initialized.
JSON export is a portable typed interchange, **not a complete runnable GraphRAG
index**. A host may convert these rows to Parquet using its own dataframe adapter.
Local/DRIFT retrieval additionally needs the framework's configured embeddings and
workflows; community summaries and answers remain downstream.
[GraphRAG local search](https://microsoft.github.io/graphrag/query/local_search/)
The SDK versions its structural interchange contract; no general framework/version
compatibility is claimed.

## Permissions and bounded neighborhoods

The optional host callback receives `phase`, `context`, and `inputs` as keyword
arguments and must return exactly `True`. Every operation rechecks the current
source, native evidence, individual spans, entities/assertions, provenance, and
protected metadata references. Cross-tenant reads fail. Omitted callbacks support
local in-memory use only; production hosts supply their authority. Failures expose
no partial result. Exported files contain protected source text and belong in the
host's authorized artifact storage; this module does not create a competing store.

```python
context = projection_client.neighborhood(
    projection,
    root_ids=(entity_id,),
    max_hops=1,
    max_entities=20,
    max_assertions=30,
    max_evidence_chars=10000,
    max_evidence_bytes=40000,
    context=current_context,
)
```

Neighborhoods contain selected canonical entities, mentions, claims, all supporting
spans, and support assessments. They do not include the full-result sidecar or
full document. Counts/hops and quote codepoint/UTF-8 budgets are enforced; quote
budgets count every returned quote, including repetitions. A claim and all support
spans enter together or are omitted, and `truncated` reports omitted reachable
context. These are evidence quote budgets, not token or complete JSON size claims.
The source and result digests permit later stale checks. They are retrieval
structures and cannot establish truth or approve a claim.

Run the offline mechanical example:

```shell
python packages/entity-extract/examples/projections.py --output /tmp/projection-example
```
