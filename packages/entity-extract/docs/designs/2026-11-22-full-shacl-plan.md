# Full SHACL Core Integration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Replace custom SHACL validation with pySHACL and validate ontology-aware portable knowledge products before acknowledgement.

**Architecture:** The extractor owns graph validation, pinned schema artifacts, canonical/domain bindings and qualified RDF projection. The orchestrator propagates schema context and gates export with a complete-product validation receipt. Existing extraction and bundle protocols remain readable.

**Tech Stack:** Python 3.11+, pySHACL/RDFLib, existing Maplib/PyOxigraph ontology support, Pydantic and seven existing SDKs.

**Spec:** `2026-11-22-full-shacl-design.md` in this directory, approved by the user.

## Global Constraints

- Seven packages only; preserve public legacy imports and old serialization when new fields are absent.
- Full SHACL Core, local graphs, no Java/remote imports/JS/advanced rules or inference expansion.
- Product validation is enabled by default; domain schemas extend reserved base definitions.
- Failures retain diagnostics and never acknowledge source events or install a success manifest.
- Preserve private environment files and do not restore archived user data or make paid calls.
- Preserve conditional, negative and contextual claims as qualified records, never unconditional shortcuts.

## Review Focus

- A domain mapping with the right label but wrong class/property role must fail preflight (Task 2).
- A complex result path and nested report detail must survive normalization/serialization (Task 1).
- A conditioned or negative claim must not become an unconditional graph fact (Task 3).
- Incremental recovery must bind the same schema inputs and invalidate changed schema context (Task 4).
- Removing a protocol marker or rehashing a changed RDF artifact must not silently enter historical verification (Task 5).

## Task 1: Full Core validation

Files: `ontology/engine.py`, `ontology/worker.py`, `ontology/manager.py`, `ontology/models.py`, `entity-extract/pyproject.toml`, tests `test_shacl_core.py`.

Interface: `validate_core(data, shapes, *, syntax='turtle', ontology=None, timeout_seconds=30, max_bytes=..., max_triples=...) -> ValidationReport`; full RDF report retained with engine/profile/policy identities. Existing `OntologyManager.validate` delegates to it.

- [x] Write public tests for logical/nested/qualified shapes, numeric bounds and complex paths; observe failure against the subset.
- [x] Implement explicit optional dependency, secure local parsing, process deadline/output limits, normalized full report and actual pySHACL execution; remove the active subset.
- [x] Test malformed/non-Core schemas, network denial and process failure; run focused tests and types.

## Task 2: Pinned schema and term bindings

Files: `ontology/product_schema.py`, packaged `ontology/resources/*.ttl`, tests `test_product_schema.py`.

Interface: `ProductSchema` describes additional ontology/shapes text, local dependencies, exact scope and explicit class/property bindings. `resolve_product_schema(...)` supplies base/effective artifacts, digests and bounded extraction context; `schema_ontology(...)` returns the pinned bundle.

- [x] Write failing tests for nonempty bundled schemas, additive domain constraints, reserved namespace protection, ambiguous/undeclared/role-incompatible bindings and scope validation.
- [x] Implement versioned resources and strict preflight, before provider calls; preserve base contracts and local-only dependencies.
- [x] Verify resources load from a built wheel, not source paths.

## Task 3: Qualified RDF projection

Files: `ontology/product_rdf.py`, tests `test_product_rdf.py`.

Interface: `project_product_rdf(extractions, schema) -> (graph_text, mapping)` deterministically projects effective extractions to qualified claim/entity/evidence records and declared domain terms.

- [x] Write failing tests for source/claim IDs, field spans, context, conditions, polarity, exact literal/datatype preservation and cross-document mapping.
- [x] Implement projection, preserving canonical tuples and explicit domain interpretation; no unconditional shortcuts.
- [x] Validate the graph against real bundled shapes with the full engine; change a required relation and require nonconformance.

## Task 4: Ontology-aware structured orchestration

Files: `structured/runtime.py`, extraction client/incremental seams where required, orchestrator `adapters.py`, product config/builder, tests `test_structured_ontology.py` and orchestrator adapter tests.

Interface: propagate pinned ontology/scope/schema identity through generation/assessment/repair/coverage and ordinary/incremental extraction without changing canonical role vocabulary.

- [x] Write failing provider-capture tests proving nonempty ontology guidance and exact pinned versions in actual structured requests.
- [x] Add bounded context and forward dependencies through adapters; capture pins and invalidate mismatched reuse.
- [x] Run extraction and orchestrator targeted regression suites and types.

## Task 5: Product gate, bundle and replay

Files: product `schema.py`, `builder.py`, `config.py`, `verification.py`, `structured.py`, tests `test_product_shacl.py`.

Interface: default-enabled schema settings; export graph/mapping/schema/report artifacts and a schema validation receipt. Reconstruct and revalidate from bundle-only inputs in `verify_product`.

- [x] Write failing tests for all-seven-SDK conformance, nonconformance/malformed schema failures without acknowledgements/manifest, additive constraints, rehashed tampering and marker removal.
- [x] Resolve schema before processing, validate assembled effective graph before all acknowledgements, export diagnostics, bind manifest and receipt identities.
- [x] Preserve historical verification paths explicitly; compare RDF/report semantics independent of blank-node naming.
- [x] Run copied installed example and bundle relocation with networking blocked and original inputs removed.

## Task 6: Documentation, review and release verification

Files: package guides/API/schema exporter, README/handbook, this plan and implementation ledger.

- [x] Document default behavior, custom schemas/bindings, qualified RDF paths, no inferred facts, report scope and historical compatibility.
- [x] Run static checks, configured PostgreSQL/package tests, seven package builds and clean-wheel execution.
- [x] Review changes against the captured pre-implementation baseline through independent Standards and Spec reviewers; fix important findings with RED→GREEN regressions.
- [x] Remove disposable generated environments/artifacts after verification, preserving evidence outside the SDK checkout and unchanged environment files.

## Execution rulings

The user explicitly approved the written design and said to implement it. Execute inline without a second plan-approval pause. Keep the current dirty task branch and compare against a captured source baseline; do not commit or relocate pre-existing user changes. Review only this feature's diff. This is one connected SDK change, not independent service projects.
