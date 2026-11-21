from chunk_embed import ExecutionContext
from document_parser import ParserClient


def test_local_capture_records_observed_ingestion_and_document_inspection_without_upstream_claims():
    result = ParserClient().parse(
        b"Local policy.", media_type="text/plain", context=ExecutionContext(tenant_id="t")
    )
    bundle = result.provenance
    assert len(bundle.ingest_events) == 1
    assert bundle.ingest_events[0].event_type == "local_capture"
    assert bundle.ingest_events[0].ingestion_id == bundle.context.ingestion_id
    assert bundle.source_objects[0].upstream_revision is None
    assert bundle.staged_objects[0].verification_status == "verified"
    assert bundle.document_scans[0].scan_kind == "document_inspection"
    assert bundle.document_scans[0].malware_verdict is None
    assert bundle.completeness == "partial"


def test_verified_host_artifact_retains_storage_version_and_rejects_hash_mismatch():
    from types import SimpleNamespace

    import pytest
    from chunk_embed.identity import digest
    from document_parser.errors import EvidenceIntegrityError

    payload = b"Host-captured policy."
    ref = SimpleNamespace(
        key="protected/object",
        sha256=digest(payload),
        size=len(payload),
        content_type="text/plain",
        version="storage-v7",
    )

    class Reader:
        def get(self, reference):
            assert reference is ref
            return payload

    result = ParserClient(artifact_reader=Reader()).parse(ref)
    host = next(
        r for r in result.provenance.records if getattr(r, "storage_version", None) == "storage-v7"
    )
    assert host.content_sha256 == digest(payload)
    assert host.artifact_ref and "protected/object" not in host.artifact_ref
    ref.sha256 = "0" * 64
    with pytest.raises(EvidenceIntegrityError):
        ParserClient(artifact_reader=Reader()).parse(ref)
