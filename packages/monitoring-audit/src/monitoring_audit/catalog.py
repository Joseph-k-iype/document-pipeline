"""Versioned emission catalog; operational extensions need explicit host allowlisting."""

CATALOG_VERSION = "1.0"

CORRELATION_FIELDS = frozenset(
    {
        "component",
        "operation",
        "event_id",
        "trace_id",
        "span_id",
        "outcome",
        "error_code",
        "reason_code",
        "policy_revision",
        "config_digest",
        "redacted_fields",
    }
)
OPERATION_FIELDS = CORRELATION_FIELDS | frozenset(
    {
        "duration_seconds",
        "item_kind",
        "item_id",
        "ordinal",
        "count",
        "size_bytes",
        "size_chars",
        "retry_count",
        "attempt",
        "batch_id",
        "batch_size",
        "cache_hit",
        "cache_miss",
        "provider",
        "model",
        "dimensions",
        "purpose",
        "input_tokens",
        "usage_known",
        "cost_known",
        "reported_cost",
        "quality_score",
        "completeness",
        "durability",
        "page_observed",
        "page_emitted",
        "page_suppressed",
        "chunk_observed",
        "chunk_emitted",
        "chunk_suppressed",
        "source_ref",
        "artifact_ref",
        "generation_ref",
        "suppressed",
        "remote_outcome",
    }
)
FINDING_FIELDS = CORRELATION_FIELDS | frozenset(
    {
        "rule_name",
        "rule_version",
        "measurement",
        "observed_value",
        "threshold",
        "severity",
    }
)
EVENT_FIELDS = {
    "operation.started": OPERATION_FIELDS,
    "operation.completed": OPERATION_FIELDS,
    "operation.failed": OPERATION_FIELDS,
    "diagnostic.finding": FINDING_FIELDS,
}
# Historical processing events project references and bounded stage facts only.
PROVENANCE_EVENT_FIELDS = CORRELATION_FIELDS | frozenset(
    {
        "count",
        "size_bytes",
        "size_chars",
        "attempt",
        "batch_size",
        "purpose",
        "provider",
        "model",
        "dimensions",
        "completeness",
        "durability",
        "remote_outcome",
    }
)


def fields_for_event(name):
    return EVENT_FIELDS.get(name, PROVENANCE_EVENT_FIELDS)
