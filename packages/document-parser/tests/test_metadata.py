import pytest
from chunk_embed.provenance import (
    ArtifactVersion,
    DerivationMapping,
    DocumentSection,
    OutputMaterialization,
    ProcessingDefinition,
    ProvenanceBundle,
    SourceRecord,
    section_fingerprint,
)
from pydantic import ValidationError


def test_extended_records_roundtrip_and_exact_section_fingerprint():
    fingerprint = section_fingerprint("source:v1", [(0, 3, "a b")])
    records = (
        SourceRecord(
            id="record:1",
            source_id="source:1",
            logical_record_id="row:1",
            record_version_id="record:v1",
            kind="database_row",
        ),
        ArtifactVersion(
            id="artifact:1",
            logical_artifact_id="document:1",
            artifact_kind="captured",
            content_sha256="a" * 64,
        ),
        DocumentSection(
            id="section:1",
            document_id="document:1",
            document_generation_id="parse:1",
            source_version_id="source:v1",
            block_ids=("block:1",),
            fingerprint_id=fingerprint.id,
        ),
        ProcessingDefinition(
            id="definition:1", name="parse", implementation_version="1", config_digest="b" * 64
        ),
        DerivationMapping(
            id="mapping:1",
            input_ids=("artifact:1",),
            output_ids=("section:1",),
            transformation="partition",
        ),
        OutputMaterialization(
            id="write:1",
            artifact_ids=("artifact:1",),
            destination_ref="index:1",
            receipt_ref="receipt:1",
        ),
        fingerprint,
    )
    bundle = ProvenanceBundle(records=records)
    assert ProvenanceBundle.model_validate_json(bundle.model_dump_json()) == bundle
    assert bundle.source_records[0].logical_record_id == "row:1"
    assert bundle.document_sections[0].fingerprint_id == fingerprint.id
    assert (
        section_fingerprint("source:v2", [(0, 3, "a b")]).content_sha256
        == fingerprint.content_sha256
    )
    assert (
        section_fingerprint("source:v2", [(0, 3, "a b")]).source_bound_sha256
        != fingerprint.source_bound_sha256
    )


def test_mapping_requires_inputs_and_outputs_and_metadata_stays_content_free():
    with pytest.raises(ValidationError):
        DerivationMapping(input_ids=(), output_ids=("out",), transformation="parse")
    with pytest.raises(ValidationError):
        SourceRecord(
            source_id="s",
            logical_record_id="r",
            record_version_id="v",
            annotations={"raw_text": "private"},
        )


def test_lineage_rejects_dangling_receipts_and_immutable_id_conflicts():
    from chunk_embed.lineage import validate_lineage

    receipt = OutputMaterialization(
        id="receipt", artifact_ids=("missing",), destination_ref="index", receipt_ref="host-write"
    )
    with pytest.raises(ValueError, match="reference"):
        validate_lineage(ProvenanceBundle(records=(receipt,)))
    first = SourceRecord(id="same", source_id="s", logical_record_id="r", record_version_id="1")
    second = first.model_copy(update={"record_version_id": "2"})
    with pytest.raises(ValueError, match="conflicts"):
        validate_lineage(ProvenanceBundle(records=(first, second)))
