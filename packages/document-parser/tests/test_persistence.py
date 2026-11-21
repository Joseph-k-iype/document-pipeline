import pytest
from chunk_embed import ExecutionContext
from chunk_embed.postgres import PostgresAuditSink
from document_parser import DocumentPipeline
from postgres_test_support import postgres_test_url


def test_new_metadata_persists_and_bounded_traversal_honors_each_neighbor(tmp_path):
    sa = pytest.importorskip("sqlalchemy")
    engine = sa.create_engine(postgres_test_url("" + str(tmp_path / "audit.db")))
    allowed = set()
    sink = PostgresAuditSink(
        engine=engine, tenant_id="t", authorize=lambda tenant, action, subject: subject in allowed
    )
    sink.initialize()
    result = DocumentPipeline(sink=sink).process(
        b"Keep invoices.", media_type="text/plain", context=ExecutionContext(tenant_id="t")
    )
    root = result.provenance.source_records[0].id
    allowed.add(root)
    answer = sink.traverse(root, direction="downstream", include_source_metadata=True, max_depth=10)
    assert answer["records"][0]["record_type"] == "source_record"
    assert all(r.get("logical_artifact_id") is None for r in answer["records"] if r["id"] != root)
    assert answer["authorization_limited"]
    assert answer["node_ids"] == [root]
    assert sink.traverse(root, direction="downstream")["node_ids"] == [root]
    allowed.update(r.id for r in result.provenance.records)
    allowed.update(n for e in result.provenance.edges for n in (e.parent_id, e.child_id))
    answer = sink.traverse(root, direction="downstream", include_source_metadata=True, max_depth=12)
    assert result.chunking.chunk_set.chunks[0].chunk_id in answer["node_ids"]
    assert any(r.get("record_type") == "document_section" for r in answer["records"])
    # Reprocessing uses the same immutable content records and a distinct run.
    repeated = DocumentPipeline(sink=sink).process(
        b"Keep invoices.", media_type="text/plain", context=ExecutionContext(tenant_id="t")
    )
    assert repeated.parsing.artifact.id == result.parsing.artifact.id
    assert repeated.provenance.context.run_id != result.provenance.context.run_id
    engine.dispose()
