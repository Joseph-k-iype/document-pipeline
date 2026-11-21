# ADR 0010: Independent monitoring and transactional audit

Date: 2026-11-21. Status: accepted for the approved implementation.

## Context

The parser/chunk/embedding SDKs and runtime need configurable correlated monitoring
without binding processing to Prometheus, Grafana or Elastic. Existing provenance
and acceptance transactions already carry important evidence and must remain valid.

## Decision

Use an independent Pydantic-only monitoring-audit core, with optional official OTel
providers/exporters and explicit owned bootstrap. Applications can inject existing
providers. All destinations receive metadata only; bounded low-cardinality metric
projections are distinct from item trace/audit references.

Keep domain provenance models and existing storage intact. Extract their generic
metadata validator under a compatibility profile. Project newly observed origin
events into neutral immutable records in the same transaction as existing state.
Separate audit commitment from sampled/best-effort observability delivery.

Preserve existing required-audit policy. Authorize ordinary audit history reads and
record denied/successful access. This deliberately tightens the legacy history API.
Incoming trace context is never identity authority. Unknown outcomes and hidden
execution timing remain unknown. Default item tracing has explicit configurable caps.

## Alternatives and consequences

A chunk-dependent wrapper would keep unrelated monitoring coupled to chunking.
Moving every provenance model would risk schema/import cycles and historical bytes.
Independent canonical dual writes could split acceptance. Those approaches were
rejected in favor of neutral contracts plus transactional adapters.

Operators own retention, access roles, availability/backups and backend routing.
Canonical digests establish idempotency/conflict detection, not resistance to a
privileged administrator rewriting storage. Cryptographic/WORM guarantees require
separate key, anchor and retention design and are deferred.
