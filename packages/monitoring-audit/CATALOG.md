# Event and metric catalog, version 1.0

Resource attributes identify service name/version and deployment environment.
Instrumentation scope is `monitoring_audit`, version `0.1.0`. Nonstandard attributes
and instruments use `uslayer.*`. Occurrence timestamps are UTC; durations use a
monotonic clock. Trace/span IDs are correlation, never authorization.

| Event | Meaning | Attributes |
|---|---|---|
| `operation.started` | Entry to observable work | component, operation, approved initial metadata |
| `operation.completed` | Successful local completion | outcome, duration_seconds, measured counts/usage, root item budget summary |
| `operation.failed` | Failure or cancellation | safe error_code, outcome, duration_seconds; no exception message/stack |
| `diagnostic.finding` | Configured local threshold exceeded | rule_name, rule_version, measurement, observed_value, threshold, severity |
| Original processing audit event name | A bounded projection of original producer evidence | event_id, purpose, counts, attempts and safe codes |
| `audit.history` | Authorized or denied read | actor/tenant context, outcome; generic history adds count/filter digest on success |

Built-in allowlists are defined by `catalog.py`; extensions require explicit host
approval through `metadata_allowlist`. Identity/context fields are typed separately.
Audit metadata is independently bounded/sanitized. Legacy origin records retain
namespace, original event ID and immutable payload digest, with source evidence
available only through the existing authorized provenance reader.

| Instrument | Kind | Unit |
|---|---|---|
| `uslayer.operations` | Counter | 1 |
| `uslayer.operation.duration` | Histogram | s |
| `uslayer.diagnostic.findings` | Counter | 1 |
| `uslayer.retries` | Counter | 1 |
| `uslayer.items` | Counter | 1 |
| `uslayer.input.size` | Histogram | By |
| `uslayer.input.characters` | Histogram | 1 |
| `uslayer.provider.input_tokens` | Histogram | token |
| `uslayer.quality.score` | Histogram | 1 |
| `uslayer.cache.hits`, `uslayer.cache.misses` | Counters | 1 |

Dimensions are selected from fixed vocabularies for component, operation, outcome,
item_kind, purpose, provider and cache_hit. Unknown/custom values are omitted.
Operation counters distinguish stage/attempt/item observations through the bounded
operation dimension; they are not a count of accepted documents or billable calls.
Prometheus applies its configured name/unit translation and counter suffixes.

The optional experimental GenAI profile pins its convention revision. It emits
`embeddings {model}` CLIENT spans and the embedding-specific duration/input-token
histograms. It is not a stable compatibility promise for future conventions.

Page/chunk `emitted` budget counts describe detail observations submitted to the
instrumentation path. They do not prove trace sampling, transport delivery or
backend retention. Metrics and audit do not depend on trace sampling. Parent/root
caps cannot be expanded by a nested monitor.
