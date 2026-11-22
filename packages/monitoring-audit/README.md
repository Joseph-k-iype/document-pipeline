# monitoring-audit

An independent Python 3.11+ SDK for metadata-only monitoring and transactional audit.
Core installation requires only Pydantic. OpenTelemetry, exporters, SQLAlchemy and
YAML are optional. Imports and ordinary construction start no network connections,
HTTP listeners, exporter workers or schema migrations.

```sh
python -m pip install monitoring-audit
# Select only the adapters you use:
python -m pip install 'monitoring-audit[otlp-http,prometheus,postgres,yaml]'
```

The [API and measurement reference](docs/api.md) lists defaults, exported metrics, event fields and extension hooks. [Collector deployment assets](deployment/README.md) belong to this SDK. For a composed knowledge product, see the orchestrator's [product guide](../knowledge-orchestrator/docs/products.md).

## Native instrumentation

```python
from chunk_embed import ChunkingClient
from monitoring_audit import Monitor, MonitoringAuditConfig, RuleConfig

monitor = Monitor(
    MonitoringAuditConfig(
        page_span_limit=1000,
        chunk_span_limit=1000,
        rules=(RuleConfig(name="slow-stage", measurement="duration_seconds", threshold=2),),
    )
)
result = ChunkingClient(monitor=monitor).chunk("Public synthetic example.")
```

`ParserClient`, `EmbeddingClient`, `ChunkEmbeddingPipeline`, `DocumentPipeline`,
and the extraction, orchestration, source, and evaluation clients accept `monitor=`. Nested stages
inherit the active monitor without mutating injected clients. Monitoring settings
never enter content fingerprints, embedding representations or cache identities.

Use `with monitor.operation('custom.stage', component='runtime', context=...)` or
`async with ...` for custom work. Call `operation.record(count=..., size_bytes=...)`
for measured numeric facts. Use `monitor.item('page', item_id=..., ordinal=...)` for
item observations. Page/chunk detail is on by default and capped per logical root,
including retries and concurrent fan-out. The root completion records observed,
emitted and suppressed counts. Item spans named `.observe` measure observation,
not hidden parser execution. An opaque parser's missing page timing stays unknown.

## OpenTelemetry ownership and export

```python
from monitoring_audit import MonitoringAuditConfig
from monitoring_audit.telemetry import bootstrap

config = MonitoringAuditConfig.from_file("monitoring.json")
with bootstrap(config) as telemetry:
    with telemetry.monitor.operation("custom.stage", component="runtime"):
        pass
    telemetry.flush(timeout_seconds=2)
```

Example `monitoring.json`:

```json
{
  "service_name": "document-worker",
  "tracing": true,
  "metrics": true,
  "logs": true,
  "otlp": {
    "protocol": "http/protobuf",
    "endpoint": "http://localhost:4318",
    "headers_env": "OTEL_AUTH_HEADERS"
  },
  "page_span_limit": 1000,
  "chunk_span_limit": 1000
}
```

Explicit bootstrap starts standard SDK batch processors and metric readers. It
owns the providers it creates and never replaces process-global providers. Direct
`Monitor(tracer_provider=..., meter_provider=..., logger_provider=...)` uses host
providers; its flush/shutdown do not manage those resources. Without injections,
the optional adapter uses existing global providers, which default to no-op.

Configuration resolution is explicit overrides > JSON/TOML/YAML file > `MA_*`
environment > defaults. `MA_TRACING=false`, `MA_PAGE_SPAN_LIMIT=100` and JSON-valued
`MA_RULES` are examples. Ordinary `MonitoringAuditConfig()` and `Monitor()` construction uses explicit values and defaults; it does not implicitly load a configuration file or environment settings. Call `from_env` or `from_file` deliberately.

Official exporters handle applicable `OTEL_*` TLS, authentication, endpoint,
compression and timeout settings. Per-signal endpoint/protocol settings take
precedence over common settings. Explicit bootstrap settings override defaults;
`otlp.traces_endpoint`, `metrics_endpoint` and `logs_endpoint` are complete URLs,
whereas the common HTTP endpoint receives `/v1/traces`, `/v1/metrics` or `/v1/logs`.
Credentials belong in environment/secret management, not config files. The default
owned trace sampler follows standard `OTEL_TRACES_SAMPLER` configuration.

For Prometheus, set `metrics_transport='prometheus'` or pass `prometheus=True` to
bootstrap and supply a `prometheus_client.CollectorRegistry`. The host registers
that registry on its HTTP endpoint; the SDK never starts a listener. Prometheus
scrape export has the upstream Python exporter's process-model limitations; use
a Collector or per-worker endpoints instead of sharing an in-process registry
across independent worker processes.

