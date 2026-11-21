# Repository-local issue tracker

Authorized by the user on 2026-11-21 in the entity SDK architecture implementation chat.

The tracker is `docs/implementation/entity-architecture/tickets.md`; its originating
specification is `docs/implementation/entity-architecture/spec.md`. Tickets form a
dependency graph. Ready tickets have all dependencies completed. A ticket closes
only after its implementation is merged into `codex/entity-architecture` and its
acceptance checks have recorded passing evidence in `verification.md`.

Each implementation uses an isolated worktree and ticket branch based on the
integration branch, runs the TDD skill at the public seams approved in the
architecture report/spec, merges the current integration tip, and commits its work.
A merger integrates completed ticket branches. Review compares against baseline
`aaa2ba2`, the existing SDK/runtime snapshot. No remote tracker or PR is configured.
