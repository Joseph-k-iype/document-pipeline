# Monitoring, audit and extension reference

The [SDK guide](../README.md) explains installation and ownership. All examples here use SDK imports. Monitoring is best effort, metadata-only observation. Audit is immutable checkpoint evidence with explicit persistence failures. Neither path replaces the orchestrator's protected artifact capture; [knowledge products](../../knowledge-orchestrator/docs/products.md) expose the composed workflow separately.

## Local monitoring and audit

This complete example starts no exporter and needs only the core package. Event delivery is synchronous to a local callback; bodies never enter the event:

```python
from monitoring_audit import (
    AuditClient,
    AuditContext,
    AuditRecord,
    MemoryAuditSink,
    Monitor,
    MonitoringAuditConfig,
    RuleConfig,
)

context = AuditContext(tenant_id="tenant-a", actor_id="operator", run_id="run-1")
events = []
monitor = Monitor(
    MonitoringAuditConfig(
        rules=(RuleConfig(name="large-input", measurement="size_bytes", threshold=8),),
    ),
    event_handler=events.append,
)
with monitor.operation("parse.execute", component="parser", context=context) as operation:
    operation.record(count=1, size_bytes=24)
    with monitor.item("page", item_id="page-1", ordinal=0):
        pass
assert any(event["event_name"] == "diagnostic.finding" for event in events)
assert events[-1]["attributes"]["page_observed"] == 1

sink = MemoryAuditSink()
audit = AuditClient(sink, context=context)
record = AuditRecord(
    event_name="document.accepted",
    action="accept",
    target_ref="document-1",
    outcome="success",
    context=context,
)
audit.append(record)
audit.append(record)  # identical stable record is an idempotent retry
assert len(sink.records) == 1
assert monitor.health() == {"emission_failures": 0}
```

`MemoryAuditSink` is diagnostic storage with `durable=False`. `AuditClient(required=True)` rejects it on append; local inspection never satisfies required durable audit. Setting `required=False` does not make sink failures disappear: audit append still reports persistence failure. `Monitor.emit` and exporter failures, by contrast, are fail-open and increment monitoring health counters.

## Configuration and resolution

`MonitoringAuditConfig` is frozen, rejects unknown fields and is safe to construct without starting work. `from_env(**overrides)` reads `MA_<FIELD>` values as JSON when possible. `from_file(path, **overrides)` supports JSON, TOML and optional YAML, limits files to 1 MiB, and resolves explicit overrides over file over environment over defaults. Merging is at the top-level field, not a recursive patch of nested OTLP settings. No `.env` loader is implied.

| Field | Default | Meaning |
| --- | --- | --- |
| `tracing`, `metrics`, `logs` | All `True` | Enabled signals; still require providers/exporters for remote export |
| `components` | `()` | Empty means all components; otherwise operation components are filtered |
| `page_spans`, `chunk_spans` | Both `True` | Enable item detail |
| `page_span_limit`, `chunk_span_limit` | Both `1000` | Per logical root detail limit, each 0–1000000 |
| `metadata_allowlist` | `()` | Additional approved top-level event attributes; security filters still apply |
| `rules` | `()` | Local threshold diagnostics |
| `experimental_genai` | `False` | Enable pinned experimental embedding conventions |
| `service_name` | `uslayer` | OTel resource service identity |
| `service_version` | `0.1.0` | Resource version |
| `environment` | `development` | Resource deployment environment |
| `metrics_transport` | `otlp` | `otlp` or `prometheus` |
| `export_timeout_seconds` | `5.0` | Owned exporter/flush wait, positive and at most 300 seconds |
| `audit_timeout_seconds` | `5.0` | Available host configuration value; pass explicitly to the audit client/sink |
| `otlp` | Empty `OTLPConfig` | Transport settings below |

`OTLPConfig` is imported from `monitoring_audit.config`. Its fields default to `None`: `protocol`, common `endpoint`, `traces_endpoint`, `metrics_endpoint`, `logs_endpoint`, `headers_env`, `certificate_file`, `client_key_file`, `client_certificate_file`, and `compression`. Protocols are `http/protobuf` and `grpc`; compression is `gzip` or `none`. Endpoints must be HTTP(S) URLs without user credentials, query or fragment. Certificate paths are protected host settings, not telemetry. `headers_env` names an environment variable containing credentials rather than embedding credentials in files.

