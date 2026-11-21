from uuid import UUID

from chunk_embed.exporters import to_openlineage_events
from document_parser import DocumentPipeline


def test_openlineage_events_describe_stage_runs_dataset_versions_and_parent():
    result = DocumentPipeline().process(b"Keep invoices.", media_type="text/plain")
    events = to_openlineage_events(result.provenance, namespace="team")
    assert any(e["eventType"] == "START" for e in events)
    assert any(e["eventType"] == "COMPLETE" for e in events)
    stage = [e for e in events if "parent" in e["run"]["facets"]]
    assert stage
    assert {e["job"]["name"] for e in stage} >= {"parse:native_text", "chunk"}
    assert len({e["run"]["runId"] for e in stage}) == 2
    for event in events:
        UUID(event["run"]["runId"])
        assert "Keep invoices" not in str(event)
        for dataset in event["outputs"]:
            assert "version" in dataset["facets"]
