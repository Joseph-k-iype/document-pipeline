from datetime import UTC, datetime

import pytest
from chunk_embed.provenance import (
    DataSource,
    DocumentScan,
    ExecutionContext,
    ExternalServiceCall,
    IngestEvent,
    ProvenanceBundle,
    ReconciliationRun,
    RunItem,
    SourceObject,
    StagedObject,
    section_fingerprint,
)
from pydantic import ValidationError


def test_fingerprints_preserve_exact_content_and_source_identity():
    a = section_fingerprint("v1", [(0, 3, "a b")])
    b = section_fingerprint("v2", [(0, 3, "a b")])
    c = section_fingerprint("v1", [(0, 3, "a\nb")])
    assert a.content_sha256 == b.content_sha256
    assert a.source_bound_sha256 != b.source_bound_sha256
    assert a.content_sha256 != c.content_sha256
    assert a.content_sha256 != section_fingerprint("v1", [(0, 1, "a"), (1, 3, " b")]).content_sha256
    assert "a b" not in a.model_dump_json()


def test_context_has_independent_execution_ids_and_utc_timestamps():
    a, b = ExecutionContext(), ExecutionContext()
    for name in ("ingestion_id", "run_id", "operation_id", "attempt_id"):
        assert getattr(a, name) != getattr(b, name)
    assert a.created_at.utcoffset().total_seconds() == 0
    with pytest.raises(ValidationError):
        ExecutionContext(created_at=datetime(2026, 1, 1))
    with pytest.raises(ValidationError):
        ExecutionContext(annotations={"api_key": "secret"})
    with pytest.raises(ValidationError):
        ExecutionContext(annotations={"run_id": "override"})


def test_records_are_versioned_frozen_and_unknown_sources_are_incomplete():
    record = DataSource(id="source", kind="s3", display_name="Archive")
    assert record.schema_version == "1.0"
    with pytest.raises(ValidationError):
        record.id = "changed"
    bundle = ProvenanceBundle(context=ExecutionContext(), records=(record,))
    assert bundle.completeness == "unknown"
    assert bundle.durability == "returned_only"
    assert isinstance(
        ProvenanceBundle.model_validate_json(bundle.model_dump_json()).records[0], DataSource
    )


def test_staging_digest_mismatch_and_incomplete_inventory_deletions_are_rejected():
    staged = StagedObject(
        id="stage", source_object_id="object", expected_sha256="a" * 64, actual_sha256="b" * 64
    )
    assert staged.verification_status == "mismatch"
    assert not staged.verified
    with pytest.raises(ValueError):
        staged.require_verified()
    with pytest.raises(ValidationError):
        ReconciliationRun(
            id="rec", kind="source_inventory", inventory_complete=False, deleted_ids=("gone",)
        )
    scan = DocumentScan(id="scan", source_object_id="object", status="inspected")
    assert scan.scan_kind == "document_inspection"
    assert scan.malware_verdict is None


def test_annotations_are_bounded_and_deeply_immutable():
    with pytest.raises(ValidationError):
        ExecutionContext(annotations={"custom": "x" * 1025})
    ctx = ExecutionContext(annotations={"department": "legal"})
    with pytest.raises(TypeError):
        ctx.annotations["department"] = "other"
    with pytest.raises(ValidationError):
        DataSource(id="s", kind="s3", annotations={"request_body": "private"})
    with pytest.raises(TypeError):
        ExecutionContext().annotations["anything"] = "mutable"


def test_block_identity_is_part_of_fingerprint_boundaries_and_bundle_is_navigable():
    a = section_fingerprint("v", [("block-a", 0, 1, "a")])
    b = section_fingerprint("v", [{"block_id": "block-b", "start": 0, "end": 1, "text": "a"}])
    assert a.content_sha256 == b.content_sha256
    assert a.source_bound_sha256 != b.source_bound_sha256
    bundle = ProvenanceBundle(records=(a,))
    assert bundle.section_fingerprints == (a,)