`RuleConfig(name, measurement, threshold, severity='warning')` uses bounded identifier names, a finite nonnegative threshold and `warning` or `error`. Rules fire only for measured finite numeric values strictly greater than the threshold. They emit `diagnostic.finding` and increment the findings metric; they do not reject work or establish semantic quality. Unknown measurements and absent values do not trigger a finding.

## Operations, items and correlation

`Monitor(config=None, tracer_provider=None, meter_provider=None, logger_provider=None, event_handler=None)` accepts explicit providers. Without injection its optional OTel adapter uses existing global providers; SDK defaults are no-op. It never replaces global providers. `operation(name, component='runtime', context=None, attributes=None)` returns a synchronous/asynchronous context manager. Names/components must match bounded identifier syntax. Nested operations inherit active context; fresh operation IDs are generated when context is omitted. Context variables isolate concurrent tasks. An explicit child context may intentionally override opaque correlation fields.

`operation.record(**measurements)` retains finite numeric fields in the operation catalog. Completion records elapsed seconds, outcome and root item counts. An exception is rethrown unchanged after recording only a safe code; text, arguments, stack traces and exception attributes are not exported. Async cancellation records `cancelled` and propagates cancellation. Use `context_callable(fn, *args, **kwargs)` when scheduling work in a custom thread executor to copy the scheduling context. `asyncio.to_thread` already copies Python context.

`monitor.item(kind, item_id=None, ordinal=None, attributes=None)` creates an observation scope. Page/chunk caps are shared by the logical root across nested work, concurrent fan-out and retries. Observed, emitted and suppressed counts appear on root completion. Suppressed detail does not stop work. A `page.observe` or `chunk.observe` duration measures the observation scope; do not present it as a parser's internal page time. Other item kinds do not use the page/chunk detail budget.

`AuditContext` has optional `tenant_id`, `actor_id`, `ingestion_id`, `run_id`, `operation_id`, `attempt_id`, `batch_id`, `item_id`, `trace_id`, `span_id`, `policy_revision`, `config_revision`, and `emitter='monitoring-audit'`. IDs must be opaque and at most 256 characters using the admitted identifier alphabet. They are correlation, not authentication. Audit validation is strict; best-effort monitoring drops legacy invalid identity fields rather than rejecting document work.

`inject_carrier(carrier=None)` injects W3C trace correlation. `with extracted_carrier(carrier):` (also async) restores it around worker execution. Only bounded `traceparent`/`tracestate` strings are accepted; no baggage or supplied request identity becomes tenant authority. Propagate correlation separately from a host-authenticated `AuditContext`.

## Actual metric catalog

`Monitor.measure(name, value, attributes=None)` accepts finite numbers. The OTel adapter emits only the following known names and rejects negative values. Unknown measurements can still appear as approved operation/event fields but create no metric instrument.

| Measurement key | OTel instrument | Kind | Unit |
| --- | --- | --- | --- |
| `operations` | `uslayer.operations` | Counter | `1` |
| `duration` | `uslayer.operation.duration` | Histogram | `s` |
| `findings` | `uslayer.diagnostic.findings` | Counter | `1` |
| `retry_count` | `uslayer.retries` | Counter | `1` |
| `count` | `uslayer.items` | Counter | `1` |
| `size_bytes` | `uslayer.input.size` | Histogram | `By` |
| `size_chars` | `uslayer.input.characters` | Histogram | `1` |
| `input_tokens` | `uslayer.provider.input_tokens` | Histogram | `{token}` |
| `quality_score` | `uslayer.quality.score` | Histogram | `1` |
| `cache_hit` | `uslayer.cache.hits` | Counter | `1` |
| `cache_miss` | `uslayer.cache.misses` | Counter | `1` |

Metric label keys are separately bounded: `operation`, `component`, `outcome`, `item_kind`, `purpose`, `provider`, and `cache_hit`. Their admitted values come from the implementation's catalog; arbitrary custom operation/component names may appear in logs/traces while their metric dimensions are omitted. Provider labels currently admit `openrouter` and `gateway`; purpose admits query/document/discovery. Tenant, actor, source, model and run IDs do not become ordinary metric labels. Instrument count is not a billing ledger.

Experimental GenAI output adds `gen_ai.client.embeddings.duration` (seconds) and `gen_ai.client.embeddings.operation.input_tokens` (tokens), with operation/provider/model attributes. It applies only to `embedding.execute`, labels its span `embeddings <model>`, and pins convention revision `0f338529c852470121fff0b100c8bac0845a79f0`. Missing input token metadata is recorded as zero by this experimental adapter; use `usage_known` to distinguish unknown usage rather than treating zero as a measured billable total.

## Event catalog and sanitization

