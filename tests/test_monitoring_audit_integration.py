import pytest
from chunk_embed import ChunkingClient
from chunk_embed.postgres import PostgresAuditSink as ChunkSink
from chunk_embed.provenance import ExecutionContext
from document_parser import DocumentPipeline
from monitoring_audit import Monitor
from postgres_test_support import postgres_test_url
from sqlalchemy import create_engine, inspect, text


def test_chunk_and_document_pipeline_monitor_without_changing_fingerprints():
    events = []
    monitor = Monitor(event_handler=events.append)
    context = ExecutionContext(tenant_id="tenant-a", actor_id="actor-a")
    first = ChunkingClient().chunk("Public synthetic text.", context=context)
    second = ChunkingClient(monitor=monitor).chunk("Public synthetic text.", context=context)
    assert first.fingerprint == second.fingerprint
    assert any(e["attributes"].get("item_kind") == "chunk" for e in events)
    events.clear()
    from io import BytesIO

    from reportlab.pdfgen.canvas import Canvas

    pdf = BytesIO()
    canvas = Canvas(pdf)
    canvas.drawString(20, 50, "Public synthetic text.")
    canvas.save()
    result = DocumentPipeline(monitor=monitor).process(pdf.getvalue(), media_type="application/pdf")
    assert result.parsing.document.blocks
    names = {e["attributes"].get("operation") for e in events}
    assert {"document.pipeline", "parse.execute", "chunk.execute"} <= names
    assert any(e["attributes"].get("item_kind") == "page" for e in events)


def test_legacy_sink_neutral_audit_is_atomic_and_stable_across_checkpoints():
    engine = create_engine(postgres_test_url())
    sink = ChunkSink(engine=engine, tenant_id="tenant-a", authorize=lambda *args: True)
    assert "ma_audit_events" not in inspect(engine).get_table_names()
    sink.initialize()
    result = ChunkingClient(sink=sink).chunk(
        "Public synthetic text.", context=ExecutionContext(tenant_id="tenant-a")
    )
    sink.append(result.provenance)
    with engine.connect() as conn:
        n = conn.execute(text("select count(*) from ma_audit_events")).scalar_one()
    assert n == len(result.provenance.events)
    no_read = ChunkSink(engine=engine, tenant_id="tenant-a")
    with pytest.raises(Exception, match="authorization"):
        no_read.history()


def test_runtime_provenance_rollback_removes_neutral_audit(tmp_path):
    from knowledge_docs.runtime.chunk_embedding import persist_bundle
    from knowledge_docs.runtime.ledger import Ledger

    ledger = Ledger(postgres_test_url(f"{tmp_path}/ledger.db"))
    result = ChunkingClient().chunk(
        "Synthetic text.", context=ExecutionContext(tenant_id="tenant-a")
    )
    with pytest.raises(RuntimeError):
        with ledger.engine.begin() as conn:
            persist_bundle(ledger, conn, result.provenance, tenant="tenant-a", actor="actor-a")
            raise RuntimeError("roll back")
    with ledger.engine.connect() as conn:
        assert conn.execute(text("select count(*) from ma_audit_events")).scalar_one() == 0


def test_legacy_wider_ids_remain_accepted_with_deterministic_neutral_references():
    from monitoring_audit.integration import provenance_records

    context = ExecutionContext(run_id="run / with spaces", actor_id="a wider actor")
    result = ChunkingClient().chunk("Synthetic text.", context=context)
    first = list(provenance_records(result.provenance))
    assert first == list(provenance_records(result.provenance))
    assert first[0].context.run_id.startswith("legacy:")
    assert result.provenance.context.run_id == context.run_id


def test_legacy_history_denials_are_audited_as_denied():
    from monitoring_audit import AuditContext, PostgresAuditSink

    engine = create_engine(postgres_test_url())
    sink = ChunkSink(
        engine=engine,
        tenant_id="tenant-a",
        authorize=lambda tenant, action, subject: action == "read_audit",
    )
    sink.initialize()
    with pytest.raises(Exception, match="authorization"):
        sink.history(include_source_metadata=True)
    neutral = PostgresAuditSink(engine, tenant_id="tenant-a", authorize=lambda *args: True)
    records = neutral.history(
        context=AuditContext(tenant_id="tenant-a"), event_name="audit.history"
    )["records"]
    assert records[0].outcome == "denied"


def test_neutral_audit_links_actual_processing_span_and_stays_idempotent():
    from monitoring_audit.integration import provenance_records
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    result = ChunkingClient(monitor=Monitor(tracer_provider=provider)).chunk("Synthetic text.")
    records = list(provenance_records(result.provenance))
    stage = next(span for span in exporter.get_finished_spans() if span.name == "chunk.execute")
    assert records[0].context.trace_id == format(stage.context.trace_id, "032x")
    assert records == list(provenance_records(result.provenance))
    provider.shutdown()


def test_runtime_explicit_audit_is_metadata_filtered_and_transactional(tmp_path):
    from sqlalchemy import text

    from knowledge_docs.runtime.ledger import Ledger

    ledger = Ledger(postgres_test_url(f"{tmp_path}/ledger.db"))
    ledger.audit(
        "tenant-a",
        "target-a",
        "policy.checked",
        actor="actor-a",
        payload={"reason_code": "allowed", "request_body": "private"},
    )
    with ledger.engine.connect() as conn:
        payload = conn.execute(text("select payload from audit_events")).scalar_one()
        neutral = conn.execute(text("select count(*) from ma_audit_events")).scalar_one()
    assert "private" not in str(payload)
    assert neutral == 1


def test_legacy_normalization_reserves_its_generated_namespace():
    import hashlib

    from monitoring_audit.integration import legacy_identity

    first = "Tenant With Spaces"
    second = "legacy:" + hashlib.sha256(first.encode()).hexdigest()
    assert legacy_identity(first) != legacy_identity(second)


def test_actual_temporal_stage_request_accepts_trace_envelope():
    from types import SimpleNamespace

    from knowledge_docs.runtime.stages import StageRequest
    from knowledge_docs.runtime.temporal import DocumentActivities

    request = {
        "tenant_id": "tenant-a",
        "actor_id": "actor-a",
        "operation_id": "op-a",
        "stage": "route",
        "resource_class": "native",
        "_telemetry_trace": {"traceparent": "00-" + "a" * 32 + "-" + "b" * 16 + "-01"},
    }
    worker = object.__new__(DocumentActivities)
    worker.runtime = SimpleNamespace()
    worker.allowed_tenants = None
    validated = worker._stage_request(request)
    assert isinstance(validated, StageRequest)
    assert validated.operation_id == "op-a"
    assert "_telemetry_trace" in request
