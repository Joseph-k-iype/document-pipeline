import pytest
from document_parser import ParserConfig
from document_parser.adapters.liteparse import normalize_liteparse
from document_parser.contracts import ParserCapabilities, SourceDescriptor
from document_parser.errors import EvidenceIntegrityError
from document_parser.validation import validate


def spatial_document():
    source = SourceDescriptor(
        document_id="doc",
        source_version_id="v1",
        sha256="a" * 64,
        media_type="application/pdf",
        byte_size=1,
    )
    config = ParserConfig()
    raw = {
        "total_pages": 2,
        "pages": [
            {
                "page_num": n,
                "width": 200,
                "height": 300,
                "text_items": [{"text": f"Page {n}", "x": 10, "y": 10, "width": 90, "height": 15}],
            }
            for n in (1, 2)
        ],
    }
    doc = normalize_liteparse(raw, source, config, engine="liteparse_native", version="2.19.0")
    caps = ParserCapabilities(
        engine_id="liteparse_native",
        version="2.19.0",
        formats=["application/pdf"],
        bounding_boxes=True,
    )
    return doc, source, config, caps


def test_new_schema_reuses_page_support_and_raw_normalization_invariants():
    doc, source, config, caps = spatial_document()
    validate(doc, source, config, caps, page_count=2)
    for block in (
        doc.blocks[0].model_copy(update={"page_number": 2}),
        doc.blocks[0].model_copy(
            update={"raw_text": "different", "extensions": {"normalization": "identity"}}
        ),
    ):
        broken = doc.model_copy(update={"blocks": [block, doc.blocks[1]]})
        with pytest.raises(EvidenceIntegrityError):
            validate(broken, source, config, caps, page_count=2)


def test_unknown_schema_and_uncovered_complete_page_are_rejected():
    doc, source, config, caps = spatial_document()
    with pytest.raises(EvidenceIntegrityError):
        validate(doc.model_copy(update={"schema_version": "99.0"}), source, config, caps)
    broken = doc.model_copy(
        update={
            "pages": [doc.pages[0]],
            "blocks": [doc.blocks[0]],
            "evidence": [e for e in doc.evidence if e.page_number == 1],
        }
    )
    with pytest.raises(EvidenceIntegrityError):
        validate(broken, source, config, caps, page_count=2)