Built-in event names are `operation.started`, `operation.completed`, `operation.failed`, and `diagnostic.finding`, catalog version `1.0`. Their common projection includes component, operation, outcome, safe error/reason codes, event/trace/span references, policy/config revisions and redaction count. Operation events additionally admit item identity/ordinal, counts, input sizes, retry/attempt/batch facts, provider/model/dimensions/purpose, reported usage/cost facts, quality/completeness/durability and page/chunk observation summaries. Finding events add rule name/version, measurement, observed value, threshold and severity. Other valid event names use a narrower provenance projection of bounded stage facts. Import `CATALOG_VERSION`, `EVENT_FIELDS`, and `fields_for_event` from `monitoring_audit.catalog` to inspect actual sets.

Every destination sanitizes metadata: defaults are 32 fields per mapping, depth 4, 128 sequence values, 1024-character strings and 8192 serialized bytes. It drops cyclic/unsupported objects, nonfinite numbers, oversized integers and sensitive keys, including text/content/prompt/completion/vector/body/password/credentials/path/filename/exception/message/URL/source. Unsafe value patterns such as URLs, paths and credential forms are dropped too. Approved nonnegative integer token measurements and constrained model identifiers receive explicit handling. `redacted_fields` reports drops; it is not an exhaustive security audit. An allowlist cannot turn off these filters. Innocently named source excerpts are still forbidden: the sanitizer is not a general PII classifier.

`JSONEventWriter(stream, ecs=False)` from `monitoring_audit.logging` is a thread-safe callable producing bounded JSON lines. `ecs=True` wraps events using ECS 8.11.0 fields for host shippers. It reapplies the built-in field catalog, so custom monitor allowlist extensions do not automatically survive that writer. The host owns stream flushing and closing. OTLP protobuf requires an OTLP input; it cannot be routed to a Logstash JSON input.

## Durable immutable audit

`AuditRecord` fields are schema version `1.0`, UUID `event_id`, event/action identifiers, optional `target_ref`/`target_type`, outcome, optional reason code, `AuditContext`, aware UTC `occurred_at`/`observed_at`, and sanitized deeply immutable attributes. Outcomes are success/failure/denied/cancelled/unknown. Preserve the original record, including both timestamps, on retry. Reusing an ID with changed content raises `AuditPersistenceError`; a correction is a new record.

`AuditClient(sink=None, context=None, required=False, timeout_seconds=5.0)` validates at the destination boundary, even for models created through unchecked Pydantic helpers. Trusted context constrains tenant, actor and policy revision when present. `append(record)` performs a synchronous checkpoint; no sink returns the validated record when optional. `await aappend(record)` runs append in a thread with a bounded wait. A timeout raises an error with unknown persistence outcome because the driver may still finish. Sync append does not impose that asynchronous caller wait.

`PostgresAuditSink(engine=None, db_url=None, tenant_id=..., authorize=None, timeout_seconds=5.0)` requires exactly one engine or URL and PostgreSQL. No embedded database substitutes. `initialize()` or `initialize_in_transaction(connection)` explicitly installs schema version 1; ordinary construction performs no DDL. Host engines/connections are never disposed by the sink. Schema, privileges, retention and backups belong to the host.

To make a business state transition and audit checkpoint atomic, stage both through the same connection:

```python
from monitoring_audit import AuditClient, AuditContext, AuditRecord, PostgresAuditSink


# The host supplies an existing PostgreSQL engine and authorization callback.
def accept_with_audit(engine, authorize, write_business_state):
    context = AuditContext(tenant_id="tenant-a", actor_id="service-a")
    sink = PostgresAuditSink(engine, tenant_id="tenant-a", authorize=authorize)
    client = AuditClient(sink, context=context, required=True)
    record = AuditRecord(
        event_name="candidate.accepted",
        action="accept",
        target_ref="candidate-1",
        outcome="success",
        context=context,
    )
    with engine.begin() as connection:
        write_business_state(connection)
        client.append_in_transaction(connection, [record])
    return record  # host transaction has now committed
```

Initialize the schema separately during deployment before calling this function. Transaction append requires an active transaction bound to exactly the sink's engine. It stages a whole immutable batch inside a savepoint, never commits, closes or retries the host transaction. A failed checkpoint must propagate out of the host transaction if business acceptance requires audit. Catching it and committing business state would be the host's decision to abandon that atomic acceptance rule. PostgreSQL statement/lock timeouts are transaction-local, respect stricter host values, and are restored after successful staging. Pool acquisition, network connect and commit waits still need host limits.

