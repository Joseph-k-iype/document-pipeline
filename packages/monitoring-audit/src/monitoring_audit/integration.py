"""Domain-neutral adapters for immutable legacy evidence and observation-only items."""

from __future__ import annotations

import hashlib
import json
from uuid import NAMESPACE_URL, uuid5

from .contracts import AuditContext, AuditRecord
from .monitor import current_operation, get_monitor


def legacy_identity(value):
    """Keep old evidence untouched while projecting wider IDs to stable opaque references."""
    if value is None:
        return None
    try:
        AuditContext.safe_identifier(value)
        if value.startswith("legacy:"):
            raise ValueError("reserved projection namespace")
        return value
    except ValueError:
        return "legacy:" + hashlib.sha256(value.encode()).hexdigest()


def provenance_records(bundle, *, namespace="chunk-embed"):
    """Project only origin events. Changing manifests/importers never change event identity."""
    context = bundle.context
    shared = {
        key: getattr(context, key, None)
        for key in (
            "tenant_id",
            "actor_id",
            "ingestion_id",
            "run_id",
            "operation_id",
            "attempt_id",
            "trace_id",
            "span_id",
        )
    }
    for event in bundle.events:
        if event.run_id != context.run_id:
            continue
        payload = event.model_dump(mode="json")
        values = {
            **shared,
            "operation_id": event.operation_id,
            "attempt_id": event.attempt_id,
            "emitter": namespace,
        }
        for key in ("trace_id", "span_id"):
            if event.details.get(key):
                values[key] = event.details[key]
        target = event.subject_id
        # Domain targets may be URLs or wider legacy IDs: expose a stable opaque reference.
        reference = "legacy:" + hashlib.sha256(target.encode()).hexdigest() if target else None
        yield AuditRecord(
            event_id=str(uuid5(NAMESPACE_URL, f"{namespace}:{context.tenant_id}:{event.id}")),
            event_name=legacy_identity(event.event_type),
            action="observe",
            target_ref=reference,
            context=AuditContext.model_validate(
                {key: legacy_identity(value) for key, value in values.items()}
            ),
            occurred_at=event.occurred_at,
            observed_at=event.occurred_at,
            attributes={
                "origin_namespace": namespace,
                "origin_event_id": event.id,
                "origin_payload_digest": hashlib.sha256(
                    json.dumps(
                        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
                    ).encode()
                ).hexdigest(),
            },
        )


def observe_items(kind, items, *, monitor=None):
    selected = get_monitor(monitor)
    for index, item in enumerate(items):
        identity = getattr(item, "chunk_id", None) or getattr(item, "page_number", None)
        with selected.item(
            kind, item_id=str(identity) if identity is not None else None, ordinal=index
        ):
            pass  # Observation only: this does not claim parser/chunker execution time.
    op = current_operation()
    if op:
        op.record(count=len(items))


def observe_provenance_event(event, context):
    from .monitor import _context

    selected = get_monitor()
    selected.emit(
        event.event_type,
        context=_context(context),
        attributes={
            "event_id": event.id,
            **event.details,
        },
    )
