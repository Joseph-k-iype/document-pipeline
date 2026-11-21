import pytest

from knowledge_docs import ParseOptions
from knowledge_docs.contracts import SourceDescriptor


def source():
    return SourceDescriptor(
        document_id="d",
        source_version_id="s",
        sha256="s",
        media_type="application/pdf",
        byte_size=1,
    )


def test_docling_normalization_preserves_table_strings_and_bottom_left_geometry():
    from knowledge_docs.adapters.parsers import normalize_docling

    export = {
        "pages": {"1": {"size": {"width": 600, "height": 800}}},
        "body": {"children": [{"$ref": "#/texts/0"}, {"$ref": "#/tables/0"}]},
        "texts": [
            {
                "self_ref": "#/texts/0",
                "label": "section_header",
                "text": "Terms",
                "orig": "Terms",
                "prov": [
                    {
                        "page_no": 1,
                        "bbox": {
                            "l": 20,
                            "t": 760,
                            "r": 200,
                            "b": 730,
                            "coord_origin": "BOTTOMLEFT",
                        },
                    }
                ],
            }
        ],
        "tables": [
            {
                "self_ref": "#/tables/0",
                "label": "table",
                "prov": [
                    {
                        "page_no": 1,
                        "bbox": {
                            "l": 20,
                            "t": 700,
                            "r": 400,
                            "b": 600,
                            "coord_origin": "BOTTOMLEFT",
                        },
                    }
                ],
                "data": {
                    "table_cells": [
                        {
                            "text": "Amount (USD)",
                            "start_row_offset_idx": 0,
                            "start_col_offset_idx": 0,
                            "column_header": True,
                        },
                        {"text": "1,250.00", "start_row_offset_idx": 1, "start_col_offset_idx": 0},
                    ]
                },
            }
        ],
    }
    doc = normalize_docling(
        export,
        source(),
        ParseOptions(require_regions=True, require_tables=True),
        version="fixture-1",
    )
    assert doc.evidence[0].bbox == (20, 40, 200, 70)
    assert doc.evidence[0].coordinate_system == "displayed_top_left_pdf_points"
    assert doc.tables[0].cells[1].text == "1,250.00"
    assert doc.blocks[1].text == "Amount (USD)\n1,250.00"
    assert doc.blocks[1].section_path == ["Terms"]


def test_unconfigured_structured_parser_never_downloads_models():
    from knowledge_docs.adapters.parsers import DoclingParser
    from knowledge_docs.errors import EngineUnavailableError

    with pytest.raises(EngineUnavailableError):
        DoclingParser().parse(b"%PDF-", source(), ParseOptions())


def test_docling_document_index_preserves_canonical_table_identity():
    """BCBS PDFs export the contents table as a TableItem/document_index."""
    from knowledge_docs.adapters.parsers import normalize_docling
    from knowledge_docs.conformance import validate_document_artifact

    options = ParseOptions(require_tables=True)
    export = {
        "pages": {"1": {"size": {"width": 600, "height": 800}}},
        "body": {"children": [{"$ref": "#/tables/0"}]},
        "tables": [
            {
                "self_ref": "#/tables/0",
                "label": "document_index",
                "prov": [{"page_no": 1}],
                "data": {
                    "table_cells": [
                        {"text": "Principles", "start_row_offset_idx": 0, "start_col_offset_idx": 0}
                    ]
                },
            }
        ],
    }
    doc = normalize_docling(export, source(), options, version="real-document-regression")
    validate_document_artifact(doc, source=source(), requirements=options).raise_for_errors()
    assert doc.blocks[0].type == "table"
    assert doc.blocks[0].extensions["engine_label"] == "document_index"
    assert doc.tables[0].block_id == doc.blocks[0].block_id
    assert doc.tables[0].cells[0].text == "Principles"


def test_unstructured_missing_region_cannot_claim_exact_highlight():
    from knowledge_docs.adapters.parsers import normalize_unstructured
    from knowledge_docs.errors import EvidenceIntegrityError

    elements = [
        {"type": "NarrativeText", "text": "Actual paragraph", "metadata": {"page_number": 1}}
    ]
    doc = normalize_unstructured(
        elements, source(), ParseOptions(), version="fixture-1", pages={1: (600, 800)}
    )
    assert doc.evidence[0].precision == "page"
    assert doc.evidence[0].bbox is None
    with pytest.raises(EvidenceIntegrityError):
        normalize_unstructured(
            elements,
            source(),
            ParseOptions(require_regions=True),
            version="fixture-1",
            pages={1: (600, 800)},
        )


def test_mineru_v4_has_honest_page_evidence_and_exact_table_cells():
    from knowledge_docs.adapters.parsers import normalize_mineru
    from knowledge_docs.errors import EvidenceIntegrityError

    export = {
        "metadata": {"producer": {"name": "mineru", "version": "4.0.0"}},
        "pages": [
            {
                "page_idx": 0,
                "blocks": [
                    {"type": "text", "content": "Hello MinerU"},
                    {
                        "type": "table",
                        "content": '<table><tr><th rowspan="2">Unit</th><th>Amount</th></tr><tr><td>1,250.00</td></tr></table>',
                    },
                ],
            }
        ],
    }
    doc = normalize_mineru(export, source(), ParseOptions(), version="4.0.0", pages={1: (600, 800)})
    assert doc.parser_id == "mineru"
    assert doc.evidence[0].precision == "page"
    assert doc.tables[0].cells[-1].column == 1
    assert doc.tables[0].cells[-1].text == "1,250.00"
    with pytest.raises(EvidenceIntegrityError):
        normalize_mineru(
            export,
            source(),
            ParseOptions(require_regions=True),
            version="4.0.0",
            pages={1: (600, 800)},
        )


def test_marker_json_scales_actual_geometry_and_drops_html_markup():
    from knowledge_docs.adapters.parsers import normalize_marker

    export = {
        "children": [
            {
                "block_type": "Page",
                "bbox": [0, 0, 1200, 1600],
                "children": [
                    {
                        "id": "/page/0/Text/0",
                        "block_type": "Text",
                        "html": "<p>Exact &amp; grounded.</p>",
                        "bbox": [40, 80, 400, 160],
                    }
                ],
            }
        ]
    }
    doc = normalize_marker(
        export,
        source(),
        ParseOptions(require_regions=True),
        version="fixture-json-v1",
        pages={1: (600, 800)},
    )
    assert doc.evidence[0].bbox == (20, 40, 200, 80)
    assert doc.blocks[0].text == "Exact & grounded."
