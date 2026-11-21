# Monitoring and audit SDK research

Research date: 2026-11-21. Primary-source review plus repository inspection; design
recommendations below are project decisions, not claims of compliance certification.

## Findings and resulting decisions

1. Libraries instrument against the OpenTelemetry API; host applications own SDK
providers/exporters. Inject providers and keep explicit bootstrap separate. Never
replace global providers or manage injected resources.
[Library guidance](https://opentelemetry.io/docs/concepts/instrumentation/libraries/),
[client principles](https://opentelemetry.io/docs/specs/otel/library-guidelines/).

2. Logs support timestamp, observed timestamp, scope/resource and trace correlation.
Audit must work without a sampled trace; it cannot consist only of span events.
[Logs data model](https://opentelemetry.io/docs/specs/otel/logs/data-model/),
[logs SDK](https://opentelemetry.io/docs/specs/otel/logs/sdk/).

3. OTLP acknowledgement is hop-local. Retries can duplicate events, and queues,
retry limits, process failure or disk exhaustion can lose telemetry. Keep canonical
audit acceptance transactional and independent of the observability mirror.
[OTLP specification](https://opentelemetry.io/docs/specs/otlp/),
[Collector resiliency](https://opentelemetry.io/docs/collector/resiliency/).

4. Current GenAI conventions moved to the official GenAI semantic-conventions
repository. Embedding conventions remain Development. Pin experimental revision
`0f338529c852470121fff0b100c8bac0845a79f0`: CLIENT embeddings span,
`gen_ai.operation.name`, `gen_ai.provider.name`, requested/reported model and known
usage; embedding-specific duration and token histograms. Do not apply the generic
GenAI operation-duration metric to embeddings.
[Pinned convention](https://github.com/open-telemetry/semantic-conventions-genai/blob/0f338529c852470121fff0b100c8bac0845a79f0/docs/gen-ai/client-embeddings.md).

5. ContextVars support asynchronous isolation; custom executor/thread/process
handoffs need explicit transfer. Trace context and baggage are correlation, not
identity authority. Propagate traceparent/tracestate only across SDK handoffs.
[Python propagation](https://opentelemetry.io/docs/languages/python/propagation/),
[W3C Trace Context](https://www.w3.org/TR/trace-context/),
[baggage security](https://opentelemetry.io/docs/concepts/signals/baggage/).

6. Metrics need bounded dimensions, reusable instruments and aggregation. IDs,
filenames, exception text and arbitrary tenant values are not default labels.
Do not promise a Python cardinality-limit option merely because it exists in the
language-independent specification; verify the concrete exporter/provider API.
[Metrics SDK](https://opentelemetry.io/docs/specs/otel/metrics/sdk/),
[Python Views](https://opentelemetry-python.readthedocs.io/en/latest/sdk/metrics.view.html).

7. Prometheus supports OTLP HTTP ingestion and scrape-based integration. The official
Python Prometheus reader avoids a separate metrics implementation. Grafana queries
Prometheus/Mimir, Loki and Tempo; Logstash is a processing pipeline, not a universal
OTLP endpoint. JSON input and Elastic OTLP ingestion are distinct integrations.
[Prometheus OTLP](https://prometheus.io/docs/guides/opentelemetry/),
[Python exporter](https://opentelemetry-python.readthedocs.io/en/latest/exporter/prometheus/prometheus.html),
[Grafana ingestion](https://grafana.com/docs/opentelemetry/ingest/),
[Logstash HTTP input](https://www.elastic.co/docs/reference/logstash/plugins/plugins-inputs-http),
[Elastic OTLP receiver](https://www.elastic.co/docs/reference/integrations/otlp_input_otel).

8. Collect minimal data and filter before export. Hashing predictable identifiers
is not anonymization. Metadata denylist checks do not replace host data policy or
DLP. Keep source artifacts protected and independent of logging destinations.
[OTel sensitive data](https://opentelemetry.io/docs/security/handling-sensitive-data/).

9. Audit, transaction, operational and security logs serve different purposes.
Record attributable action/outcome, restrict and audit log access, sanitize data,
and test capacity/network/storage failures. Retention and failure actions are
organization-defined; fail closed only for explicitly required protected actions.
[OWASP Logging](https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html),
[NIST SP 800-53 Rev. 5, AU controls](https://csrc.nist.gov/pubs/sp/800/53/r5/upd1/final),
[NIST SP 800-92 final](https://csrc.nist.gov/pubs/sp/800/92/final).
SP 800-92 Rev. 1 was identified as draft; it is not treated as a final requirement.

## Repository constraints

Existing chunk provenance contains immutable domain records, causal edges and
explicit durability/completeness. Preserve its models and serialized identity.
Standalone checkpoints commit separately; runtime `persist_bundle` already accepts
the host connection. Keep this acceptance seam. Project origin events
idempotently in the same transaction and leave imported historical events as
references. Existing history authorization required tightening for ordinary reads.

Do not invent hidden parser timing, provider routing guarantees, immutable model
revisions, token counts or cost. Sampling and caps must be explicit; observed,
emitted and suppressed counts distinguish missing detail from no work.
