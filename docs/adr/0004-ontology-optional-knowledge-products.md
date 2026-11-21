# ADR 0004 — Ontology-optional knowledge products and exact graph projections

Status: accepted for the local reference implementation, 2026-11-20.

A knowledge product combines authorized source artifacts, a reviewed authoritative graph, and a frozen full-text/vector search projection. An ontology is optional extraction guidance and validation context; it does not determine whether a document can yield entities and relationships.

## Processing and authorities

Every consented document runs bounded entity/relationship extraction after its ontology-neutral parse. With a pinned ontology, identifiers must resolve against its approved vocabulary and selected classes. Without one, the model proposes classes and properties under `urn:knowledge-docs:open:{class|property}:<slug>`. These terms retain resolved model provenance and evidence, and are explicitly proposed vocabulary, not an uploaded or SHACL-validated ontology. Open extraction never silently creates an ontology bundle. Exact Unicode source quotes, window coverage, accepted immutable retries and candidate review states apply to both modes.

FalkorDB owns entities, assertions, relationships, review decisions and revisions. PostgreSQL owns document/artifact mappings, processing generations, policy references, operation intents/receipts and publication pointers. Elasticsearch owns chunk text, contextual prefixes, dense vectors and retrieval metadata. MinIO holds immutable originals and derived artifacts. Vectors are not duplicated into PostgreSQL or FalkorDB.

Local preparation without provider consent succeeds without model calls and reports `extraction_state=pending_consent`, `extraction_complete=false`. It is not publication-ready. Existing documents can preview and submit ontology-free reprocessing from the retained parse; preview is local, submission requires consent. Extraction with no supported facts can complete with empty results. Model extraction is not a completeness or factual-entailment guarantee.

## Product and link identities

Tenant plus `corpus_id` scopes a knowledge product; `release_id` identifies its immutable version. A request pins concrete graph and index identities. New projection rows contain `graph_name`, native integer `graph_revision`, `release_id`, `corpus_id`, `assertion_ids`, and `entity_ids` beside the chunk and its vector.

The release manifest freezes complete, accepted, parse-matched candidate artifact references, including historical generations needed by retained curation. Associations are computed from half-open original-block source spans in `Chunk.spans` and `CandidateAssertionSet.assertion_grounding`. Shared documents, blocks, pages or evidence IDs alone never prove a link. Published assertion payloads must match their frozen extraction, except for reviewed state, and endpoints must exist in the sealed graph. Unprovable historical grounding fails publication rather than inventing an association.

Graph references are covered by the same canonical projection digest as chunk text, preserved float32 vectors, evidence and ACL terms. Additive fields preserve existing legacy canonical bytes; old sealed releases remain immutable. Legacy search explicitly reports missing exact mappings and supplies no coarse document-wide graph context. Rebuild a new release to gain mappings.

Search expands only assertion IDs on retrieved chunks from the pinned graph. Current authorization is checked for every supporting source; denied facts and their endpoint identifiers are removed even for old releases. Ordinary serving contains approved facts; candidates remain reviewer-only. `entity_ids` are the endpoints of approved linked assertions, not an assertion that every mention-only entity has been approved. The complete reviewer graph remains available separately.

## Limits and qualification

The reference `.env` enables OpenRouter and `openai/text-embedding-3-small` (1536 dimensions). SDK deployments can still select a lexical-only provider configuration, which is disclosed as having no embeddings. Embeddings are frozen during release construction; upload/preparation does not itself imply a published search index. Graph/index publication remains a validated PostgreSQL pointer transition.

Cross-document identity resolution, semantic equivalence between independently discovered terms, general corrected-value supersession, and mention-only entity publication require separate explicit resolution/curation workflows. Accepted graph changes are not overwritten by re-extraction. Missing extraction provenance blocks a new exact projection until recovered or explicitly re-grounded. Candidate lineage and assertion scans have bounded budgets; corpus-scale memory/latency and partition qualification remain open. No accuracy, throughput or million-document capacity guarantee follows from local integration tests.
