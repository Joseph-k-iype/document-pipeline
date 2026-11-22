# Full SHACL Core implementation review

The approved design is `2026-11-22-full-shacl-design.md`. Review used the captured pre-feature SDK baseline on `codex/entity-architecture` at HEAD `214f738fcd90875d8deeeda4f6793088129ef9f3`; unrelated existing edits and application deletions were excluded. Fresh parallel reviewers assessed Standards and Spec independently. Fixes were verified through public SDK regressions rather than a second review of the same fix.

## Standards

Two documented-contract findings were reproduced and fixed:

1. Canonical/domain bindings matched only an IRI suffix. A valid extraction using `urn:unrelated:person` and `urn:unrelated:works-at` incorrectly acquired the canonical person/employer bindings. Projection now matches complete canonical IRIs. `test_domain_bindings_never_match_a_foreign_iri_suffix` was observed RED then GREEN.
2. `ResolvedProductSchema` silently discarded unknown fields despite the shared forbidden-extra contract. It now rejects them. `test_resolved_public_contract_rejects_unknown_fields` was observed RED then GREEN.

One nonblocking heuristic remains deferred: possible duplicated code in the six-artifact schema inventory shared by export and verification. There is no demonstrated functional drift; current receipt/artifact reconstruction tests cover both paths.

## Spec

Three partial/incorrect requirements were reproduced and fixed:

1. Exact canonical scope excluded definitions of explicitly bound domain classes. Applicable bound definitions now enter actual generation/assessment/repair/coverage context within the same bounded budget, without widening output class eligibility. `test_exact_scope_keeps_explicit_bound_domain_definitions_in_requests` was observed RED then GREEN.
2. Equivalent RDF with reordered triples was rejected by text comparison. Verification now compares RDF graph meaning while retaining exact literal lexical forms. `test_equivalent_rdf_serialization_is_verified_by_graph_meaning` was observed RED then GREEN.
3. The mapping sidecar lacked original and interpreted vocabulary identities. Entity/claim rows now retain both complete canonical and bound kind/predicate IRIs, and verification reconstructs those fields. The qualified RDF public regression was observed RED then GREEN.

No scope-creep finding. All three actionable Spec findings are addressed; counts remain separate from Standards.

## Additional release regressions

The broad suite exposed two failures of the existing explicit source-review API: it copied a schema receipt after changing the effective graph. Reviewed products now validate a separate derived graph in `review-schema/` linked by `review_schema_validation`, while preserving original source acknowledgements, raw outputs and processing schema artifacts. Existing review tests were observed RED then GREEN and explicitly assert unchanged source receipts.

Literal fidelity checks exposed RDFLib coercing typed integer `01` into `1` during schema loading and graph comparison. Native RDF parsing now preserves lexical forms, source-scopes blank nodes before graph merging, and uses RDF 1.1 identity for plain versus explicit `xsd:string`. Full Core remains delegated to pySHACL; this is term handling, not a handwritten constraint evaluator. Public lexical, string-identity and rehashed non-equal-term regressions were observed RED then GREEN. The W3C fixture oracle normalizes only equivalent RDF 1.1 string representation, not numeric lexical forms.

## Rulings

- Execute inline on the existing dirty branch using captured file baselines, rather than committing or relocating user edits. Cost: isolation relies on change ownership/baselines rather than a fresh worktree.
- Treat explicit design approval and “implement it” as execution authorization, without another plan/seam approval checkpoint. Cost: detailed implementation choices are assessed through tests and final review rather than another interview.
- Use the public API seams specified in the approved design for TDD. Cost: internal helper structure is not independently locked down by implementation-coupled tests.
- Treat the reviewer's P3 forbidden-extra finding as an important public-contract breach and fix it in the single corrective pass. Cost: undeclared fields now produce the error the SDK contract promises.
- Revalidate manually amended views separately, preserving actual original processing acknowledgements. Cost: additional derived schema artifacts and validation work.
- Preserve numeric lexical forms and canonical RDF 1.1 string identity. Cost: additional native parsing/term handling; no inferred source facts or numeric coercion.
- Use noneditable built wheels in the temporary verification environment after macOS repeatedly hid editable `.pth` files. Cost: development-environment reinstall time; source tests still run against the checkout through explicit package paths.

## Deferred minors

- Possible duplicated six-file schema artifact inventory in export and verification.

## Verification

Final source suite: **1,002 passed, 11 skipped in 225.42 seconds**, with the disposable PostgreSQL database configured. This includes 29 pinned upstream W3C Core fixtures and the public review regressions. Ruff lint/format passed (376 Python files), mypy passed (187 source files), and all seven packages built both wheels and source distributions. A fresh wheel-only consumer ran the copied example with networking blocked and credentials removed, then verified the relocated 29-artifact bundle after deleting the original example and inputs. Historical verification also passed before installing optional RDF engines. The verified bundle, complete logs and baseline are preserved outside the checkout at `../us-layer-shacl-verification-20261122-212151/`. Only disposable verification environments, caches and builds were removed from the SDK checkout. The offline example demonstrates full-engine conformance and portable seven-SDK composition; it does not establish semantic accuracy or publication approval. No credentialed model calls were made for this change.
