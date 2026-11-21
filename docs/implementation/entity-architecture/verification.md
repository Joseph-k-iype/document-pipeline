# Architecture verification

Baseline `aaa2ba2` captures the prior source. New checks and red/green outcomes
are appended per ticket; prior SDK verification logs are historical evidence.

## ARCH-01 — shared metadata convergence

Merged `90b7ddc` from `codex/arch-01` with integration merge `5b6ebcd`.
[Ticket evidence](ARCH-01.md) records vertical red/green development and checks.

Integration verification: `.venv/bin/python /tmp/entity-arch-test.py packages/entity-extract/tests -q`
— **83 passed, 6 skipped**, 5 pre-existing SWIG deprecation warnings, 3.52s.
The helper supplies configured PostgreSQL privately. Skips are graph integration
cases requiring explicit graph test configuration. No unrelated untracked files
were staged. ARCH-01 is closed; ARCH-02 and ARCH-05 still await ARCH-04.

