"""Scientific PDF layout must preserve scripts rather than alter quantities."""


def test_script_line_groups_superscripts_and_separates_subscripts():
    from document_parser.adapters.layout import script_line

    spans = [
        {"text": "VAn has 2", "size": 10, "flags": 0, "origin": (0, 100)},
        {"text": "n", "size": 7, "flags": 1, "origin": (40, 96)},
        {"text": "+1", "size": 7, "flags": 1, "origin": (44, 96)},
        {"text": " states; q", "size": 10, "flags": 0, "origin": (50, 100)},
        {"text": "n+1", "size": 7, "flags": 0, "origin": (80, 102)},
        {"text": ".", "size": 10, "flags": 0, "origin": (90, 100)},
    ]
    assert script_line({"spans": spans}) == "VAn has 2^(n+1) states; q_(n+1)."


def test_layout_profile_recovers_table_scripts_and_image_text(tmp_path):
    import io
    import shutil

    import pytest

    fitz = pytest.importorskip("pymupdf")
    if not shutil.which("tesseract"):
        pytest.skip("Local Tesseract is required for configured image OCR")
    from document_parser import ParserClient
    from reportlab.lib import colors
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas
    from reportlab.platypus import Table, TableStyle

    image_pdf = io.BytesIO()
    c = canvas.Canvas(image_pdf, pagesize=(500, 100))
    c.setFont("Helvetica", 20)
    c.drawString(10, 45, "Generate a grounded question.")
    c.save()
    rendered = fitz.open(stream=image_pdf.getvalue(), filetype="pdf")
    image = rendered[0].get_pixmap(matrix=fitz.Matrix(2, 2)).tobytes("png")
    rendered.close()
    path = tmp_path / "source.pdf"
    c = canvas.Canvas(str(path))
    c.setFont("Helvetica", 12)
    c.drawString(50, 780, "Scientific source")
    t = c.beginText(50, 740)
    t.setFont("Helvetica", 12)
    t.textOut("2")
    t.setRise(5)
    t.setFont("Helvetica", 8)
    t.textOut("n+1")
    t.setRise(0)
    t.setFont("Helvetica", 12)
    t.textOut(" states")
    c.drawText(t)
    table = Table([["Model", "Accuracy"], ["A", "0.91"], ["B", "0.82"]], colWidths=[100, 100])
    table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 1, colors.black)]))
    table.wrapOn(c, 200, 100)
    table.drawOn(c, 50, 600)
    c.drawImage(ImageReader(io.BytesIO(image)), 50, 400, width=500, height=100)
    c.save()
    result = ParserClient(
        {
            "engine": "pymupdf",
            "strategy": "layout",
            "profiles": [{"engine": "pymupdf"}],
            "require_qualified": False,
            "allow_partial": True,
            "preserve_math_scripts": True,
            "ocr_images": True,
        }
    ).parse(path)
    text = " ".join(b.text for b in result.document.blocks)
    assert "2^(n+1)" in text
    assert "Generate a grounded question" in text
    assert len(result.document.tables) == 1
    assert {cell.text for cell in result.document.tables[0].cells} >= {
        "Model",
        "Accuracy",
        "0.91",
        "0.82",
    }
    assert any(f.code == "ocr_text_requires_review" for f in result.document.quality.findings)
    assert any(b.raw_text != b.text for b in result.document.blocks)
    assert any(
        b.extensions.get("ocr_derived")
        for b in result.document.blocks
        if "Generate a grounded question" in b.text
    )


def test_pdf_superscript_flags_do_not_turn_ordinary_prose_into_an_exponent():
    from document_parser.adapters.layout import script_line

    # A PDF line can flag every body-font span after a mathematical subscript
    # as superscript; the engine flag alone is not reliable geometry.
    line = {
        "spans": [
            {"text": "I", "size": 10, "flags": 0, "origin": (0, 100)},
            {"text": "c", "size": 7, "flags": 0, "origin": (5, 102)},
            {"text": " is defined as ", "size": 10, "flags": 1, "origin": (10, 100)},
            {"text": "2", "size": 10, "flags": 0, "origin": (80, 100)},
            {"text": "n+1", "size": 7, "flags": 1, "origin": (86, 96)},
            {"text": " states", "size": 10, "flags": 1, "origin": (100, 100)},
        ]
    }
    assert script_line(line) == "I_(c) is defined as 2^(n+1) states"


def test_native_control_glyphs_use_font_encoding_not_guessed_symbols():
    from document_parser.adapters.native_glyphs import font_glyph_maps, recover_lines

    class PDF:
        def xref_get_key(self, xref, key):
            if key == "Encoding":
                return ("xref", "22 0 R")
            return ("array", "[0 /parenleftbig /parenrightbig 4 /unknownGlyph]")

    class Page:
        def get_fonts(self):
            return [(11, "pfa", "Type1", "ABCDEF+EmbeddedMath", "F1", "")]

    mappings = font_glyph_maps(PDF(), Page())
    lines = [{"spans": [{"font": "EmbeddedMath", "text": "\x00x\x01\x04"}]}]
    output, proof = recover_lines(lines, mappings)
    assert output[0]["spans"][0]["text"] == "(x)\x04"
    assert lines[0]["spans"][0]["text"] == "\x00x\x01\x04"
    assert [p["glyph_name"] for p in proof] == ["parenleftbig", "parenrightbig"]
    assert all(p["encoding_xref"] == 22 for p in proof)
    assert (
        recover_lines([{"spans": [{"font": "Other", "text": "\x00"}]}], mappings)[0][0]["spans"][0][
            "text"
        ]
        == "\x00"
    )


def test_opt_in_native_glyph_recovery_preserves_legacy_config_serialization():
    from document_parser.config import ParserConfig

    assert "recover_native_glyphs" not in ParserConfig().model_dump()
    assert ParserConfig(recover_native_glyphs=True).model_dump()["recover_native_glyphs"] is True


def test_recovered_parentheses_stay_in_geometric_inline_order():
    from document_parser.adapters.native_glyphs import merge_inline_fragments

    def block(text, x0, x1, y0=100, y1=112, font="Body"):
        return {
            "type": 0,
            "bbox": (x0, y0, x1, y1),
            "lines": [
                {
                    "bbox": (x0, y0, x1, y1),
                    "spans": [
                        {
                            "text": text,
                            "font": font,
                            "size": 10,
                            "origin": (x0, 110),
                            "bbox": (x0, y0, x1, y1),
                        }
                    ],
                }
            ],
        }

    blocks = [
        block("S", 0, 10),
        block("c", 14, 20),
        block("\x00", 10, 14, 101, 111, "Math"),
        block("\x01", 20, 24, 101, 111, "Math"),
        block("is complete.", 28, 90),
        block("Other column", 140, 220),
    ]
    merged = merge_inline_fragments(blocks, {"Math": {"\x00": {}, "\x01": {}}})
    assert len(merged) == 2
    spans = merged[0]["lines"][0]["spans"]
    assert "".join(s["text"] for s in spans) == "S\x00c\x01 is complete."
    assert merged[0]["native_inline_fragments"]
