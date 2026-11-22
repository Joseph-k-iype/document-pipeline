# Structured SDK implementation review

Review scope: approved structured-knowledge design and implementation plan, against the captured pre-implementation SDK baseline on `codex/entity-architecture`. Existing user changes remain uncommitted. The final diff/path list and detailed original reports are retained with the implementation ledger. The two Matt Pocock axes ran independently in fresh contexts; a later complete-source review included the newly added source-recovery and identity modules. Fixes were verified with failing public SDK regressions, then passing focused tests; they were not declared correct by a second review of the same fix.

## Standards

The final release review found **two documented-contract breaches**, both corrected: coordinated passive processing inherited the wrong input and scheduled modality, and competing first-person declarations with intervening adverbs were missed. A further diagnostic defect counted all seed candidates as numbered statements; corrected to count only actual numbered statements.

Two nonblocking heuristics remain deferred: possible duplicated budgeted span insertion in `structured/source.py`, and possible shotgun surgery in first-person endpoint checks split between assembly and durable validation. These are maintainability suggestions, not known incorrect release behavior. The earlier review's citation-aware sentence segmentation, complete section-assumption prefix and clause-local future modality findings were also corrected with regressions.

## Spec

The final release review found **six incorrect or incomplete requirements**, all corrected: unknown table headers fabricated model identities; native numeric columns before the subject column were omitted; configured conflicts in additional numeric columns and single-word parameters were supported; forged candidate history/report status survived persistence; endpoint substrings passed the wrong entity; and structured incomplete provider responses could report semantic success under `allow_partial`.

Table cells now retain explicit roles or unresolved accounting, every numeric value column is checked within its role/scope, history hashes/links/rounds/terminal fields are enforced, endpoint matching defaults to exact normalized identity, and incomplete structured responses fail. Explicit `contains` reference matching is available only when the annotation intentionally specifies a word criterion. The earlier review's theorem-hypothesis bypass and unsupported symbolic interpretations are guarded by canonical native statements and conservative formal abstention.

No separate scope-creep finding. Source-pattern admission subsequently addresses the confirmed live-PDF semantic errors: model agreement cannot override an unbound owner, predicate, modality, conditions or experiment scope. Exact native tables, explicit prose facts and complete native theorem statements remain eligible; unresolved interpretations retain their evidence and history.

Final-release totals: Standards—2 documented breaches and 1 correctness diagnostic fixed, 2 heuristics deferred. Spec—6 findings fixed. Actual live PDF acceptance is a separate, bounded semantic audit; reference coverage is not a global precision score.

## Rulings

1. Preserve the existing dirty task branch and compare against a captured baseline, rather than relocating or committing the user's work. Cost: isolation relies on baseline/change ownership rather than a fresh worktree.
2. Continue the approved design without an additional approval checkpoint. Cost: implementation details are settled by the approved plan rather than repeated review.
3. Preserve historical source-report protocols; the recommended environment profile explicitly selects structured extraction. Cost: two supported historical protocols remain to maintain.
4. Retain completed diagnostic live runs and their captures; only a fresh run verifies the corrected SDK. Cost: extra local storage and paid diagnostic execution.
5. Leave uncertain symbolic/formal interpretations unresolved rather than treating model agreement as proof. Cost: reduced automatic recall and a need for domain review.
6. Label repeated PDF audits regression/rerun audits, not held-out accuracy. Cost: unseen-document error rates remain unmeasured.
7. Review the later complete implementation once its source-recovery/identity modules were substantial. Cost: additional review compute, without paid provider calls.

## Deferred minors

- Possible duplicated budgeted span insertion in `structured/source.py`.
- Possible shotgun surgery in first-person checks across assembly and validation.