def test_full_upstream_and_processing_records_roundtrip_without_losing_references():
    timestamp = datetime(2026, 1, 1, tzinfo=UTC)
    source = DataSource(
        id="s",
        kind="s3",
        namespace="archive",
        owner_ref="team",
        classification="internal",
        policy_refs=("retention",),
        config_revision="4",
    )
    obj = SourceObject(
        id="o",
        source_id="s",
        logical_object_id="file",
        version="v1",
        source_object_version_id="ov1",
        upstream_revision="etag",
        source_created_at=timestamp,
        source_modified_at=timestamp,
    )
    ingest = IngestEvent(
        source_object_id="o",
        ingestion_id="i",
        source_id="s",
        dedup_key="d",
        checkpoint_ref="c",
        source_at=timestamp,
        observed_at=timestamp,
    )
    staged = StagedObject(
        source_object_id="o",
        artifact_sha256="a" * 64,
        size_bytes=4,
        media_type="text/plain",
        storage_version="sv",
        capture_operation_id="op",
    )
    verified = staged.verify("a" * 64)
    verified.require_verified()
    scan = DocumentScan(
        source_object_id="o",
        staged_object_id=staged.id,
        staged_sha256="a" * 64,
        config_digest="b" * 64,
        encrypted=False,
        readiness="ready",
        completeness="complete",
        started_at=timestamp,
        completed_at=timestamp,
        findings=({"code": "valid", "severity": "info"},),
    )
    rec = ReconciliationRun(
        kind="processing_state",
        scope_ref="scope",
        baseline_snapshot_ref="b",
        current_snapshot_ref="c",
        checkpoint_ref="cp",
        counts={"observed": 1},
        findings=({"code": "missing"},),
        proposed_actions=({"action": "retry", "subject_id": "o"},),
    )
    item = RunItem(
        run_id="r",
        item_id="o",
        ordinal=0,
        staged_object_id=staged.id,
        input_state="staged",
        output_state="chunked",
        attempt_ids=("attempt",),
    )
    call = ExternalServiceCall(
        operation_id="op",
        service="provider",
        action="embed",
        endpoint_ref="endpoint",
        model="m",
        run_id="r",
        run_item_ids=(item.id,),
        started_at=timestamp,
        completed_at=timestamp,
        input_digest="c" * 64,
        output_digest="d" * 64,
        request_bytes=40,
        response_bytes=20,
        usage={"input_tokens": 4},
        routing_ref="route",
        retry_of_call_id="prior",
        provider_request_id="request",
    )
    bundle = ProvenanceBundle(
        records=(source, obj, ingest, verified, scan, rec, item, call),
        manifest_id="m",
        parent_manifest_id="prior",
        config_digest="e" * 64,
    )
    restored = ProvenanceBundle.model_validate_json(bundle.model_dump_json())
    assert restored.records == bundle.records
    assert restored.external_service_calls[0].run_item_ids == (item.id,)
    assert ExecutionContext(reprocess_of_run_id="prior").reprocess_of_run_id == "prior"


def test_all_record_timestamps_reject_naive_dates_and_metadata_cannot_hold_payloads():
    with pytest.raises(ValidationError):
        SourceObject(
            source_id="s",
            logical_object_id="f",
            version="v",
            source_modified_at=datetime(2026, 1, 1),
        )
    with pytest.raises(ValidationError):
        ExternalServiceCall(
            operation_id="op", service="p", action="embed", usage={"raw_text": "source"}
        )


def test_fingerprint_metadata_is_deterministic_across_executions():
    first = section_fingerprint("v", [("block", 0, 1, "a")])
    second = section_fingerprint("v", [("block", 0, 1, "a")])
    assert first == second


@pytest.mark.parametrize(
    "annotations", [{"apiKey": "secret"}, {"note": "Bearer private-credential"}]
)
def test_credential_values_and_camel_case_keys_cannot_enter_annotations(annotations):
    with pytest.raises(ValidationError):
        ExecutionContext(annotations=annotations)


def test_digest_evidence_rejects_malformed_hashes_and_signed_credential_urls():
    with pytest.raises(ValidationError):
        StagedObject(source_object_id="o", expected_sha256="pretend", actual_sha256="pretend")
    with pytest.raises(ValidationError):
        DataSource(kind="s3", location_ref="https://user:password@example.org/source")
