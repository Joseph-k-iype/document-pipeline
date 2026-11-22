# Structured Knowledge Implementation Plan

> For agentic workers: use Superpowers executing-plans task by task, with TDD and a final fresh Standards/Spec review.

**Goal:** Implement the approved structured strategy and verify real structured facts against the two test PDFs.

**Architecture:** Extend the existing qualified assertion contract without changing legacy serialization. A structured window strategy uses the existing execution call seam, deterministic native-table facts, atomic prose candidates, typed validation and bounded repair. Product export selects supported claims and preserves unresolved candidates separately.

**Tech stack:** Existing seven Python SDKs, Pydantic, PyMuPDF, HTTP completion/embedding adapters, pytest, PostgreSQL adapters.

**Spec:** [Approved design](2026-11-22-structured-knowledge.md).

## Global constraints

- Seven packages; no new mandatory cross-package dependency.
- Preserve all previous edits, `.env`, originals and products. No paid calls until local checks pass.
- Existing strategies, qualified assertions, graph persistence and historical product verification remain compatible.
- Claims must be atomic; no `reports-*` predicates in the new supported view.
- All actual provider requests use the existing permission, budget, audit and capture seam.
- Two semantic repair rounds maximum; incomplete responses and operation failures fail closed.
- Unknown source facts remain explicit; no fabricated source fixes or approval.
- Work natively on the existing task branch. Review from the captured SDK file baseline; do not commit preexisting work.

## Review focus

1. Legacy JSON/hash stability when optional structured fields are absent.
2. Same model/number across different system rows or thresholds must remain distinct.
3. A repair changing an endpoint or qualifier must be grounded and reassessed.
4. Unresolved source conflicts must not leak into the supported view or disappear from accounting.
5. Missing provider decisions, budget exhaustion and semantic gate failure must prevent acknowledgement and a success manifest.

## Task 1: Qualified structure and integrity

Files: `semantic.py`, `models.py`, `writing.py`, `client.py`; new `structured/contracts.py`, `structured/validation.py`; tests `test_structured_contracts.py`.

Interfaces: qualified assertions gain optional typed `context`, `field_support`, `scope_id`, `semantic_status`. `ClaimContext` carries role, source value and optional entity identity. `FieldSupport` maps a JSON-pointer-like field path to claim-evidence span indices. `ExtractionResult.semantic_report` is optional and omitted when absent.

- [x] RED: old qualifiers dump byte-for-byte unchanged; valid contextual measurement round trips; invalid/missing field evidence and wrong roles rejected.
- [x] Run `pytest -c pyproject.toml packages/entity-extract/tests/test_structured_contracts.py -q`; observe specific failures.
- [x] Implement typed contracts and a pure `validate_structured_claim` seam; call it at candidate and persistence validation.
- [x] GREEN: targeted tests and legacy semantic/projection tests pass.

## Task 2: Source context and native tables

Files: new `structured/source.py`, `structured/tables.py`, `structured/vocabulary.py`; tests `test_structured_tables.py`.

Interfaces: source catalog maps IDs to exact admitted spans; source context resolves numbered references with bounded original text. `table_candidates(document, admitted)` returns grounded candidates and cell-accounting records without provider calls.

- [x] RED: synthetic baseline/augmented accuracy matrix produces distinct correct values and threshold/system context; parameter table distinguishes default/reported roles; unsupported cells are accounted for; equal Decimal values are not conflicts.
- [x] Run the table tests and observe missing behavior.
- [x] Implement deterministic row/column/header/value mappings and exact offsets. Use table captions and explicit reference context; never infer denominators.
- [x] GREEN: literal expected values and scopes pass; ambiguous layouts remain unresolved.

## Task 3: Structured generation, assessment and repair

Files: new `structured/runtime.py`, `structured/wire.py`, `structured/prompts.py`, `structured/assembly.py`; integrate `client.py`, `config.py`; tests `test_structured_strategy.py`.

Interfaces: `ExtractionConfig(strategy="structured")` selects the built-in strategy. Internal window execution returns proposals, admitted original context, dispositions and accounting. Every completion is made through `_Execution.call`; wire models select evidence IDs, never fabricate offsets.

- [x] RED: public `ExtractionClient.extract` returns atomic relations with context; wrong endpoint repaired and rechecked; double negation/type errors fail rules; omitted assessment IDs and exhausted budgets fail; two repair rounds remain bounded.
- [x] Implement generation, deterministic validation, explicit per-field assessment and complete replacements. Reuse existing window concurrency and provenance. Skip the legacy reviewer for this strategy.
- [x] Add coverage recovery through the same validation path; retain rejected/unresolved input and reasons in the semantic report.
- [x] GREEN: focused tests plus the full package suite pass.

## Task 4: Product views, semantic gates and replay

Files: product `config.py`, `builder.py`, `verification.py`, `reviews.py`; new product structured export helper; extraction evaluation adapter; tests `test_structured_product.py`.

Interfaces: the recommended live profile uses `strategy="structured"`, without the legacy source-report review. Raw structured candidates remain in `extraction.json`; effective supported view and unresolved/rejected artifacts are separately declared. `load_product_extractions(..., view=...)` preserves its existing default and historical behavior.

- [x] RED: seven-SDK fixture journey exports nonempty supported structured relations; conflict candidates stay out of effective view; failed semantic gate has no success manifest/ack; relocation and rehashed tampering checks exercise actual SDKs.
- [x] Implement view selection, report bindings and export gates before acknowledgement. Preserve current raw receipts.
- [x] Reconstruct structured decisions from captured normalized requests/responses and deterministic table evidence; never silently regenerate missing responses.
- [x] GREEN: new product tests and historical product verification pass.

## Task 5: Semantic reference checks and documentation

Files: package docs and schema exporters; synthetic fixtures and private reviewed PDF reference set under `.superpowers/structured-implementation/`.

- [x] Freeze independent tuple/context references before runtime changes; include both PDFs' important methods, theorem hypotheses, measurements and limitations, plus expected unresolved source conflicts.
- [x] Run meaningful exact field/context checks, native-cell accounting and bounded reference recall through the evaluation adapter.
- [x] Update SDK usage/configuration/schema docs. State automatic support versus human approval and how to load unresolved candidates.
- [x] Run complete tests with configured PostgreSQL, lint/format, type checking, all seven builds and clean-wheel local execution.

## Task 6: Full live run and final review

- [ ] Run capture → parse → chunk → embed → structured extract → evaluate → export with `.env` and both original PDFs into a fresh destination.
- [ ] Compare all native data cells and required tuples against source PDFs. Sample up to 50 supported claims per PDF by stable hash, separate from repair feedback; inspect full tuple, scope, conditions, type and evidence. Report actual counts and source ambiguities.
- [ ] Verify portable artifacts, checksums, projections, lineage, stored provider identities, credential absence and unchanged input hashes from installed wheels with network blocked.
- [ ] Pin a review diff against the captured baseline and dispatch fresh Standards and Spec reviewers using the code-review skill. Fix important findings through RED→GREEN and run the full suite.
- [ ] Rerun affected live stages/full journey if a fix changes semantics; do not claim a pre-fix audit verifies post-fix output.
- [ ] Report the verified artifacts, measured semantic results, code-review findings and any unresolved limits. No publication or human approval is inferred.
