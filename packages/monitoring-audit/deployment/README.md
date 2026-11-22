# Monitoring interoperability examples

These are reference pipelines, not a deployment of the full monitoring stack.
Validated with official Collector contrib **0.137.0**, pinned image:

`otel/opentelemetry-collector-contrib@sha256:886722fe0f37af9d1fe24d29529253ec59fbf263b3b1df4facaf221373e19d23`

- `collector-grafana.yaml`: OTLP in; Prometheus scrape endpoint; Tempo traces; Loki OTLP logs.
- `prometheus.yaml`: scrape the Collector metrics endpoint. Grafana connects to the metrics/log/trace backends.
- `collector-elastic.yaml`: route three signals to a deployment-owned Elastic OTLP endpoint using environment credentials.
- `logstash.conf`: host-managed JSON ingestion for SDK JSON/ECS output. Configure a shipper and your authenticated Elasticsearch output separately.
- `collector-test.yaml`: synthetic-data-only debug exporter for local transport verification.

Validate with `docker run --rm -v "$PWD/packages/monitoring-audit/deployment:/config:ro" IMAGE validate --config=/config/collector-grafana.yaml`.
Elastic validation also needs `ELASTIC_OTLP_ENDPOINT` and `ELASTIC_OTLP_AUTHORIZATION`.

Example local backends use insecure transport to simplify local wiring. Production
must configure receiver/exporter TLS, authenticated access, network restrictions
and destination authorization. Restrict published host ports to loopback for local
checks. No source content should enter these pipelines.

Queues/retries are bounded. For Collector restart resilience, configure the
`file_storage` extension and `sending_queue.storage` on a persistent volume,
with disk capacity monitoring. Monitor `otelcol_exporter_queue_size`,
`otelcol_exporter_queue_capacity`, failed sends, refused data and process health.
Neither queues nor WAL establish exactly-once end-to-end audit delivery.

Suggested backend alerts (set workload-specific thresholds): sustained operation
failure ratio, stage p95 duration, retries per accepted operation, missing provider
usage, partial provenance, SDK emission failures and Collector queue utilization.
Use the Collector's configured Prometheus name translation when writing queries;
never add per-document/chunk/actor IDs as Prometheus labels.
