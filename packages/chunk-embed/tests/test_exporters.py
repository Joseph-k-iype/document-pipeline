from uuid import UUID

from chunk_embed.audit import AuditSession
from chunk_embed.exporters import to_openlineage
from chunk_embed.provenance import DataSource, ExecutionContext, SourceObject


def test_openlineage_has_valid_run_id_and_preserves_original_id_as_facet():
    session = AuditSession(context=ExecutionContext(run_id="external-run-42", tenant_id="t"))
    session.record(DataSource(id="source", kind="s3"))
    session.record(
        SourceObject(id="object-v1", source_id="source", logical_object_id="object", version="v1")
    )
    exported = to_openlineage(session.finish(), namespace="example", job_name="chunk")
    UUID(exported["run"]["runId"])
    assert exported["run"]["facets"]["chunkEmbedExecution"]["originalRunId"] == "external-run-42"
    assert exported["eventType"] == "COMPLETE"
    assert exported["inputs"][0]["name"] == "object"
    assert exported["job"]["name"] == "chunk"
