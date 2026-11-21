"""Context-local monitoring. Export failures never change processing outcomes."""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import math
import re
import threading
import time
from contextlib import nullcontext
from datetime import UTC, datetime
from functools import wraps
from typing import Any
from uuid import uuid4

from .catalog import FINDING_FIELDS, OPERATION_FIELDS, fields_for_event
from .config import MonitoringAuditConfig
from .contracts import AuditContext
from .metadata import sanitize_metadata

_CURRENT: contextvars.ContextVar[Operation | None] = contextvars.ContextVar(
    "ma_operation", default=None
)
_CARRIER: contextvars.ContextVar[dict | None] = contextvars.ContextVar("ma_carrier", default=None)
_IDENTIFIER = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]{0,127}$")
# Event-specific projections are further narrowed before emission. Identity never enters metric labels.
_FIELDS = OPERATION_FIELDS | FINDING_FIELDS
_METRIC_VALUES: dict[str, set[Any]] = {
    "operation": {
        "parse.profile",
        "parse.execute",
        "parse.route",
        "chunk.execute",
        "embedding.execute",
        "embedding.discovery",
        "embedding.authorize",
        "embedding.attempt",
        "document.pipeline",
        "chunk_embedding.pipeline",
        "page.observe",
        "chunk.observe",
        "runtime.document",
        "runtime.admission",
        "runtime.authorize",
        "runtime.route",
        "runtime.route_assist",
        "runtime.prepare",
        "runtime.extract",
        "runtime.validate",
        "runtime.integrate",
        "runtime.accept",
        "worker.profile",
        "worker.parse",
        "worker.chunk",
        "worker.process",
        "worker.document_stage",
        "worker.release_stage",
        "worker.runtime_route",
        "worker.release",
    },
    "component": {"parser", "chunking", "embedding", "pipeline", "runtime", "audit", "worker"},
    "outcome": {"success", "failure", "cancelled", "denied", "unknown"},
    "item_kind": {"page", "chunk", "batch"},
    "purpose": {"query", "document", "discovery"},
    "provider": {"openrouter", "gateway"},
    "cache_hit": {True, False},
}


def current_operation():
    return _CURRENT.get()


def _context(value, parent=None):
    base = parent.context.model_dump() if parent else {}
    if value is not None:
        values = value.model_dump() if hasattr(value, "model_dump") else dict(value)
        base.update({k: v for k, v in values.items() if k in AuditContext.model_fields})
    base["operation_id"] = base.get("operation_id") if value is not None else str(uuid4())
    base["operation_id"] = base["operation_id"] or str(uuid4())
    base["run_id"] = base.get("run_id") or str(uuid4())
    try:
        return AuditContext.model_validate(base)
    except ValueError:
        # Legacy descriptive IDs may use a wider alphabet. Monitoring must not reject work.
        clean = {}
        for key, value in base.items():
            try:
                AuditContext.model_validate({key: value})
                clean[key] = value
            except ValueError:
                pass
        return AuditContext.model_validate(clean)


class _Budget:
    def __init__(self, config):
        self.lock = threading.Lock()
        self.counts = {"page": [0, 0], "chunk": [0, 0]}
        self.limits = {"page": config.page_span_limit, "chunk": config.chunk_span_limit}
        self.enabled = {"page": config.page_spans, "chunk": config.chunk_spans}

    def claim(self, kind, limit, enabled):
        if kind not in self.counts:
            return enabled
        with self.lock:
            counts = self.counts[kind]
            counts[0] += 1
            if enabled and self.enabled[kind] and counts[1] < min(limit, self.limits[kind]):
                counts[1] += 1
                return True
            return False

    def summary(self):
        with self.lock:
            return {
                f"{kind}_{name}": value
                for kind, (observed, emitted) in self.counts.items()
                for name, value in [
                    ("observed", observed),
                    ("emitted", emitted),
                    ("suppressed", observed - emitted),
                ]
            }


