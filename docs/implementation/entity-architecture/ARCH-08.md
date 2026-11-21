# ARCH-08: portable downstream GraphRAG projections

Approved seams: projection creation, existing host candidate/evidence DTO,
GraphRAG BYOG typed table export/import, stale checks, bounded neighborhoods.
TDD reference: `/Users/josephkiype/.agents/skills/tdd/SKILL.md`.

## Implementation

`entity_extract.projections.ProjectionClient` is a separate downstream module.
`EvidenceProjection` pins a complete canonical result and native source digest.
The first concrete consumer delegates to the existing
`ExtractionResult.as_candidate_set()` rich host DTO projection. The second emits
`GraphRAGExport` with typed deterministic entity/relationship/text-unit tables,
canonical row mappings, original span/version mappings, and the full sidecar.
There are no reverse dependencies or framework/model imports.

The supported scope is `graphrag_byog_structural_claims_v1`. Source assertions are
reified as source-claim nodes. Structural subject/object links have explicit unit
weight, never confidence. Literal values, RDF datatype/language, qualifiers,
polarity, attribution, source-time precision, support verdict, and original
candidate state remain distinct in source-claim data. No positive shortcut is
created. Duplicate display labels receive collision-safe aliases derived from the
full canonical ID. Canonical IDs remain stable in mappings; no evidence identity
is replaced by a framework display title.

Text units contain exact original support excerpts, including all spans, with
native block/range/source-version/generation mappings. Source neighborhoods keep
canonical claims separate from their derived retrieval role, enforce node/claim,
hop, codepoint and UTF-8 quote budgets, and never include the full-result sidecar.
All supporting spans enter with their claim or the claim is omitted. Quote budgets
count repetitions; they are not token counts or complete JSON size bounds.

Every operation rechecks current permissions for the included source, native
regions, spans, entities/assertions, provenance and typed protected references.
Cross-tenant reads and a supplied original source with another tenant's producer
provenance fail. No partial response is returned after denial. Import requires a
trusted original document, revalidates exact grounding and canonical identities,
and reconstructs expected tables/mappings rather than trusting even rehashed
framework data. Source changes conflict; `status` also compares the current
extraction artifact to detect context/configuration drift. The host retains current
revision and artifact authority; hashes are not authentication or access grants.

## Primary documentation

Verified 2026-11-21:

- [Microsoft GraphRAG BYOG](https://microsoft.github.io/graphrag/index/byog/): minimum
  graph fields, optional source text-unit input, Parquet and downstream workflows.
- [Microsoft GraphRAG outputs](https://microsoft.github.io/graphrag/index/outputs/):
  relationship endpoints are titles and text-unit associations remain explicit.
- [Microsoft GraphRAG local search](https://microsoft.github.io/graphrag/query/local_search/):
  combines graph context with source excerpts; configured retrieval remains downstream.

The JSON tables are an interchange, not an already runnable GraphRAG index or a
general framework/version compatibility promise. The host may convert rows to
Parquet. Communities, generated reports/descriptions, embeddings, answering,
token counts and policy approvals remain downstream; none are invented here.

## Evidence

Red: the first public test failed on the missing projection module. Bounded
neighborhood test then failed on the missing neighborhood operation. A supplied
original source with a different provenance tenant exposed a missing tenant check;
the check was added and rechecked through import.

Green: **14 projection tests** cover both concrete consumers, duplicate Unicode
labels, negative and literal/quantity claims, multi-span grounding, exact source
and generation mappings, deterministic serialized tables, actual source round-trip,
source/configuration drift, rehashed-table tampering, bad native evidence,
UTF-8/codepoint context limits, live permissions on all six operations, tenant
isolation, scoped reference permissions, and parser/chunk/extraction provenance.

The complete entity SDK suite passed: **137 passed, 6 skipped**, five existing
SWIG deprecation warnings, 22.77 seconds. Skips are graph-backend conformance
requirements; no new graph-backend behavior is introduced. After indexing mention
lookups to avoid repeated scans, all 14 projection checks passed again. Ruff and
mypy pass for the new module/tests/example.

Offline example `packages/entity-extract/examples/projections.py` wrote six JSON
artifacts under `/tmp/entity-projection-example` and reported 3 entity/claim nodes,
2 structural links, 3 exact excerpts, and an exact serialized-result round-trip.
Fixture output establishes mechanics only, not model or retrieval quality.

User documentation: `packages/entity-extract/docs/projections.md`. New public
contracts for ARCH-09 schema export: EvidenceProjection, GraphRAGEntityRow,
GraphRAGRelationshipRow, GraphRAGTextUnitRow, GraphRAGTables, CanonicalMapping,
EvidenceMapping, GraphRAGExport, ProjectionStatus, NeighborhoodLimits,
EntityNeighborhood. No shared master tracker or runtime code was modified.
