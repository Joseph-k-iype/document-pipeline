import io
import os
import subprocess
import sys

import pytest
from chunk_embed import ChunkingClient
from document_parser import ParserClient, ParserConfig
from document_parser.errors import EvidenceIntegrityError, InputValidationError


def test_text_sections_handoff_and_full_source_lineage():
    client = ParserClient()
    result = client.parse(
        b"# Policy\n\nRetain invoices.\n\n## Exceptions\n\nLegal holds apply.",
        media_type="text/markdown",
    )
    assert result.document.parser_id == "native_text"
    assert len(result.sections) == 2
    assert result.provenance.context.ingestion_id
    assert result.provenance.document_sections == tuple(result.sections)
    assert result.provenance.completeness == "partial"  # no invented upstream inventory
    chunks = ChunkingClient().chunk(result.to_chunk_document())
    assert set(result.document.blocks[0].evidence_refs) <= set(
        chunks.chunk_set.chunks[0].evidence_refs
    )
    assert chunks.provenance.source_records
    assert result.artifact.content_sha256
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import document_parser, sys; assert 'knowledge_docs' not in sys.modules",
        ],
        check=True,
        env=os.environ,
    )


def test_same_content_has_stable_artifacts_but_independent_runs():
    client = ParserClient()
    a = client.parse(b"Hello world.", media_type="text/plain")
    b = client.parse(io.BytesIO(b"Hello world."), media_type="text/plain")
    assert a.document.generation_id == b.document.generation_id
    assert a.fingerprint == b.fingerprint
    assert a.provenance.context.run_id != b.provenance.context.run_id
    assert a.artifact.id == b.artifact.id


def test_config_is_explicit_and_remote_uris_rejected():
    assert ParserClient.from_config({"strategy": "native"}).config.strategy == "native"
    with pytest.raises(ValueError):
        ParserConfig(unknown="value")
    with pytest.raises(InputValidationError) as error:
        ParserClient().parse("https://example.com/private.pdf")
    assert error.value.provenance.status == "failed"


@pytest.mark.asyncio
async def test_batch_preserves_order_and_per_item_failure():
    client = ParserClient()
    items = [
        item
        async for item in client.aiter_parse(
            [b"one", b"", b"three"], media_type="text/plain", concurrency=2
        )
    ]
    assert [item.index for item in items] == [0, 1, 2]
    assert items[0].result.document.blocks[0].text == "one"
    assert items[1].error["code"] == "invalid_input"
    assert items[2].result.document.blocks[0].text == "three"
    assert len({i.provenance.context.run_id for i in items}) == 3


def test_strict_partial_retains_recoverable_output(tmp_path):
    from reportlab.pdfgen import canvas

    path = tmp_path / "mixed.pdf"
    pdf = canvas.Canvas(str(path))
    pdf.drawString(40, 700, "Native page")
    pdf.showPage()
    pdf.rect(10, 10, 80, 80, fill=1)
    pdf.save()
    with pytest.raises(EvidenceIntegrityError) as exc:
        ParserClient({"engine": "pypdf"}).parse(path)
    assert exc.value.partial_result.document.quality.status == "partial"
    assert exc.value.partial_result.provenance.status == "failed"
    assert exc.value.provenance.run_items[-1].status == "failed"
    result = ParserClient({"engine": "pypdf", "allow_partial": True}).parse(path)
    assert result.document.quality.status == "partial"


def test_failed_capture_has_a_failed_run_item_and_worker_calls_have_receipts():
    with pytest.raises(InputValidationError) as exc:
        ParserClient().parse(b"", media_type="text/plain")
    assert exc.value.provenance.run_items[-1].status == "failed"
    result = ParserClient().parse(b"receipt evidence", media_type="text/plain")
    calls = result.provenance.external_service_calls
    assert len(calls) == 1
    assert calls[0].service == "local_worker:native_text"
    assert calls[0].status == "complete"


def test_durable_audit_failure_is_not_wrapped_or_accepted():
    from chunk_embed.errors import AuditPersistenceError

    class UnavailableSink:
        durable = True

        def append(self, bundle):
            raise OSError("audit unavailable")

    with pytest.raises(AuditPersistenceError) as error:
        ParserClient({"require_durable_audit": True}, sink=UnavailableSink()).parse(
            b"private", media_type="text/plain"
        )
    assert error.value.provenance.status == "failed"
    assert error.value.provenance.durability == "partial"
    assert not error.value.provenance.external_service_calls


@pytest.mark.parametrize("other_payload", [b"Other source.", b"First source."])
def test_batch_provenance_does_not_attribute_unrelated_records_to_each_input(other_payload):
    from chunk_embed.provenance import ProvenanceBundle
    from document_parser.lineage import trace_lineage

    first = ParserClient().parse(b"First source.", media_type="text/plain", document_id="doc:first")
    other = ParserClient().parse(other_payload, media_type="text/plain", document_id="doc:other")
    records = {
        record.id: record
        for bundle in (first.provenance, other.provenance)
        for record in bundle.records
    }
    upstream = ProvenanceBundle(
        context=first.provenance.context,
        records=tuple(records.values()),
        edges=(*first.provenance.edges, *other.provenance.edges),
        events=(*first.provenance.events, *other.provenance.events),
    )
    result = ParserClient().parse(
        b"First source.", media_type="text/plain", provenance=upstream, document_id="doc:first"
    )
    current_item = result.provenance.run_items[-1]
    assert current_item.source_record_ids == (first.provenance.source_records[0].id,)
    traced = trace_lineage(
        result.provenance, result.artifact.id, direction="upstream", max_depth=12
    )
    assert other.provenance.source_records[0].id not in traced["node_ids"]
