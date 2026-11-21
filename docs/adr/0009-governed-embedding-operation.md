# ADR 0009: Public governed embedding operations and explicit outcomes

Accepted, 2026-11-20. Extends ADR 0008.

## Context

The SDK returned vectors and provenance together, but its runtime adapter discarded
that relationship into embedding-specific context variables and `last_*` result
properties. Runtime callers also composed SDK policy and accessed private dimension
synchronization. This made correct source association and current authorization
depend on caller ordering. The user selected this architecture improvement and
approved a public SDK contract with compatibility preserved.

## Decision

A bound `EmbeddingOperation` captures ordered inputs, query/document purpose,
execution context, resolved SDK/host policy and sink. Execution returns the existing
rich `EmbeddingResult`; the runtime returns an explicit outcome including the
actual accepted receipt. SDK policy resolution and atomic dimension pinning are
public SDK responsibilities. Explicitly configured SDK denial remains a floor;
omitted SDK policy may receive explicit host consent.

Reuse authorization is live, not a transferable permit. The host verifies tenant,
input/producer identity, artifact checksums and the vector contract. SDK reuse
audit retains original producer evidence and records the current consumer and
ordered source links without inventing another external attempt. The runtime
returns the CAS winner's vectors and producer proof, even when another operation
won acceptance; losing external attempts remain in their original audit runs.

Artifact reads, claim fencing and runtime acceptance remain host-owned, with
acceptance, lineage and audit in the existing ledger transaction. SDK vector cache,
accepted runtime batch and release receipt remain distinct. Legacy vector DTOs,
embedding methods and combined providers remain supported. The legacy retry
admission context variable remains for completion/combined-provider HTTP retries;
embedding input and result transport is explicit.

## Alternatives and consequences

A one-shot request with host lookup/acceptance callbacks would centralize more
sequencing but tie the SDK interface to runtime storage semantics. A mutable SDK
session would expose audit ordering to callers. A bound operation gives hosts
explicit current checks while keeping provider execution and SDK policy in one
implementation. Host acceptance must still recheck current permissions.

This adds a supported SDK concept but no scheduler, publication behavior or model
fallback. It does not claim that a receipt label proves an input/vector association
or that a reported model string establishes an immutable revision. Historical
provenance gaps stay explicit. General provenance composition and batch scheduling
are separate architecture candidates.
