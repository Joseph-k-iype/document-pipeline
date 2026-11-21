"""Read-only document structure and citation annotations retain source offsets."""

from knowledge_docs import DocumentClient
from knowledge_docs.structure import inspect_structure


def source(text):
    return DocumentClient().parse(text.encode(), media_type="text/markdown")


def test_sections_and_inline_citations_are_distinct_from_bibliography_entries():
    document = source(
        "# Findings\n\n😀 Lewis et al. [2020] compared methods. See [1, 2].\n\n"
        "# References\n\n[1] Patrick Lewis et al. 2020. Retrieval augmented generation.\n\n"
        "[2] Mei Wang. 2021. Document research.\n\n# Appendix A\n\nMore details."
    )
    result = inspect_structure(document)
    assert result.generation_id == document.generation_id
    assert result.algorithm == "document-structure-native-v1"
    assert [section.role for section in result.sections] == ["body", "references", "appendix"]
    assert [section.title for section in result.sections] == [
        "Findings",
        "References",
        "Appendix A",
    ]
    body = result.blocks[1]
    assert body.role == "paragraph"
    assert [citation.text for citation in body.citations] == ["Lewis et al. [2020]", "[1, 2]"]
    assert body.citations[0].start == 2  # Python Unicode offset, emoji counts once.
    for citation in body.citations:
        block = next(block for block in document.blocks if block.block_id == body.block_id)
        assert block.text[citation.start : citation.end] == citation.text
        assert citation.status == "matched"
    assert len(body.citations[0].target_block_ids) == 1
    assert len(body.citations[1].target_block_ids) == 2
    entries = [block for block in result.blocks if block.role == "reference_entry"]
    assert len(entries) == 2
    assert all(not block.citations for block in entries)
    assert inspect_structure(document) == result


def test_unresolved_citations_are_detected_without_fabricated_reference_links():
    document = source("# Notes\n\nSmith (2022) and [7] describe this. The score is [2024].")
    result = inspect_structure(document)
    citations = result.blocks[1].citations
    assert [citation.text for citation in citations] == ["Smith (2022)", "[7]"]
    assert all(
        citation.status == "detected" and not citation.target_block_ids for citation in citations
    )
    assert "[2024]" not in [citation.text for citation in citations]


def test_reading_order_repeated_headings_and_citation_budget_are_explicit():
    document = source("# Results\n\nSee [1] and [2].\n\n# Results\n\nSee [3].")
    result = inspect_structure(document, max_citations=1)
    assert len({section.id for section in result.sections}) == 2
    assert len(result.sections) == 2
    assert sum(len(block.citations) for block in result.blocks) == 1
    assert result.complete is False
    assert any(
        "citation" in diagnostic.lower() and "budget" in diagnostic.lower()
        for diagnostic in result.diagnostics
    )
    assert result.sections[0].block_ids == [block.block_id for block in document.blocks[:2]]


def test_ambiguous_author_year_does_not_claim_a_bibliography_match():
    result = inspect_structure(
        source(
            "# Findings\n\n(Lewis, 2020).\n\n# References\n\n"
            "Lewis. 2020. First paper.\n\nLewis. 2020. Another paper."
        )
    )
    citation = result.blocks[1].citations[0]
    assert citation.text == "(Lewis, 2020)"
    assert citation.status == "detected"
    assert citation.target_block_ids == []


def test_tables_and_code_are_not_scanned_as_prose_and_doi_is_exact():
    document = source(
        "# Notes\n\nSee doi:10.1234/research.2020 for details.\n\n````\narray = [1, 2]\n````"
    )
    code = document.blocks[-1].model_copy(update={"type": "code"})
    document = document.model_copy(update={"blocks": [*document.blocks[:-1], code]})
    result = inspect_structure(document)
    assert result.blocks[1].citations[0].text == "doi:10.1234/research.2020"
    assert result.blocks[1].citations[0].kind == "doi"
    assert result.blocks[-1].citations == []


def test_doi_parentheses_are_preserved_but_prose_punctuation_is_not():
    document = source("# Notes\n\nSee (https://doi.org/10.1234/item(2020)).")
    result = inspect_structure(document)
    assert result.blocks[1].citations[0].text == "https://doi.org/10.1234/item(2020)"


def test_partial_structure_budgets_keep_all_annotations_exact():
    document = source("# Findings\n\nSee [1].\n\nMore [2].")
    by_blocks = inspect_structure(document, max_blocks=2)
    assert by_blocks.complete is False and len(by_blocks.blocks) == 2
    assert any("block budget" in message.lower() for message in by_blocks.diagnostics)
    by_text = inspect_structure(document, max_text_chars=1)
    assert by_text.complete is False
    assert not any(block.citations for block in by_text.blocks)
    assert any("text budget" in message.lower() for message in by_text.diagnostics)
