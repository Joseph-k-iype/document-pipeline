"""Offline metadata-only instrumentation. No external exporter or database needed."""

import json
from io import StringIO

from chunk_embed import ChunkingClient, ExecutionContext
from monitoring_audit import AuditClient, AuditContext, AuditRecord, MemoryAuditSink, Monitor
from monitoring_audit.logging import JSONEventWriter


def main():
    output = StringIO()
    monitor = Monitor(event_handler=JSONEventWriter(output, ecs=True))
    result = ChunkingClient(monitor=monitor).chunk(
        "Public synthetic example. A second sentence.",
        context=ExecutionContext(tenant_id="demo", actor_id="example"),
    )
    sink = MemoryAuditSink()  # Process-local inspection, not durable acceptance.
    AuditClient(sink, context=AuditContext(tenant_id="demo", actor_id="example")).append(
        AuditRecord(
            event_name="example.completed",
            action="chunk",
            outcome="success",
            context=AuditContext(tenant_id="demo", actor_id="example"),
            attributes={"count": len(result.chunk_set.chunks)},
        )
    )
    print(
        json.dumps(
            {
                "chunk_count": len(result.chunk_set.chunks),
                "audit_records": len(sink.records),
                "observations": len(output.getvalue().splitlines()),
            }
        )
    )


if __name__ == "__main__":
    main()
