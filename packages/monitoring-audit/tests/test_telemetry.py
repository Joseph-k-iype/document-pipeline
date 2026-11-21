import json

import pytest
from monitoring_audit.config import MonitoringAuditConfig
from monitoring_audit.logging import JSONEventWriter
from monitoring_audit.monitor import Monitor, extracted_carrier, inject_carrier
from monitoring_audit.telemetry import bootstrap

pytest.importorskip("opentelemetry.sdk")

from opentelemetry.sdk.metrics import MeterProvider  # noqa: E402
from opentelemetry.sdk.metrics.export import InMemoryMetricReader  # noqa: E402
from opentelemetry.sdk.trace import TracerProvider  # noqa: E402
from opentelemetry.sdk.trace.export import SimpleSpanProcessor  # noqa: E402
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter  # noqa: E402
from opentelemetry.sdk.trace.sampling import ALWAYS_OFF  # noqa: E402


def test_real_metrics_recorded_with_unsampled_trace_and_host_not_closed():
    reader = InMemoryMetricReader()
    metrics = MeterProvider(metric_readers=[reader])
    traces = TracerProvider(sampler=ALWAYS_OFF)
    monitor = Monitor(tracer_provider=traces, meter_provider=metrics)
    with monitor.operation("parse", component="parser"):
        pass
    names = {
        m.name
        for r in reader.get_metrics_data().resource_metrics
        for s in r.scope_metrics
        for m in s.metrics
    }
    assert "uslayer.operations" in names
    assert "uslayer.operation.duration" in names
    monitor.shutdown()
    assert traces._active_span_processor is not None
    assert reader.get_metrics_data() is not None
    metrics.shutdown()
    traces.shutdown()


def test_w3c_context_and_nested_attempt_failure_does_not_fail_parent():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monitor = Monitor(tracer_provider=provider)
    with monitor.operation("embedding.execute", component="embedding"):
        carrier = inject_carrier()
        try:
            with monitor.operation("embedding.attempt", component="embedding"):
                raise ValueError("secret")
        except ValueError:
            pass
    with extracted_carrier(carrier), monitor.operation("worker.process", component="worker"):
        pass
    spans = exporter.get_finished_spans()
    root = next(s for s in spans if s.name == "embedding.execute")
    attempt = next(s for s in spans if s.name == "embedding.attempt")
    worker = next(s for s in spans if s.name == "worker.process")
    assert root.status.status_code.name == "UNSET"
    assert attempt.status.status_code.name == "ERROR"
    assert worker.context.trace_id == root.context.trace_id
    assert worker.parent.span_id == root.context.span_id
    assert "secret" not in str(spans)
    provider.shutdown()


def test_owned_runtime_flush_shutdown_and_no_global_provider_replacement():
    from opentelemetry import trace

    original = trace.get_tracer_provider()
    exporter = InMemorySpanExporter()
    runtime = bootstrap(MonitoringAuditConfig(metrics=False, logs=False), traces_exporter=exporter)
    with runtime.monitor.operation("parse", component="parser"):
        pass
    assert runtime.flush(timeout_seconds=1)
    assert len(exporter.get_finished_spans()) == 1
    assert trace.get_tracer_provider() is original
    assert runtime.shutdown(timeout_seconds=1)
    assert runtime.shutdown(timeout_seconds=1)


def test_json_logs_are_bounded_sanitized_and_ecs_preserves_correlation():
    import io

    output = io.StringIO()
    writer = JSONEventWriter(output, ecs=True)
    monitor = Monitor(event_handler=writer)
    with monitor.operation(
        "parse",
        component="parser",
        context={"run_id": "run-a"},
        attributes={"document_text": "private", "count": 4},
    ):
        pass
    records = [json.loads(line) for line in output.getvalue().splitlines()]
    assert records[-1]["event"]["action"] == "operation.completed"
    assert records[-1]["uslayer"]["context"]["run_id"] == "run-a"
    assert "private" not in output.getvalue()


def test_bootstrap_prometheus_registry_scrapes_real_operation_metrics():
    pytest.importorskip("opentelemetry.exporter.prometheus")
    from prometheus_client import CollectorRegistry, generate_latest

    registry = CollectorRegistry()
    runtime = bootstrap(
        MonitoringAuditConfig(tracing=False, logs=False),
        prometheus=True,
        prometheus_registry=registry,
    )
    with runtime.monitor.operation("parse.execute", component="parser"):
        pass
    scraped = generate_latest(registry).decode()
    assert "uslayer_operations_total" in scraped
    assert "uslayer_operation_duration_seconds" in scraped
    assert runtime.shutdown(timeout_seconds=1)


