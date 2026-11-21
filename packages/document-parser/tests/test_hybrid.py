import io

from chunk_embed.contracts import (
    ContentBlock,
    DocumentArtifact,
    EvidenceRegion,
    Page,
    ParseQualityReport,
    ParserCapabilities,
)
from chunk_embed.identity import digest, identifier
from document_parser import ParserClient, ParserRegistry
from document_parser.native import generation
from reportlab.pdfgen import canvas


class LocalOCR:
    capabilities = ParserCapabilities(
        engine_id="fixture_ocr",
        version="1",
        formats=["application/pdf"],
        ocr=True,
        qualification="passed",
    )

    def parse(self, payload, source, options):
        gen = generation(source, options, "fixture_ocr", "1")
        return DocumentArtifact(
            document_id=source.document_id,
            generation_id=gen,
            source=source,
            parser_id="fixture_ocr",
            parser_version="1",
            config_digest=digest(options),
            pages=[Page(page_number=1, width_pt=595.2756, height_pt=841.8898)],
            blocks=[
                ContentBlock(
                    block_id=identifier("ocr-block", gen),
                    text="Scanned policy",
                    raw_text="Scanned policy",
                    reading_order=0,
                    page_number=1,
                    evidence_refs=["ev"],
                )
            ],
            evidence=[
                EvidenceRegion(
                    evidence_id="ev",
                    source_version_id=source.source_version_id,
                    page_number=1,
                    precision="page",
                    engine="fixture_ocr",
                )
            ],
            quality=ParseQualityReport(status="complete"),
        )


def mixed_pdf():
    stream = io.BytesIO()
    pdf = canvas.Canvas(stream)
    pdf.drawString(20, 700, "Native policy")
    pdf.showPage()
    pdf.rect(10, 10, 50, 50, fill=1)
    pdf.save()
    return stream.getvalue()


def test_hybrid_preserves_original_pages_and_unique_evidence():
    registry = ParserRegistry()
    registry.register(LocalOCR())
    result = ParserClient(
        {"strategy": "hybrid", "engine_priority": ["pypdf", "fixture_ocr"]}, registry=registry
    ).parse(mixed_pdf())
    assert result.document.parser_id == "hybrid"
    assert [b.page_number for b in result.document.blocks] == [1, 2]
    assert [e.engine for e in result.document.evidence] == ["pypdf", "fixture_ocr"]
    assert len({b.block_id for b in result.document.blocks}) == 2
    assert {e.source_version_id for e in result.document.evidence} == {
        result.document.source.source_version_id
    }
    assert (
        len(
            [
                r
                for r in result.provenance.records
                if r.record_type == "artifact_version" and r.artifact_kind == "converted"
            ]
        )
        == 2
    )
    captured = next(
        r.id for r in result.provenance.records if getattr(r, "artifact_kind", None) == "captured"
    )
    assert any(
        e.relation == "subset_as" and e.parent_id == captured for e in result.provenance.edges
    )
    by_block = {b.block_id: b.page_number for b in result.document.blocks}
    assert all(
        len({by_block[bid] for bid in section.block_ids}) == 1 for section in result.sections
    )


def test_target_pages_do_not_renumber_evidence():
    result = ParserClient({"strategy": "hybrid", "target_pages": [2]}, registry=registered()).parse(
        mixed_pdf()
    )
    assert [p.page_number for p in result.document.pages] == [2]
    assert result.document.blocks[0].page_number == 2


def registered():
    registry = ParserRegistry()
    registry.register(LocalOCR())
    return registry