See [deployment](deployment/README.md) for Collector configurations covering
Prometheus, Grafana Loki/Tempo and Elastic OTLP ingestion. `JSONEventWriter(stream,
ecs=True)` produces JSON lines for host-managed Logstash shippers. OTLP protobuf
must not be sent to a Logstash JSON input. Backend routing is deployment config.

## Durable audit

```python
from monitoring_audit import AuditClient, AuditContext, AuditRecord, PostgresAuditSink

# db_engine and authorize are trusted application-owned dependencies.
sink = PostgresAuditSink(db_engine, tenant_id="tenant-a", authorize=authorize)
sink.initialize()  # Explicit deployment migration; never done by construction.
context = AuditContext(tenant_id="tenant-a", actor_id="service-a")
client = AuditClient(sink, context=context, required=True)
record = AuditRecord(
    event_name="release.accepted",
    action="accept",
    outcome="success",
    context=context,
    target_ref="release-1",
)
client.append(record)  # Returns only after the standalone transaction commits.

with db_engine.begin() as connection:
    # Write application state through this same connection.
    client.append_in_transaction(connection, [record])
    # Only the host's successful transaction exit establishes commitment.
```

Identical stable event IDs are retry-safe; changed payloads under the same ID fail
atomically. Preserve the record (including timestamps) when retrying. Corrections
are new records. Required audit rejects missing/non-durable sinks and never falls
back to sampled telemetry. `MemoryAuditSink` is for local inspection only. Relational audit persistence
requires PostgreSQL, including all persistence tests; no embedded database fallback
is supported. Tests use isolated schemas in an explicitly configured disposable database.

`aappend` bounds the caller's wait; timeout explicitly leaves persistence outcome
unknown because an in-flight driver/thread may still complete. PostgreSQL uses
transaction-local statement/lock timeouts and preserves stricter host settings.
Hosts must also bound pool acquisition, connection and commit behavior. A timeout
following external disclosure does not prove that the provider stopped processing.

History requires a trusted `(tenant_id, 'audit.history', actor_id) -> bool`
authorizer. It is tenant-bound, filtered and keyset-paginated; cursor scope binds
tenant/filters. Successful and denied reads are themselves audited. Ordinary pages
are not a frozen export snapshot. Keep retention, backup, legal holds and writer/
reader/retention-administrator privileges in deployment policy.

The chunk SDK's PostgreSQL provenance sink projects newly observed producer events to `ma_audit_events` in the same transaction as its existing provenance/state. Replayed checkpoints preserve original attribution;
imported historical events remain references. Wider legacy IDs become deterministic
opaque references in the neutral projection. Authorization for a provenance adapter's history API is defined by that owning SDK; the neutral sink's `history` contract is described below.

## Privacy, context and delivery limits

Events contain opaque references, counts, decisions, safe codes and measured usage.
Source text, prompts, vectors, raw request/response bodies, credentials and arbitrary
exception messages are excluded. Metadata defaults: 32 fields, depth 4, 128 sequence
entries, 1024-character strings and 8 KiB extension payloads. Built-in events use
versioned allowlists; host extensions require `metadata_allowlist`. Security filters
cannot be disabled by an allowlist. These guards are not a general PII classifier;
hosts must supply approved metadata, not source excerpts under innocent labels.

Metric dimensions are independently allowlisted and bounded. IDs stay in authorized
traces/audit, not metric labels. Token usage is provider-reported or unknown; no
local tokenizer runs. The experimental GenAI profile pins revision
`0f338529c852470121fff0b100c8bac0845a79f0`; its conventions remain Development.

`inject_carrier`, `extracted_carrier` and `context_callable` preserve correlation
across queues, processes and custom executors. Only W3C traceparent/tracestate are
propagated. Baggage/request labels never establish tenant/actor authority. Existing
parser subprocess and Temporal activity paths carry trace context without adding
telemetry I/O to deterministic workflows or weakening parser network isolation.

Monitoring export is best effort. Standard bounded SDK/Collector queues may drop
telemetry under pressure; flush does not certify backend persistence. Inspect
`monitor.health()` for source emission failures and Collector self-metrics for
queue/send losses. Required audit is a separate transactional path.

## PostgreSQL checkpoint scaling

Immutable records are checked and inserted in bounded, consistently ordered PostgreSQL batches. Identical retries do not rewrite existing rows. Batches preserve all-or-nothing conflict rejection inside the caller's transaction; a rolled-back checkpoint is never established as committed by a process-local cursor. The shared immutable acceptance seam is also available to the chunk SDK's provenance adapter.

From the repository root, run `python -m pytest -c pyproject.toml packages/monitoring-audit/tests`. From this package directory, use `python -m pytest -c ../../pyproject.toml tests`. PostgreSQL tests require `KDOCS_TEST_POSTGRES_URL` pointing to a disposable PostgreSQL database whose test role can create schemas. Tests create and clean isolated schemas; absent explicit service configuration they skip. The environment variable retains its existing SDK test-harness name. Inspect skips before claiming database coverage.
