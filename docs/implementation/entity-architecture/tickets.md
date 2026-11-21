# Local architecture ticket graph

Closure: implementation merged and acceptance evidence in `verification.md`.
Spec: [spec.md](spec.md). Integration: `codex/entity-architecture`.

| Ticket | Requirement | Blocks on | Status | Evidence |
|---|---|---|---|---|
| ARCH-01 | A1 shared metadata convergence | — | closed | [ARCH-01](ARCH-01.md); merge `5b6ebcd` |
| ARCH-02 | A2 bounded resumable execution | ARCH-01, ARCH-04 | closed | [ARCH-02](ARCH-02.md); merge `0501455` |
| ARCH-03 | A3 rich accepted runtime outcomes | — | closed | [ARCH-03](ARCH-03.md); merge `f09f9e4` |
| ARCH-04 | A4 indexed metadata and atomic acceptance | — | closed | [ARCH-04](ARCH-04.md); merge `f0878ed` |
| ARCH-05 | A5 durable graph materialization | ARCH-01, ARCH-04 | closed | [ARCH-05](ARCH-05.md); merge `d488dc6` |
| ARCH-06 | A6 dependency-scoped reprocessing | ARCH-02, ARCH-03 | closed | [ARCH-06](ARCH-06.md); merge `00363fc` |
| ARCH-07 | A7 semantic qualification | ARCH-03 | closed | [ARCH-07](ARCH-07.md); merge `4db47e7` |
| ARCH-08 | A8 portable downstream projections | ARCH-01, ARCH-03 | closed | [ARCH-08](ARCH-08.md); merge `3a5db55` |
| ARCH-09 | schemas, docs, full verification and review fixes | ARCH-01–08 | closed | [ARCH-09](ARCH-09.md); final code merge `0a85795` |

Implementation seams and acceptance scenarios are A1–A8 in the spec. Each ticket
must implement its entire corresponding requirement; tests use those public seams.
ARCH-09 closes only after both standards and spec review findings are resolved.
