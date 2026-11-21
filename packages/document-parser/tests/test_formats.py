import io
import zipfile

import pytest
from document_parser import ParserClient
from document_parser.errors import InputValidationError
from document_parser.sources import OFFICE


def archive(parts):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as f:
        for name, data in parts.items():
            f.writestr(name, data)
    return output.getvalue()


def test_native_docx_preserves_interleaving_and_revision_policy():
    payload = archive(
        {
            "word/document.xml": """<document><body><p><pPr><pStyle val="Heading1"/></pPr><r><t>Policy</t></r></p><tbl><tr><tc><p><r><t>001.20</t></r></p></tc></tr></tbl><p><r><t>Current.</t></r><del><r><delText>Deleted secret.</delText></r></del></p></body></document>"""
        }
    )
    result = ParserClient().parse(payload, media_type=OFFICE["docx"])
    assert [b.type for b in result.document.blocks] == ["heading", "table", "paragraph"]
    assert result.document.tables[0].cells[0].text == "001.20"
    assert result.document.blocks[-1].text == "Current."
    assert (
        "Deleted secret."
        in ParserClient({"include_deleted_revisions": True}).parse(payload).document.blocks[-1].text
    )


def test_html_never_executes_or_fetches_and_excludes_hidden():
    result = ParserClient().parse(
        b'<h1>Policy</h1><p>Keep <b>invoices</b>.</p><script>fetch("https://bad")</script><p hidden>secret</p>',
        media_type="text/html",
    )
    assert [b.text for b in result.document.blocks] == ["Policy", "Keep invoices."]


def test_archive_budget_and_duplicate_members_are_rejected():
    with pytest.raises(InputValidationError):
        ParserClient().parse(archive({"../word/document.xml": "<document/>"}))


def test_docx_table_uses_same_visible_final_policy_as_paragraphs():
    payload = archive(
        {
            "word/document.xml": """<document><body><tbl><tr><tc><p>
      <r><t>Visible</t></r><del><r><delText>Deleted</delText></r></del>
      <r><rPr><vanish/></rPr><t>Hidden</t></r>
      <r><rPr><vanish val="false"/></rPr><t>Also visible</t></r>
      </p></tc></tr></tbl></body></document>"""
        }
    )
    result = ParserClient().parse(payload)
    assert result.document.tables[0].cells[0].text == "VisibleAlso visible"


def test_xlsx_cell_precision_merge_and_hidden_column_policy():
    payload = archive(
        {
            "xl/workbook.xml": '<workbook xmlns:r="rel"><sheets><sheet sheetId="1" r:id="s1"/></sheets></workbook>',
            "xl/_rels/workbook.xml.rels": '<Relationships><Relationship Id="s1" Target="worksheets/sheet1.xml"/></Relationships>',
            "xl/worksheets/sheet1.xml": """<worksheet><cols><col min="3" max="3" hidden="1"/></cols><sheetData>
        <row r="1"><c r="A1" t="inlineStr"><is><t>Merged</t></is></c><c r="B1"/><c r="C1" t="inlineStr"><is><t>Secret</t></is></c></row>
        <row r="2"><c r="A2"><f>1+2</f><v>3</v></c></row></sheetData>
        <mergeCells><mergeCell ref="A1:B1"/></mergeCells></worksheet>""",
        }
    )
    result = ParserClient({"required_precision": "cell"}).parse(payload)
    cells = result.document.tables[0].cells
    assert [(c.text, c.column_span) for c in cells] == [("Merged", 2), ("3", 1)]
    assert result.document.blocks[0].extensions["formulas"] == [
        {"cell": "A2", "formula": "1+2", "cached_value": "3"}
    ]


def test_pptx_hidden_shape_and_group_exclusion():
    payload = archive(
        {
            "ppt/presentation.xml": '<presentation xmlns:r="rel"><sldIdLst><sldId r:id="s1"/></sldIdLst></presentation>',
            "ppt/_rels/presentation.xml.rels": '<Relationships><Relationship Id="s1" Target="slides/slide1.xml"/></Relationships>',
            "ppt/slides/slide1.xml": """<sld><spTree>
        <sp><nvSpPr><cNvPr hidden="1"/></nvSpPr><txBody><p><r><t>Secret shape</t></r></p></txBody></sp>
        <grpSp><nvGrpSpPr><cNvPr hidden="1"/></nvGrpSpPr><sp><txBody><p><r><t>Secret group</t></r></p></txBody></sp></grpSp>
        <sp><txBody><p><r><t>Visible</t></r></p></txBody></sp></spTree></sld>""",
        }
    )
    assert [b.text for b in ParserClient().parse(payload).document.blocks] == ["Visible"]
    assert [
        b.text for b in ParserClient({"include_hidden": True}).parse(payload).document.blocks
    ] == ["Secret shape", "Secret group", "Visible"]
