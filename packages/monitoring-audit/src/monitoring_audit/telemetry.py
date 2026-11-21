"""Optional official OpenTelemetry adapters. No global provider mutation."""

from __future__ import annotations

import os
import threading
import time
from contextlib import contextmanager
from typing import Any

from .config import MonitoringAuditConfig

GENAI_REVISION = "0f338529c852470121fff0b100c8bac0845a79f0"
_MEASUREMENTS = {
    "operations": ("uslayer.operations", "1", False),
    "duration": ("uslayer.operation.duration", "s", True),
    "findings": ("uslayer.diagnostic.findings", "1", False),
    "retry_count": ("uslayer.retries", "1", False),
    "count": ("uslayer.items", "1", False),
    "size_bytes": ("uslayer.input.size", "By", True),
    "size_chars": ("uslayer.input.characters", "1", True),
    "input_tokens": ("uslayer.provider.input_tokens", "{token}", True),
    "quality_score": ("uslayer.quality.score", "1", True),
    "cache_hit": ("uslayer.cache.hits", "1", False),
    "cache_miss": ("uslayer.cache.misses", "1", False),
}


class OTelAdapter:
    def __init__(self, config, tracer_provider=None, meter_provider=None, logger_provider=None):
        from opentelemetry import metrics, trace
        from opentelemetry._logs import get_logger_provider

        self.config = config
        self.tracer = (tracer_provider or trace.get_tracer_provider()).get_tracer(
            "monitoring_audit", "0.1.0"
        )
        self.meter = (meter_provider or metrics.get_meter_provider()).get_meter(
            "monitoring_audit", "0.1.0"
        )
        self.logger = (logger_provider or get_logger_provider()).get_logger(
            "monitoring_audit", "0.1.0"
        )
        self._instruments: dict[str, Any] = {}
        self._lock = threading.Lock()

    @contextmanager
    def span(self, name, attributes, carrier=None):
        from opentelemetry.trace import SpanKind
        from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

        attrs = {
            "uslayer." + key: value
            for key, value in attributes.items()
            if value is not None and isinstance(value, (str, bool, float, int))
        }
        genai = self.config.experimental_genai and name == "embedding.execute"
        if genai:
            name = "embeddings " + str(attributes.get("model", "unknown"))
            attrs.update(
                {
                    "gen_ai.operation.name": "embeddings",
                    "gen_ai.provider.name": attributes.get("provider", "unknown"),
                    "uslayer.gen_ai.convention_revision": GENAI_REVISION,
                }
            )
            if attributes.get("model"):
                attrs["gen_ai.request.model"] = attributes["model"]
        context = TraceContextTextMapPropagator().extract(carrier) if carrier else None
        with self.tracer.start_as_current_span(
            name,
            context=context,
            kind=SpanKind.CLIENT if genai else SpanKind.INTERNAL,
            attributes=attrs,
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            yield span

    @staticmethod
    def correlation(span):
        context = span.get_span_context()
        return (
            {
                "trace_id": format(context.trace_id, "032x"),
                "span_id": format(context.span_id, "016x"),
            }
            if context.is_valid
            else {}
        )

    def end_status(self, outcome, error_code, span=None):
        from opentelemetry.trace import Status, StatusCode

        if span is not None and outcome == "failure":
            span.set_attribute("error.type", error_code or "error")
            span.set_status(Status(StatusCode.ERROR))

    def measure(self, name, value, attributes):
        definition = _MEASUREMENTS.get(name)
        if definition is None or value < 0:
            return
        metric_name, unit, histogram = definition
        with self._lock:
            instrument: Any = self._instruments.get(name)
            if instrument is None:
                factory = self.meter.create_histogram if histogram else self.meter.create_counter
                instrument = factory(metric_name, unit=unit)
                self._instruments[name] = instrument
        labels = {"uslayer." + k: v for k, v in attributes.items()}
        if histogram:
            instrument.record(value, labels)
        else:
            instrument.add(value, labels)

    def genai_measure(self, attrs):
        if not self.config.experimental_genai or attrs.get("operation") != "embedding.execute":
            return
        labels = {
            "gen_ai.operation.name": "embeddings",
            "gen_ai.provider.name": attrs.get("provider", "unknown"),
        }
        if attrs.get("model"):
            labels["gen_ai.request.model"] = attrs["model"]
        with self._lock:
            duration = self._instruments.setdefault(
                "genai_duration",
                self.meter.create_histogram("gen_ai.client.embeddings.duration", unit="s"),
            )
            tokens = self._instruments.setdefault(
                "genai_tokens",
                self.meter.create_histogram(
                    "gen_ai.client.embeddings.operation.input_tokens", unit="{token}"
                ),
            )
        duration.record(attrs["duration_seconds"], labels)
        tokens.record(attrs.get("input_tokens", 0), labels)

    def log(self, event):
        from datetime import datetime

        from opentelemetry._logs import LogRecord
        from opentelemetry.context import get_current

        attrs = {
            "uslayer." + k: v
            for k, v in event["attributes"].items()
            if v is not None and isinstance(v, (str, int, float, bool))
        }
        attrs.update(
            {
                "uslayer." + k: v
                for k, v in event["context"].items()
                if v is not None and isinstance(v, str)
            }
        )
        self.logger.emit(
            LogRecord(
                timestamp=int(datetime.fromisoformat(event["occurred_at"]).timestamp() * 1e9),
                observed_timestamp=time.time_ns(),
                body=event["event_name"],
                event_name=event["event_name"],
                context=get_current(),
                attributes=attrs,
            )
        )


class TelemetryRuntime:
    def __init__(self, monitor, providers):
        self.monitor, self.providers = monitor, tuple(providers)
        self._flush_lock = threading.Lock()
        self._closed = False
        self._shutdown_done = threading.Event()
        self._shutdown_result = False
        self._lock = threading.Lock()

    def flush(self, timeout_seconds=None):
        timeout = (
            self.monitor.config.export_timeout_seconds
            if timeout_seconds is None
            else timeout_seconds
        )
        if timeout <= 0 or not self._flush_lock.acquire(blocking=False):
            return False
        deadline = time.monotonic() + timeout
        done = threading.Event()
        results = []

        def flush_owned():
            try:
                for provider in self.providers:
                    remaining = max(0, int((deadline - time.monotonic()) * 1000))
                    if remaining == 0:
                        results.append(False)
                        break
                    try:
                        results.append(provider.force_flush(timeout_millis=remaining) is not False)
                    except Exception:
                        results.append(False)
            finally:
                self._flush_lock.release()
                done.set()

        threading.Thread(target=flush_owned, name="ma-telemetry-flush", daemon=True).start()
        return done.wait(timeout) and all(results)

    def shutdown(self, timeout_seconds=None):
        # One bounded shutdown worker; repeated calls observe the same result.
        timeout = (
            timeout_seconds
            if timeout_seconds is not None
            else self.monitor.config.export_timeout_seconds
        )

        def close():
            try:
                deadline = time.monotonic() + timeout
                result = self.flush(max(0.001, deadline - time.monotonic()))
                for provider in self.providers:
                    try:
                        provider.shutdown()
                    except Exception:
                        result = False
                self._shutdown_result = result
            finally:
                self._shutdown_done.set()

        with self._lock:
            if not self._closed:
                self._closed = True
                threading.Thread(target=close, name="ma-telemetry-shutdown", daemon=True).start()
        return self._shutdown_done.wait(max(0, timeout)) and self._shutdown_result

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.shutdown()


def bootstrap(
    config=None,
    *,
    protocol=None,
    endpoint=None,
    headers=None,
    certificate_file=None,
    client_key_file=None,
    client_certificate_file=None,
    compression=None,
    sampler=None,
    prometheus=None,
    prometheus_registry=None,
    traces_exporter=None,
    metrics_exporter=None,
    logs_exporter=None,
):
    """Explicitly construct owned providers; official exporters handle OTEL_* settings.

    Per-signal environment endpoints override the common endpoint. No HTTP listener is started.
    Prometheus registration is returned through the supplied registry for host-managed serving.
    """
    from opentelemetry.sdk._logs import LoggerProvider
    from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    from .monitor import Monitor

    config = config or MonitoringAuditConfig()
    if not isinstance(config, MonitoringAuditConfig):
        config = MonitoringAuditConfig.model_validate(config)
    wire_config = config.otlp
    protocol = protocol or wire_config.protocol
    endpoint = endpoint or wire_config.endpoint
    if headers is None and wire_config.headers_env:
        raw_headers = os.getenv(wire_config.headers_env)
        if not raw_headers:
            raise ValueError("configured OTLP credential environment variable is unavailable")
        headers = raw_headers
    certificate_file = certificate_file or wire_config.certificate_file
    client_key_file = client_key_file or wire_config.client_key_file
    client_certificate_file = client_certificate_file or wire_config.client_certificate_file
    compression = compression or wire_config.compression
    prometheus = config.metrics_transport == "prometheus" if prometheus is None else prometheus
    resource = Resource.create(
        {
            "service.name": config.service_name,
            "service.version": config.service_version,
            "deployment.environment.name": config.environment,
        }
    )
    providers: list[Any] = []
    selected: list[Any] = [None, None, None]
    provider: Any
    reader: Any
    disabled = os.getenv("OTEL_SDK_DISABLED", "").lower() == "true"
    for index, signal in enumerate(("traces", "metrics", "logs")):
        enabled = (config.tracing, config.metrics, config.logs)[index]
        if not enabled or disabled:
            continue
        exporter = (traces_exporter, metrics_exporter, logs_exporter)[index]
        if exporter is None and not (signal == "metrics" and prometheus):
            wire = (
                protocol
                or os.getenv("OTEL_EXPORTER_OTLP_" + signal.upper() + "_PROTOCOL")
                or (os.getenv("OTEL_EXPORTER_OTLP_PROTOCOL", "http/protobuf"))
            )
            if wire not in ("grpc", "http/protobuf"):
                raise ValueError("supported OTLP protocols: grpc, http/protobuf")
            import importlib

            transport = "grpc" if wire == "grpc" else "http"
            suffix, class_name = {
                "traces": ("trace_exporter", "OTLPSpanExporter"),
                "metrics": ("metric_exporter", "OTLPMetricExporter"),
                "logs": ("_log_exporter", "OTLPLogExporter"),
            }[signal]
            module = importlib.import_module(
                f"opentelemetry.exporter.otlp.proto.{transport}.{suffix}"
            )
            options = {}
            configured_signal_endpoint = getattr(wire_config, signal + "_endpoint")
            if endpoint is not None:
                # Explicit endpoint is a common base, matching OTEL_EXPORTER_OTLP_ENDPOINT.
                selected_endpoint = configured_signal_endpoint or os.getenv(
                    "OTEL_EXPORTER_OTLP_" + signal.upper() + "_ENDPOINT"
                )
                options["endpoint"] = selected_endpoint or (
                    endpoint.rstrip("/") + "/v1/" + signal if transport == "http" else endpoint
                )
            elif configured_signal_endpoint is not None:
                options["endpoint"] = configured_signal_endpoint
            selected_compression = compression
            if transport == "grpc" and compression is not None:
                import grpc

                selected_compression = (
                    grpc.Compression.Gzip
                    if compression == "gzip"
                    else grpc.Compression.NoCompression
                )
            for key, value in {
                "headers": headers,
                "certificate_file": certificate_file,
                "client_key_file": client_key_file,
                "client_certificate_file": client_certificate_file,
                "compression": selected_compression,
            }.items():
                if value is not None:
                    options[key] = value
            options["timeout"] = config.export_timeout_seconds
            exporter = getattr(module, class_name)(**options)
        if signal == "traces":
            provider = TracerProvider(
                resource=resource,
                sampler=sampler,
                shutdown_on_exit=False,
            )
            provider.add_span_processor(BatchSpanProcessor(exporter))
        elif signal == "metrics":
            if prometheus:
                from opentelemetry.exporter.prometheus import PrometheusMetricReader
                from prometheus_client import REGISTRY

                reader = PrometheusMetricReader(registry=prometheus_registry or REGISTRY)
            else:
                reader = PeriodicExportingMetricReader(exporter)
            provider = MeterProvider(
                resource=resource, metric_readers=[reader], shutdown_on_exit=False
            )
        else:
            provider = LoggerProvider(resource=resource, shutdown_on_exit=False)
            provider.add_log_record_processor(BatchLogRecordProcessor(exporter))
        providers.append(provider)
        selected[index] = provider
    effective_config = (
        config.model_copy(update={"tracing": False, "metrics": False, "logs": False})
        if disabled
        else config
    )
    monitor = Monitor(
        effective_config,
        tracer_provider=selected[0],
        meter_provider=selected[1],
        logger_provider=selected[2],
    )
    return TelemetryRuntime(monitor, providers)
