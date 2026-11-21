import io

import pytest
from reportlab.pdfgen.canvas import Canvas

from knowledge_docs import DocumentClient, ParseOptions
from knowledge_docs.adapters.parser_bridge import reconcile_empty_pdf_pages


@pytest.mark.parametrize("painted,annotation", [(False, False), (True, False), (False, True)])
def test_only_structurally_empty_unannotated_pages_clear_missing_content(painted, annotation):
    from pypdf import PdfReader, PdfWriter

    output = io.BytesIO()
    canvas = Canvas(output)
    canvas.drawString(50, 700, "Source")
    canvas.showPage()
    if painted:
        canvas.rect(30, 30, 100, 100, fill=1)
    if annotation:
        canvas.linkURL("https://example.org", (10, 10, 20, 20))
    canvas.showPage()
    canvas.save()
    writer = PdfWriter()
    for page in PdfReader(output).pages:
        writer.add_page(page)
    if not painted:
        # BCBS blank pages have an empty stream, not merely no extractable text.
        from pypdf.generic import DecodedStreamObject, NameObject

        stream = DecodedStreamObject()
        stream.set_data(b"")
        writer.pages[1][NameObject("/Contents")] = writer._add_object(stream)
    payload = io.BytesIO()
    writer.write(payload)
    data = payload.getvalue()
    document = DocumentClient().parse(data, options=ParseOptions(strategy="pypdf"))
    result = reconcile_empty_pdf_pages(document, data, ParseOptions())
    if painted or annotation:
        assert result.quality.status == "partial"
        assert result.pages[1].status != "blank_verified"
    else:
        assert result.quality.status == "complete"
        assert result.pages[1].status == "blank_verified"
        assert result.extensions["blank_page_verification"]["pages"] == [2]


def test_blank_inspection_never_materializes_decoded_page_streams(monkeypatch):
    from pypdf import PdfWriter
    from pypdf._page import PageObject
    from pypdf.generic import DecodedStreamObject, NameObject

    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    stream = DecodedStreamObject()
    stream.set_data(b" " * 1000000)
    writer.pages[0][NameObject("/Contents")] = writer._add_object(stream.flate_encode())
    output = io.BytesIO()
    writer.write(output)
    from knowledge_docs.contracts import ParseQualityReport, QualityFinding

    doc = DocumentClient().parse(b"Source", media_type="text/plain")
    doc = doc.model_copy(
        update={
            "quality": ParseQualityReport(
                status="partial",
                findings=[
                    QualityFinding(
                        code="uncovered_page", severity="error", message="Missing", page_number=1
                    )
                ],
            )
        }
    )
    monkeypatch.setattr(PageObject, "get_contents", lambda *args: pytest.fail("Unbounded decode"))
    result = reconcile_empty_pdf_pages(doc, output.getvalue(), ParseOptions())
    assert result.quality.status == "partial"
