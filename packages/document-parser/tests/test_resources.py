import pytest
from document_parser import ParserClient
from document_parser.errors import InputValidationError


def test_selected_pages_force_original_numbered_subsets(tmp_path):
    from reportlab.pdfgen.canvas import Canvas

    path = tmp_path / "pages.pdf"
    pdf = Canvas(str(path))
    pdf.drawString(20, 700, "First")
    pdf.showPage()
    pdf.drawString(20, 700, "Second")
    pdf.save()
    result = ParserClient({"target_pages": [2]}).parse(path)
    assert [p.page_number for p in result.document.pages] == [2]
    assert [b.text for b in result.document.blocks] == ["Second"]


def test_bad_page_selection_is_a_typed_error(tmp_path):
    from reportlab.pdfgen.canvas import Canvas

    path = tmp_path / "one.pdf"
    pdf = Canvas(str(path))
    pdf.drawString(20, 700, "One")
    pdf.save()
    with pytest.raises(InputValidationError):
        ParserClient({"target_pages": [2]}).parse(path)
