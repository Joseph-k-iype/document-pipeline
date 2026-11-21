import asyncio

import pytest
from monitoring_audit.audit import AuditClient, MemoryAuditSink
from monitoring_audit.contracts import AuditContext, AuditRecord
from monitoring_audit.errors import AuditPersistenceError


def record(**kwargs):
    return AuditRecord(
        event_name="processing.completed",
        action="process",
        context=kwargs.pop("context", AuditContext(tenant_id="tenant-a")),
        **kwargs,
    )


def test_memory_sink_retries_are_idempotent_and_batch_conflict_is_atomic():
    sink = MemoryAuditSink()
    original = record()
    sink.append([original, original])
    assert sink.records == [original]
    changed = original.model_copy(update={"outcome": "failure"})
    fresh = record()
    with pytest.raises(AuditPersistenceError):
        sink.append([fresh, changed])
    assert sink.records == [original]
    sink.records.clear()
    assert sink.records == [original]


def test_required_client_rejects_non_durable_sink_and_optional_no_sink_returns_record():
    original = record()
    with pytest.raises(AuditPersistenceError):
        AuditClient(MemoryAuditSink(), required=True).append(original)
    with pytest.raises(AuditPersistenceError):
        AuditClient(required=True).append(original)
    assert AuditClient().append(original) == original


def test_async_client_persists_and_context_binding_rejects_other_tenant():
    sink = MemoryAuditSink()
    client = AuditClient(sink, context=AuditContext(tenant_id="tenant-a"))
    original = record()
    asyncio.run(client.aappend(original))
    assert sink.records == [original]
    with pytest.raises(AuditPersistenceError):
        client.append(record(context=AuditContext(tenant_id="tenant-b")))


def test_async_audit_deadline_reports_unknown_completion():
    import time

    class SlowSink(MemoryAuditSink):
        def append(self, records):
            time.sleep(0.05)
            super().append(records)

    async def run():
        client = AuditClient(SlowSink(), timeout_seconds=0.001)
        with pytest.raises(AuditPersistenceError, match="unknown"):
            await client.aappend(record())

    asyncio.run(run())