`history(context=..., limit=100, cursor=None, event_name=None, run_id=None, target_ref=None, outcome=None, after=None, before=None)` returns `{'records': [...], 'cursor': ...}`. Limits are 1–1000; timestamps must be aware, `after` is inclusive and `before` exclusive. The required authorizer receives `(tenant_id, 'audit.history', actor_id)` and must return exactly `True`. Cursors bind tenant and all filters; preserve them across pages. Successful reads atomically record an access checkpoint before returning; denied reads are audited too. Keyset pages are ordered by occurrence time/event UUID, not a frozen export snapshot.

## Exporter startup and ownership

Install `otel` for injected/local OTel providers, `otlp-http` or `otlp-grpc` for the selected transport, `prometheus` for scrape export, `postgres` for audit, and `yaml` for configuration files. `from monitoring_audit.telemetry import bootstrap` explicitly starts owned standard providers, batch processors and metric readers. It returns `TelemetryRuntime` with `.monitor`, `.flush(timeout_seconds=None)`, `.shutdown(timeout_seconds=None)` and a context manager. `Monitor.flush`/`shutdown` are no-ops for host-owned providers; flush the owner instead.

For a local exporter smoke check without a Collector or network traffic, install the `otel` extra and use an explicit console exporter. The stream below contains span metadata only:

```python
from io import StringIO
from opentelemetry.sdk.trace.export import ConsoleSpanExporter
from monitoring_audit import MonitoringAuditConfig
from monitoring_audit.telemetry import bootstrap

stream = StringIO()
config = MonitoringAuditConfig(metrics=False, logs=False)
with bootstrap(config, traces_exporter=ConsoleSpanExporter(out=stream)) as telemetry:
    with telemetry.monitor.operation("parse.execute", component="parser"):
        pass
    assert telemetry.flush(timeout_seconds=2)
assert "parse.execute" in stream.getvalue()
```

`bootstrap` accepts config and overrides for protocol, common endpoint, headers, TLS files, compression, sampler, Prometheus mode/registry and injected per-signal exporters. Common HTTP endpoints receive `/v1/<signal>`; signal endpoints are complete. Signal endpoint config/environment takes precedence over the common base. Explicit protocol wins over signal/common environment protocols; exporters process remaining standard `OTEL_*` options. `OTEL_SDK_DISABLED=true` disables all three signals. Bootstrap configuration errors propagate; runtime emission failures remain fail-open. No automatic HTTP listener starts. For Prometheus the host must serve the supplied registry and choose a suitable process model.

Owned runtime flush/shutdown bound the caller wait and return a Boolean. They do not certify remote backend persistence. Repeated shutdown observes the same shutdown attempt; a blocked underlying exporter may outlive the bounded wait. Directly injected providers, streams, database engines and network listeners remain host-owned. Collector examples and backend routing live in [deployment](../deployment/README.md).

## Provider governance extensions and troubleshooting

`monitoring_audit.attempts` provides `AttemptObserver`, `attempt_scope`, `provider_attempt`, `capture_payload`, `capture_observation`, `bound_timeout`, and `AttemptHookError`. A custom observer implements async `before_attempt(info) -> nonempty str`, `after_attempt(attempt_id, response=None, error=None)`, and `capture(attempt_id, kind, payload)`; optional `remaining_seconds()` bounds provider waits. Put metadata only in `info`. Protected request/response/tool bodies go only to the supplied capture observer, never monitoring events. Scope each actual retry separately. Hook failures propagate as nonretryable admission/capture failures rather than becoming provider retry errors. Timeout/cancellation summaries explicitly leave remote outcome unknown. The observer is context-local, not process-global.

`integration.provenance_records` projects newly observed producer events into stable audit records without rewriting legacy evidence; `observe_items` records observation scopes, not hidden processing time. Custom audit sinks implement `durable`, `append(records)`, and `append_in_transaction(connection, records)` and must preserve immutable identity and atomicity themselves.

For absent telemetry, inspect enabled signals, explicit bootstrap, installed transport extras, provider ownership and collector routing. For missing fields, compare catalog/allowlist and sanitization rules. For missing custom metric labels, inspect the bounded value catalog. For missing page detail, check root suppression counts. `monitor.health()` reports source emission failures, not Collector queue drops or backend persistence; inspect deployment self-metrics separately. Required audit failures need checkpoint recovery and stable record retry, never fallback to a log event. Verification commands and PostgreSQL service requirements are in the [SDK guide](../README.md#postgresql-checkpoint-scaling).
