"""Bounded JSON/ECS projection for host-managed stdout, files or Logstash shippers."""

import json
import threading

from .catalog import fields_for_event
from .contracts import AuditContext
from .metadata import sanitize_metadata


class JSONEventWriter:
    def __init__(self, stream, *, ecs=False):
        self.stream, self.ecs = stream, ecs
        self._lock = threading.Lock()

    def __call__(self, event):
        from .monitor import _IDENTIFIER

        name = event.get("event_name", "observation")
        if not isinstance(name, str) or not _IDENTIFIER.fullmatch(name):
            name = "observation"
        context = AuditContext.model_validate(event.get("context", {})).model_dump(mode="json")
        attrs = sanitize_metadata(event.get("attributes", {}), allowed_keys=fields_for_event(name))
        value = {
            "schema_version": "1.0",
            "event_name": name,
            "occurred_at": event["occurred_at"],
            "context": context,
            "attributes": attrs,
        }
        if self.ecs:
            value = {
                "@timestamp": value["occurred_at"],
                "ecs": {"version": "8.11.0"},
                "event": {"action": name, "outcome": attrs.get("outcome", "unknown")},
                "trace": {"id": context.get("trace_id")},
                "span": {"id": context.get("span_id")},
                "uslayer": value,
            }
        with self._lock:
            self.stream.write(json.dumps(value, allow_nan=False, ensure_ascii=True) + "\n")