class Monitor:
    def __init__(
        self,
        config=None,
        *,
        tracer_provider=None,
        meter_provider=None,
        logger_provider=None,
        event_handler=None,
    ):
        self.config = (
            config
            if isinstance(config, MonitoringAuditConfig)
            else (MonitoringAuditConfig.model_validate(config or {}))
        )
        self._providers = (tracer_provider, meter_provider, logger_provider)
        self._adapter = None
        self._adapter_checked = False
        self._lock = threading.Lock()
        self._failures = 0
        self.event_handler = event_handler

    def _backend(self):
        if not self._adapter_checked:
            with self._lock:
                if not self._adapter_checked:
                    try:
                        from .telemetry import OTelAdapter

                        self._adapter = OTelAdapter(self.config, *self._providers)
                    except ImportError:
                        pass  # Native use needs no OpenTelemetry installation.
                    except Exception:
                        self._failures += 1
                    self._adapter_checked = True
        return self._adapter

    def operation(self, name, *, component="runtime", context=None, attributes=None):
        return Operation(self, name, component, context, attributes)

    def item(self, kind, *, item_id=None, ordinal=None, attributes=None):
        parent = current_operation()
        attrs = {**(attributes or {}), "item_kind": kind}
        if item_id is not None:
            attrs["item_id"] = item_id
        if ordinal is not None:
            attrs["ordinal"] = ordinal
        op = Operation(
            self, f"{kind}.observe", parent.component if parent else "runtime", None, attrs
        )
        limit = self.config.page_span_limit if kind == "page" else self.config.chunk_span_limit
        enabled = self.config.page_spans if kind == "page" else self.config.chunk_spans
        op.enabled = op.enabled and op.budget.claim(kind, limit, enabled)
        return op

    def _attributes(self, values):
        return sanitize_metadata(values, allowed_keys=_FIELDS | set(self.config.metadata_allowlist))

    def emit(self, event_name, *, context=None, attributes=None):
        try:
            if not _IDENTIFIER.fullmatch(event_name):
                return
            op = current_operation()
            ctx = context or (op.context if op else AuditContext())
            attrs = sanitize_metadata(
                attributes or {},
                allowed_keys=fields_for_event(event_name) | set(self.config.metadata_allowlist),
            )
            event = {
                "schema_version": "1.0",
                "event_name": event_name,
                "occurred_at": datetime.now(UTC).isoformat(),
                "context": ctx.model_dump(mode="json"),
                "attributes": attrs,
            }
            if self.event_handler is not None and self.config.logs:
                self.event_handler(event)
            backend = self._backend()
            if backend and self.config.logs:
                backend.log(event)
        except Exception:
            with self._lock:
                self._failures += 1

    def measure(self, name, value, *, attributes=None):
        if (
            not self.config.metrics
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            return
        labels = {
            k: v
            for k, v in (attributes or {}).items()
            if k in _METRIC_VALUES and isinstance(v, (str, bool, int)) and v in _METRIC_VALUES[k]
        }
        try:
            backend = self._backend()
            if backend:
                backend.measure(name, value, labels)
        except Exception:
            with self._lock:
                self._failures += 1

    def evaluate(self, measurements, *, context, attributes):
        for rule in self.config.rules:
            value = measurements.get(rule.measurement)
            if isinstance(value, (float, int)) and math.isfinite(value) and value > rule.threshold:
                self.emit(
                    "diagnostic.finding",
                    context=context,
                    attributes={
                        **attributes,
                        "rule_name": rule.name,
                        "rule_version": "1.0",
                        "measurement": rule.measurement,
                        "observed_value": value,
                        "threshold": rule.threshold,
                        "severity": rule.severity,
                    },
                )
                self.measure("findings", 1, attributes=attributes)

    def health(self):
        return {"emission_failures": self._failures}

    def flush(self, timeout_seconds=None):
        # Injected providers belong to the host, including their flushing policy.
        return True

    def shutdown(self, timeout_seconds=None):
        return self.flush(timeout_seconds)

    close = shutdown


class Operation:
    def __init__(self, monitor, name, component, context, attributes):
        if not _IDENTIFIER.fullmatch(name) or not _IDENTIFIER.fullmatch(component):
            raise ValueError("operation and component must be bounded identifiers")
        self.monitor, self.name, self.component = monitor, name, component
        parent = current_operation()
        self.context = _context(context, parent)
        self.budget = parent.budget if parent else _Budget(monitor.config)
        self.root = parent is None
        self.enabled = not monitor.config.components or component in monitor.config.components
        self.attributes = monitor._attributes(
            {**(attributes or {}), "component": component, "operation": name}
        )
        self.measurements = {}
        self._span_cm = nullcontext(None)
        self._token = None
        self._span = None

    def __enter__(self):
        self.start = time.perf_counter()
        self._token = _CURRENT.set(self)
        if self.enabled:
            try:
                backend = self.monitor._backend()
                if backend and self.monitor.config.tracing:
                    self._span_cm = backend.span(
                        self.name, self.attributes, _CARRIER.get() if self.root else None
                    )
                    span = self._span_cm.__enter__()
                    self._span = span
                    correlation = backend.correlation(span)
                    if correlation:
                        self.context = self.context.model_copy(update=correlation)
            except Exception:
                self.monitor._failures += 1
                self._span_cm = nullcontext(None)
            self.monitor.emit("operation.started", context=self.context, attributes=self.attributes)
        return self

    async def __aenter__(self):
        return self.__enter__()

    def record(self, **measurements):
        for key, value in measurements.items():
            if key in _FIELDS and isinstance(value, (int, float)) and math.isfinite(value):
                self.measurements[key] = value

    def __exit__(self, exc_type, exc, tb):
        outcome = (
            "success"
            if exc is None
            else ("cancelled" if isinstance(exc, asyncio.CancelledError) else "failure")
        )
        attrs = {
            **self.attributes,
            "outcome": outcome,
            "duration_seconds": time.perf_counter() - self.start,
            **self.measurements,
        }
        if exc is not None:
            # Exception text, stacks and arbitrary attributes never cross the emission boundary.
            code = getattr(exc, "code", type(exc).__name__)
            attrs["error_code"] = (
                code if isinstance(code, str) and _IDENTIFIER.fullmatch(code) else "error"
            )
        if self.root:
            attrs.update(self.budget.summary())
        try:
            if self.enabled:
                self.monitor.measure("operations", 1, attributes=attrs)
                self.monitor.measure("duration", attrs["duration_seconds"], attributes=attrs)
                for name, value in self.measurements.items():
                    self.monitor.measure(name, value, attributes=attrs)
                self.monitor.evaluate(attrs, context=self.context, attributes=self.attributes)
                self.monitor.emit(
                    "operation.completed" if exc is None else "operation.failed",
                    context=self.context,
                    attributes=attrs,
                )
                backend = self.monitor._adapter
                if backend:
                    backend.end_status(outcome, attrs.get("error_code"), self._span)
                    if self.monitor.config.metrics:
                        backend.genai_measure(attrs)
        except Exception:
            self.monitor._failures += 1
        finally:
            try:
                # Do not hand the original exception to OTel's automatic recorder.
                self._span_cm.__exit__(None, None, None)
            except Exception:
                self.monitor._failures += 1
            finally:
                if self._token is not None:
                    _CURRENT.reset(self._token)
        return False

    async def __aexit__(self, *args):
        return self.__exit__(*args)


_DEFAULT = Monitor()


def get_monitor(value=None):
    parent = current_operation()
    return value or (parent.monitor if parent else _DEFAULT)


def instrument(name, *, component, context_arg="context"):
    """Instrument SDK boundaries without adding telemetry settings to content config."""

    def decorate(fn):
        signature = inspect.signature(fn)

        def boundary(self, args, kwargs):
            monitor = get_monitor(getattr(self, "monitor", None))
            bound = signature.bind(self, *args, **kwargs)
            context = None if context_arg == "request" else bound.arguments.get(context_arg)
            session = bound.arguments.get("session")
            if context is None and session is not None:
                context = session.context
            attrs = {}
            config = getattr(self, "config", None)
            if component == "embedding" and config is not None:
                attrs = {"provider": config.provider, "model": config.model}
            principal = bound.arguments.get("principal")
            if principal is not None:
                context = {"tenant_id": principal.tenant_id, "actor_id": principal.actor_id}
            return monitor.operation(name, component=component, context=context, attributes=attrs)

        if inspect.iscoroutinefunction(fn):

            @wraps(fn)
            async def asynchronous(self, *args, **kwargs):
                incoming: Any = nullcontext()
                if context_arg == "request":
                    request = signature.bind(self, *args, **kwargs).arguments.get("request", {})
                    if isinstance(request, dict):
                        incoming = extracted_carrier(request.get("_telemetry_trace", {}))
                with incoming, boundary(self, args, kwargs):
                    return await fn(self, *args, **kwargs)

            return asynchronous

        @wraps(fn)
        def synchronous(self, *args, **kwargs):
            with boundary(self, args, kwargs):
                return fn(self, *args, **kwargs)

        return synchronous

    return decorate


def inject_carrier(carrier=None):
    result = {} if carrier is None else carrier
    try:
        from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

        TraceContextTextMapPropagator().inject(result)
    except ImportError:
        pass
    return result


class extracted_carrier:
    """Trace correlation only; incoming identity/baggage is deliberately ignored."""

    def __init__(self, carrier):
        carrier = carrier if isinstance(carrier, dict) else {}
        self.carrier = {
            k: v
            for k, v in carrier.items()
            if k in ("traceparent", "tracestate") and isinstance(v, str) and len(v) <= 512
        }

    def __enter__(self):
        self.token = _CARRIER.set(self.carrier)
        self.otel_token = None
        try:
            from opentelemetry.context import attach
            from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

            if self.carrier:
                self.otel_token = attach(TraceContextTextMapPropagator().extract(self.carrier))
        except ImportError:
            pass
        return self

    def __exit__(self, *args):
        try:
            if self.otel_token is not None:
                from opentelemetry.context import detach

                detach(self.otel_token)
        finally:
            _CARRIER.reset(self.token)

    async def __aenter__(self):
        return self.__enter__()

    async def __aexit__(self, *args):
        self.__exit__(*args)


def context_callable(fn, *args, **kwargs):
    """Capture current context when scheduling custom executor work."""
    context = contextvars.copy_context()
    return lambda: context.run(fn, *args, **kwargs)
