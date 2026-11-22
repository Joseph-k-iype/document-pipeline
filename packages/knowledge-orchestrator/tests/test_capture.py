import json

import pytest
from knowledge_orchestrator import CapturePolicy


def test_full_capture_roundtrip_integrity_and_explicit_exclusions():
    from knowledge_orchestrator.capture import CaptureSession, MemoryArtifactStore

    store = MemoryArtifactStore()
    session = CaptureSession(store, CapturePolicy(), tenant_id="t")
    item = session.capture("source", b"original")
    assert session.load(item["artifact"]) == b"original"
    assert item["status"] == "retained"
    excluded = CaptureSession(store, CapturePolicy(exclude=("response.*",)), tenant_id="t")
    assert excluded.capture("response.http", b"body")["status"] == "excluded"
    with pytest.raises(KeyError):
        store.get(item["artifact"], tenant_id="other")


def test_redacted_payload_has_distinct_identity_and_expiration_is_authoritative():
    from knowledge_orchestrator.capture import CaptureSession, MemoryArtifactStore

    session = CaptureSession(
        MemoryArtifactStore(),
        CapturePolicy(redact_fields=("private",), retention_seconds=1),
        tenant_id="t",
    )
    item = session.capture("step_input", {"private": "sensitive", "public": "ok"})
    ref = item["artifact"]
    assert ref.redacted and ref.original_sha256 != ref.sha256
    assert session.load(ref) == {"private": "[REDACTED]", "public": "ok"}
    forged = ref.model_copy(update={"expires_at": None})
    session.store.clock = lambda: ref.expires_at + 1
    with pytest.raises(FileNotFoundError, match="expired"):
        session.load(forged)


def test_provenance_queries_are_bounded_and_preserve_missing_coverage():
    from knowledge_orchestrator.provenance import ProvenanceGraph

    graph = ProvenanceGraph("run", "tenant")
    graph.record("source", "source")
    graph.record("output", "output")
    graph.edge("source", "output", "derived_from")
    graph.gap("upstream_not_supplied")
    result = graph.lineage("output", max_depth=2, max_nodes=2)
    assert {r["id"] for r in result["records"]} == {"source", "output"}
    assert result["completeness"] == "partial"
    assert len(json.dumps(result)) < 10000


def test_repeated_upstream_records_preserve_producer_across_manifest_captures():
    from knowledge_orchestrator.provenance import ProvenanceGraph

    graph = ProvenanceGraph("consumer", "t")
    bundle = {
        "manifest_id": "m1",
        "context": {"run_id": "producer", "tenant_id": "t"},
        "completeness": "unknown",
        "records": [{"id": "source", "record_type": "source_record", "run_id": "producer"}],
    }
    graph.import_bundle(bundle, consumed_by="step1", artifact_id="a1")
    graph.import_bundle({**bundle, "manifest_id": "m2"}, consumed_by="step2", artifact_id="a2")
    assert len([r for r in graph.data["records"] if r["id"] == "source"]) == 1
    assert {e["child_id"] for e in graph.data["edges"] if e["parent_id"] == "source"} == {
        "m1",
        "m2",
    }


def test_default_pipeline_composes_real_sdk_provenance():
    from knowledge_orchestrator import (
        Orchestrator,
        OrchestratorConfig,
        ProductSpec,
        default_workflow,
    )

    report = Orchestrator(
        OrchestratorConfig(workflow=default_workflow(), product=ProductSpec(id="native"))
    ).run(b"Hello world.")
    assert report.execution_status == "complete"
    assert report.quality_status == "provisional"
    assert any(r["record_type"] == "sdk_reference" for r in report.provenance["records"])


def test_redaction_applies_to_json_http_bodies_and_partial_unredactable_bodies_are_missing():
    from knowledge_orchestrator.capture import CaptureSession, MemoryArtifactStore

    session = CaptureSession(
        MemoryArtifactStore(), CapturePolicy(redact_fields=("private",)), tenant_id="t"
    )
    record = session.capture("response.http", b'{"private":"sensitive","value":1}')
    assert record["artifact"].redacted
    assert b"sensitive" not in session.load(record["artifact"])
    partial = session.capture("response.http.partial", b'{"private":"sens')
    assert partial["status"] == "failed" and partial["artifact"] is None


def test_strict_raw_capture_capability_rejects_custom_provider_before_execution():
    import knowledge_orchestrator as ko

    async def execute(inputs, context, config):
        raise AssertionError("Must not execute")

    registry = ko.PluginRegistry().register(
        ko.StepPlugin(
            id="model",
            revision="1",
            execute=execute,
            resource="model",
            captures=("step_input", "step_output", "request", "response"),
        )
    )
    flow = ko.WorkflowDefinition(id="f", steps=(ko.StepSpec(id="m", plugin="model"),))
    with pytest.raises(ValueError, match="capture"):
        ko.Orchestrator(
            ko.OrchestratorConfig(
                workflow=flow,
                product=ko.ProductSpec(id="p"),
                capture=ko.CapturePolicy(required=("response.http",)),
            ),
            registry=registry,
        )
