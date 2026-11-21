"""Exercise adversarial, typed adapters through the public core facade."""

import pytest

from knowledge_docs import DocumentClient, ParseOptions
from knowledge_docs.chunking import chunk_document
from knowledge_docs.contracts import EvidenceRegion, Page, SourceSpan, TableArtifact, TableCell
from knowledge_docs.errors import EvidenceIntegrityError
from knowledge_docs.parsing import NativeTextParser, ParserRegistry


def replace_first(document, field, **updates):
    values = getattr(document, field)
    return document.model_copy(update={field: [values[0].model_copy(update=updates), *values[1:]]})


@pytest.mark.parametrize(
    "corruption",
    [
        "document",
        "generation",
        "config",
        "version",
        "evidence_source",
        "evidence_engine",
        "page",
        "region",
        "coordinate_system",
        "normalization",
        "table_block",
        "cell_evidence",
    ],
)
def test_parse_rejects_semantically_invalid_typed_plugin(corruption):
    class Plugin(NativeTextParser):
        def parse(self, payload, source, options):
            doc = super().parse(payload, source, options)
            if corruption in {"document", "generation", "config", "version"}:
                field = {
                    "document": "document_id",
                    "generation": "generation_id",
                    "config": "config_digest",
                    "version": "parser_version",
                }[corruption]
                return doc.model_copy(update={field: "stale"})
            if corruption == "evidence_source":
                return replace_first(doc, "evidence", source_version_id="another-source")
            if corruption == "evidence_engine":
                return replace_first(doc, "evidence", engine="another-engine")
            if corruption == "page":
                return replace_first(doc, "evidence", precision="page", page_number=99)
            if corruption in {"region", "coordinate_system"}:
                ev = EvidenceRegion(
                    evidence_id=doc.evidence[0].evidence_id,
                    source_version_id=source.source_version_id,
                    page_number=1,
                    precision="region",
                    bbox=(1, 1, 20, 20),
                    engine="native_text",
                    coordinate_system="displayed_top_left_pdf_points"
                    if corruption == "region"
                    else None,
                )
                return doc.model_copy(
                    update={
                        "pages": [Page(page_number=1, width_pt=10, height_pt=10)],
                        "evidence": [ev],
                    }
                )
            if corruption == "normalization":
                return replace_first(
                    doc,
                    "blocks",
                    raw_text="different raw source",
                    extensions={"normalization": "identity"},
                )
            if corruption == "cell_evidence":
                doc = replace_first(doc, "blocks", type="table")
            table = TableArtifact(
                table_id="table",
                block_id="missing" if corruption == "table_block" else doc.blocks[0].block_id,
                cells=[TableCell(row=0, column=0, text="value", evidence_refs=["missing"])],
                evidence_refs=doc.blocks[0].evidence_refs,
            )
            return doc.model_copy(update={"tables": [table]})

    registry = ParserRegistry()
    registry.register(Plugin())
    with pytest.raises(EvidenceIntegrityError):
        DocumentClient(registry=registry).parse(
            b"Grounded source.",
            media_type="text/plain",
            options=ParseOptions(strategy="native_text"),
        )