def test_explicit_bootstrap_honors_standard_sampler_environment(monkeypatch):
    monkeypatch.setenv("OTEL_TRACES_SAMPLER", "always_off")
    exporter = InMemorySpanExporter()
    runtime = bootstrap(MonitoringAuditConfig(metrics=False, logs=False), traces_exporter=exporter)
    with runtime.monitor.operation("parse", component="parser"):
        pass
    runtime.flush(1)
    assert exporter.get_finished_spans() == ()
    runtime.shutdown(1)


def test_remote_carrier_only_parents_worker_root_not_every_nested_stage():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monitor = Monitor(tracer_provider=provider)
    with monitor.operation("dispatch", component="runtime"):
        carrier = inject_carrier()
    with extracted_carrier(carrier), monitor.operation("worker.process", component="worker"):
        with monitor.operation("parse.execute", component="parser"):
            pass
    spans = {s.name: s for s in exporter.get_finished_spans()}
    assert spans["parse.execute"].parent.span_id == spans["worker.process"].context.span_id
    provider.shutdown()


async def test_activity_carrier_and_sync_thread_bridge_preserve_monitor_context():
    EmbeddingClient = pytest.importorskip("chunk_embed.embeddings").EmbeddingClient
    from monitoring_audit.monitor import current_operation, instrument

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monitor = Monitor(tracer_provider=provider)

    class Activity:
        @instrument("worker.process", component="worker", context_arg="request")
        async def run(self, request):
            assert current_operation().context.tenant_id is None

            async def read_context():
                return current_operation().monitor

            assert EmbeddingClient._run_sync(read_context()) is monitor

    activity = Activity()
    activity.monitor = monitor
    with monitor.operation("dispatch", component="runtime"):
        carrier = inject_carrier()
    await activity.run({"_telemetry_trace": carrier, "tenant_id": "forged"})
    spans = {s.name: s for s in exporter.get_finished_spans()}
    assert spans["worker.process"].parent.span_id == spans["dispatch"].context.span_id
    provider.shutdown()


def test_carrier_can_cross_process_without_baggage_or_identity():
    import subprocess
    import sys

    carrier = {
        "traceparent": "00-" + "a" * 32 + "-" + "b" * 16 + "-01",
        "baggage": "tenant_id=forged",
    }
    script = (
        "import json,sys; from monitoring_audit import extracted_carrier, inject_carrier; "
        "ctx=extracted_carrier(json.loads(sys.argv[1])); ctx.__enter__(); "
        "print(json.dumps(inject_carrier())); ctx.__exit__(None,None,None)"
    )
    result = subprocess.run(
        [sys.executable, "-c", script, json.dumps(carrier)],
        capture_output=True,
        text=True,
        check=True,
    )
    output = json.loads(result.stdout)
    assert output["traceparent"] == carrier["traceparent"]
    assert "baggage" not in output


def test_otlp_http_exports_three_signals_to_signal_paths_without_payloads():
    pytest.importorskip("opentelemetry.exporter.otlp.proto.http.trace_exporter")
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    requests = []

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append((self.path, self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    runtime = bootstrap(endpoint=f"http://127.0.0.1:{server.server_port}")
    try:
        with runtime.monitor.operation(
            "parse.execute", component="parser", attributes={"text": "secret-source", "count": 3}
        ):
            pass
        assert runtime.flush(2)
        paths = {path for path, body in requests}
        assert paths == {"/v1/traces", "/v1/metrics", "/v1/logs"}
        assert all(b"secret-source" not in body for _, body in requests)
    finally:
        runtime.shutdown(2)
        server.shutdown()
        server.server_close()


def test_flush_deadline_handles_noncooperative_provider_without_hanging():
    import time

    from monitoring_audit.telemetry import TelemetryRuntime

    class Slow:
        def force_flush(self, **kwargs):
            time.sleep(0.2)
            return True

        def shutdown(self):
            pass

    runtime = TelemetryRuntime(Monitor(), [Slow()])
    started = time.monotonic()
    assert runtime.flush(0.01) is False
    assert time.monotonic() - started < 0.15
