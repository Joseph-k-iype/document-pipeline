# ADR 0003 — Adaptive parsing and reusable structure previews

Accepted, 2026-11-20.

Parsing produces an ontology-neutral immutable CIR. Chunking, extraction windows and embeddings are separate versioned stages. The studio queries backend capabilities and JSON schemas; it does not maintain an independent engine/strategy list. Preview activation requires the same parse and base chunk generation, preventing stale proposals from overwriting newer drafts.

Configured structured engines precede native fallbacks in the reference priority. Sampling, hard capability checks, bounded escalation and actual output evidence validation constrain automatic and agent-assisted choices. Keep each parser generation intact; no unverified cross-engine text concatenation.

Remote bridges use explicit wire format/version configuration. The SDK-owned `kdocs-cir-v1` format is not a vendor API compatibility claim. Heavy models are provisioned by the operator, never fetched during offline core initialization. Engine integration tests require those deployments; normalizer tests alone do not establish model quality.