@pytest.mark.parametrize(
    "corruption",
    [
        "document",
        "source",
        "generation",
        "set_generation",
        "options",
        "unknown_span",
        "out_of_range",
        "reversed",
        "display",
        "evidence",
        "parent",
        "native_chars",
        "native_bytes",
        "embedding_budget",
        "coverage",
        "gap",
        "dependency",
        "block_ids",
    ],
)
def test_chunk_rejects_semantically_invalid_typed_plugin(corruption):
    def plugin(doc, options):
        result = chunk_document(doc, options)
        chunk = result.chunks[0]
        updates = {
            "document": {"document_id": "wrong"},
            "source": {"source_version_id": "wrong"},
            "generation": {"generation_id": "wrong"},
            "display": {"display_text": "invented"},
            "evidence": {"evidence_refs": ["missing"]},
            "parent": {"parent_id": "missing"},
            "native_chars": {"char_count": 0},
            "native_bytes": {"byte_count": 0},
            "embedding_budget": {"embedding_text": "x" * (options.max_chars + 1)},
            "dependency": {"dependencies": ["missing"]},
            "block_ids": {"block_ids": ["missing"]},
        }
        if corruption == "set_generation":
            return result.model_copy(update={"document_generation_id": "wrong"})
        if corruption == "options":
            return result.model_copy(
                update={"options": options.model_copy(update={"max_chars": 999})}
            )
        if corruption == "coverage":
            return result.model_copy(update={"covered_block_ids": []})
        if corruption in {"unknown_span", "out_of_range", "reversed", "gap"}:
            span = SourceSpan(
                block_id="missing" if corruption == "unknown_span" else doc.blocks[0].block_id,
                start=5 if corruption in {"reversed", "gap"} else 0,
                end=2
                if corruption == "reversed"
                else len(doc.blocks[0].text) + (1 if corruption == "out_of_range" else 0),
            )
            updates[corruption] = {"spans": [span]}
        return result.model_copy(update={"chunks": [chunk.model_copy(update=updates[corruption])]})

    client = DocumentClient(chunker=plugin)
    doc = client.parse("Unicode ₹ grounded source.".encode(), media_type="text/plain")
    with pytest.raises(EvidenceIntegrityError):
        client.chunk(doc)


@pytest.mark.parametrize(
    "claim, accepted",
    [
        ("engine_normalized; original-offset-map-unavailable", True),
        ("identity", False),
        ("exact", False),
    ],
)
def test_raw_normalization_requires_map_only_for_exact_correspondence(claim, accepted):
    class Plugin(NativeTextParser):
        def parse(self, payload, source, options):
            doc = super().parse(payload, source, options)
            extensions = {"normalization": claim}
            if claim == "exact":
                extensions["exact_raw_offsets"] = True
            return replace_first(
                doc, "blocks", raw_text="Different raw spacing.", extensions=extensions
            )

    registry = ParserRegistry()
    registry.register(Plugin())
    client = DocumentClient(registry=registry)
    if accepted:
        assert client.parse(b"Canonical normalized text.", media_type="text/plain").blocks
    else:
        with pytest.raises(EvidenceIntegrityError):
            client.parse(b"Canonical normalized text.", media_type="text/plain")


def test_chunk_cannot_reference_unrelated_resolvable_parent():
    def plugin(doc, options):
        result = chunk_document(doc, options)
        unrelated = result.parents[0].model_copy(
            update={
                "parent_id": "empty",
                "text": "",
                "block_ids": [],
                "evidence_refs": [],
                "policy_refs": [],
            }
        )
        return result.model_copy(
            update={
                "parents": [*result.parents, unrelated],
                "chunks": [result.chunks[0].model_copy(update={"parent_id": "empty"})],
            }
        )

    client = DocumentClient(chunker=plugin)
    doc = client.parse(b"Grounded source.", media_type="text/plain")
    with pytest.raises(EvidenceIntegrityError):
        client.chunk(doc)


@pytest.mark.parametrize("corruption", ["empty", "unlinked_cell_precision", "source_range"])
def test_parse_requires_real_evidence_and_honest_precision(corruption):
    class Plugin(NativeTextParser):
        def parse(self, payload, source, options):
            doc = super().parse(payload, source, options)
            if corruption == "empty":
                return doc.model_copy(update={"blocks": [], "evidence": []})
            if corruption == "source_range":
                return replace_first(doc, "evidence", end=source.byte_size + 100)
            return replace_first(
                doc,
                "evidence",
                precision="cell",
                locator={"table_id": "missing", "row": 0, "column": 0},
            )

    registry = ParserRegistry()
    registry.register(Plugin())
    with pytest.raises(EvidenceIntegrityError):
        DocumentClient(registry=registry).parse(b"Grounded source.", media_type="text/plain")
