import io

import pytest
from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen.canvas import Canvas

from knowledge_docs import DocumentClient, ParseOptions
from knowledge_docs.parsing import ParserRegistry


def test_native_layout_normalizes_rotated_pdf_points_and_exact_table_strings():
    pytest.importorskip("pymupdf")
    from knowledge_docs.adapters.layout import PyMuPDFParser

    buffer = io.BytesIO()
    c = Canvas(buffer, pagesize=(600, 800))
    c.drawString(50, 740, "Fixture heading")
    for x in [50, 200, 350]:
        c.line(x, 560, x, 650)
    for y in [560, 590, 620, 650]:
        c.line(50, y, 350, y)
    for x, y, value in [
        (60, 630, "Amount (USD)"),
        (210, 630, "Unit"),
        (60, 600, "1,250.00"),
        (210, 600, "kg"),
        (60, 570, "2.50"),
        (210, 570, "g"),
    ]:
        c.drawString(x, y, value)
    c.save()
    reader = PdfReader(buffer)
    reader.pages[0].rotate(90)
    writer = PdfWriter()
    writer.add_page(reader.pages[0])
    rotated = io.BytesIO()
    writer.write(rotated)
    registry = ParserRegistry()
    registry.register(PyMuPDFParser())
    doc = DocumentClient(registry=registry).parse(
        rotated.getvalue(),
        options=ParseOptions(strategy="pymupdf", require_regions=True, require_tables=True),
    )
    assert (doc.pages[0].width_pt, doc.pages[0].height_pt) == (800, 600)
    assert doc.tables[0].cells[2].text == "1,250.00"
    assert all(
        e.precision == "region" and e.coordinate_system == "displayed_top_left_pdf_points"
        for e in doc.evidence
    )
    for e in doc.evidence:
        x0, y0, x1, y1 = e.bbox
        assert 0 <= x0 <= x1 <= 800 and 0 <= y0 <= y1 <= 600
        assert e.locator["original_rotation"] == 90
