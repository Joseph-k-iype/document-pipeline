from types import SimpleNamespace as N

import pytest
from document_parser import ParserConfig
from document_parser.adapters.anydoc import normalize_anydoc
from document_parser.adapters.liteparse import normalize_liteparse
from document_parser.contracts import SourceDescriptor
from document_parser.errors import EvidenceIntegrityError


def source(media="application/pdf"):
    return SourceDescriptor(
        document_id="doc:1",
        source_version_id="source:v1",
        sha256="a" * 64,
        media_type=media,
        byte_size=1,
    )


def test_anydoc_merged_grid_keeps_strings_without_inventing_source_cells():
    origin = N(
        kind="cell",
        cell=N(
            blocks=[N(kind="paragraph", content=[N(kind="text", text="001.20")])],
            row_span=1,
            col_span=2,
        ),
    )
    raw = N(
        blocks=[N(kind="table", table=N(grid=[[origin, N(kind="covered")]], header_rows=1))],
        notes=[],
        assets=[],
    )
    doc = normalize_anydoc(raw, source("office"), ParserConfig(), version="0.2.5")
    assert doc.tables[0].cells[0].text == "001.20"
    assert doc.tables[0].cells[0].column_span == 2
    assert doc.evidence[0].precision == "document"
    assert doc.evidence[0].bbox is None


def test_liteparse_maps_regions_tables_and_missing_pages():
    raw = {
        "total_pages": 2,
        "page_errors": [],
        "pages": [
            {
                "page_num": 1,
                "width": 612,
                "height": 792,
                "text_items": [{"text": "001.20", "x": 10, "y": 20, "width": 80, "height": 12}],
                "blocks": [
                    {
                        "kind": "table",
                        "bbox": {"x": 10, "y": 20, "width": 80, "height": 12},
                        "text_item_indices": [0],
                        "header": [],
                        "rows": [
                            [
                                {
                                    "text": "001.20",
                                    "bbox": {"x": 10, "y": 20, "width": 80, "height": 12},
                                }
                            ]
                        ],
                    }
                ],
            }
        ],
    }
    doc = normalize_liteparse(
        raw, source(), ParserConfig(), engine="liteparse_native", version="2.19.0"
    )
    assert doc.quality.status == "partial"
    assert doc.tables[0].cells[0].text == "001.20"
    assert doc.evidence[0].bbox == (10, 20, 90, 32)
    assert doc.blocks[0].page_number == 1
    assert any(f.code == "uncovered_page" for f in doc.quality.findings)


def test_liteparse_rejects_unverifiable_geometry():
    raw = {
        "total_pages": 1,
        "pages": [
            {
                "page_num": 1,
                "width": 100,
                "height": 100,
                "text_items": [],
                "blocks": [
                    {
                        "kind": "paragraph",
                        "text": "Bad",
                        "bbox": {"x": 90, "y": 10, "width": 50, "height": 10},
                    }
                ],
            }
        ],
    }
    with pytest.raises(EvidenceIntegrityError):
        normalize_liteparse(
            raw, source(), ParserConfig(), engine="liteparse_native", version="2.19.0"
        )


def test_anydoc_lists_and_asset_references_survive_normalization():
    inline = N(kind="image", alt="Logo", source=N(kind="asset", asset_id=0))
    raw = N(
        blocks=[
            N(
                kind="list",
                list=N(
                    marker="decimal",
                    start=3,
                    items=[
                        N(
                            blocks=[N(kind="paragraph", content=[N(kind="text", text="First")])],
                            marker_label=None,
                        ),
                        N(blocks=[N(kind="paragraph", content=[inline])], marker_label=None),
                    ],
                ),
            )
        ],
        notes=[],
        assets=[
            N(id=0, media_type="image/png", origin_part="word/media/image1.png", data=b"asset")
        ],
    )
    doc = normalize_anydoc(raw, source("office"), ParserConfig(), version="0.2.5")
    assert [b.type for b in doc.blocks] == ["list_item", "list_item"]
    assert (
        doc.evidence[0].locator["parser_output_path"]
        != doc.evidence[1].locator["parser_output_path"]
    )
    assert doc.blocks[0].extensions["list_start"] == 3
    assert doc.blocks[1].extensions["asset_refs"] == [doc.extensions["assets"][0]["asset_ref"]]
