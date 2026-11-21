# ADR 0012: independent entity extraction and immutable metadata

Status: accepted, 2026-11-21. Basis: user-approved implementation plan and [research](../research/entity-extraction-graphrag.md).

## Decision

Create `entity-extract`, depending on `document-parser`, `chunk-embed` and `monitoring-audit`, with no reverse dependency. Move database-neutral semantic and ontology implementations and the legacy extractor into this package; preserve runtime import paths through compatibility modules. Keep the legacy runtime profile unchanged by default. Opt-in runtime configuration is captured in submitted jobs; metadata uses the existing host ledger and its admission/lease fences.

Expose original source mappings, mention links, candidate assertions, multi-span evidence, assessments and resolution proposals. New standalone clients default to a bounded deep strategy. Plug-ins receive only declared tools/context; extension awaits obey the execution deadline. Completion calls use the centrally admitted budget and selected model. No arbitrary Cypher, URL fetch, ontology mutation or approval tool is exposed.

Use all RDF ontology classes by default, optionally selecting exact IRIs. Ontology scope is pinned and digested; lookup/reference data remains separate. Guidance permits open discoveries; strict mode rejects them. Keep existing RDF engines and limited validators without advertising a general reasoner.

Persist candidates through a minimal graph adapter with bounded atomic mutations, revision checks, immutable IDs, mutation checksums and operation receipts. FalkorDB is the default adapter selector; Neo4j is independently qualified. Require explicit endpoint, namespace and initialization. Multi-batch operations retain stable operation IDs and reconcile authoritative receipts after uncertain acknowledgements. Host publication, release and approval remain separate authorities.

Expose 21 typed records in `MetadataBundle`, retaining parser/shared identities. `chunk-embed` owns `semantic_run` and `chunk_vector`; extraction owns its context/graph/governance records. `chunck_vector` is an input alias only; `_kg_delta` remains the wire type. Snapshot ID differs from logical ID. Later revisions require predecessor links and compare-and-swap advancement. Later activities have independent executions, linked to the original extraction without mutating it. Graph materialization observations are separate projections linked to candidate records and receipts.

In-memory vectors have actual checksums and `returned_only` state. A caller must supply a verified checksum, artifact reference and observed receipt for materialization metadata. Memory, explicit PostgreSQL migrations, and host-ledger adapters share snapshot semantics. Memory receipts prove process-local acceptance, not durable storage.

## Consequences

Exact evidence and conservative resolution make abstention visible. Structured output and source offsets cannot guarantee semantic truth; staged/deep verification remains an assessment requiring appropriate evaluation. Finite ontology neighborhoods can omit eligible terms, reported explicitly. Large writes are resumable bounded batches, not one global transaction. The SDK supports downstream GraphRAG integrations via identities/evidence without owning communities, answer generation or graph promotion.

Install backends as extras. Core imports and offline examples do not initialize model, RDF, database or tokenizer engines. No workbench modifications are part of this decision.
