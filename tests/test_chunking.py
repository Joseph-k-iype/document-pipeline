import pytest


def test_clause_and_exception_remain_together_and_parents_exist():
    from knowledge_docs import ChunkOptions, DocumentClient

    client = DocumentClient()
    doc = client.parse(
        b"# Reporting\n\nProviders must report within 24 hours.\n\nExcept when a declared outage prevents reporting.\n\nKeep records for seven years.",
        media_type="text/markdown",
    )
    chunks = client.chunk(doc, ChunkOptions(target_chars=100, max_chars=320, parent_chars=600))
    obligation = next(c for c in chunks.chunks if "24 hours" in c.display_text)
    assert "Except when" in obligation.display_text
    assert obligation.parent_id in {p.parent_id for p in chunks.parents}
    assert set(chunks.covered_block_ids) == {b.block_id for b in doc.blocks}


def test_small_budget_splits_without_losing_source_characters():
    from knowledge_docs import ChunkOptions, DocumentClient

    client = DocumentClient()
    doc = client.parse(
        ("The provider must retain its records. " * 15).encode(), media_type="text/plain"
    )
    chunks = client.chunk(doc, ChunkOptions(target_chars=48, max_chars=64, parent_chars=400))
    assert len(chunks.chunks) > 1
    block = doc.blocks[0]
    spans = sorted(
        (s.start, s.end) for c in chunks.chunks for s in c.spans if s.block_id == block.block_id
    )
    assert spans[0][0] == 0
    assert spans[-1][1] == len(block.text)
    assert all(a[1] == b[0] for a, b in zip(spans, spans[1:], strict=False))
    assert all(c.char_count <= 64 for c in chunks.chunks)


def test_context_and_policy_do_not_become_source_quotes():
    from knowledge_docs import ChunkOptions, DocumentClient, ProcessingContext

    result = DocumentClient().process(
        b"# Notification\n\nIntroduction.\n\n## Reporting\n\nThe provider must report.",
        media_type="text/markdown",
        chunk=ChunkOptions(strategy="structural"),
        context=ProcessingContext(
            tenant_id="t1", workspace_id="w1", source_policy_ref="restricted"
        ),
    )
    chunk = next(c for c in result.chunks.chunks if "The provider must report." in c.display_text)
    assert chunk.display_text == "Reporting\n\nThe provider must report."
    assert chunk.context_prefix == "Notification"
    assert "Notification" not in chunk.display_text
    assert chunk.policy_refs == ["restricted"]


def test_invalid_budget_rejected():
    from knowledge_docs import ChunkOptions

    with pytest.raises(ValueError):
        ChunkOptions(target_chars=100, max_chars=20)


def test_sentence_strategy_splits_short_paragraph_and_preserves_whitespace():
    from knowledge_docs import ChunkOptions, DocumentClient

    client = DocumentClient()
    doc = client.parse(b"First sentence. Second sentence! Third sentence?", media_type="text/plain")
    result = client.chunk(doc, ChunkOptions(strategy="sentence"))
    assert len(result.chunks) == 3
    assert "".join(c.display_text for c in result.chunks) == doc.blocks[0].text


def test_table_rows_are_not_cut_in_half_and_headers_are_context():
    from knowledge_docs import ChunkOptions, DocumentClient, TableArtifact, TableCell

    client = DocumentClient()
    doc = client.parse(
        b"Name\tAmount\nAcme\t1,250.00\nNorthwind\t2,500.00", media_type="text/plain"
    )
    block = doc.blocks[0].model_copy(update={"type": "table"})
    cells = [
        TableCell(row=0, column=0, text="Name", is_header=True),
        TableCell(row=0, column=1, text="Amount", is_header=True),
        TableCell(row=1, column=0, text="Acme"),
        TableCell(row=1, column=1, text="1,250.00"),
        TableCell(row=2, column=0, text="Northwind"),
        TableCell(row=2, column=1, text="2,500.00"),
    ]
    doc = doc.model_copy(
        update={
            "blocks": [block],
            "tables": [TableArtifact(table_id="t", block_id=block.block_id, cells=cells)],
        }
    )
    result = client.chunk(doc, ChunkOptions(strategy="table", target_chars=15, max_chars=45))
    assert all(c.kind == "table_slice" for c in result.chunks)
    assert all("Name" in c.context_prefix for c in result.chunks)
    assert any("1,250.00" in c.display_text for c in result.chunks)
    assert all(c.char_count <= 45 for c in result.chunks)
    assert "".join(c.display_text for c in result.chunks) == block.text


def test_headings_have_exact_source_coverage_even_without_context_prefixes():
    from knowledge_docs import ChunkOptions, DocumentClient

    client = DocumentClient()
    doc = client.parse(
        b"# Heading\n\nActual content.\n\n# Second\n\nMore content.", media_type="text/markdown"
    )
    chunks = client.chunk(doc, ChunkOptions(contextual_prefix=False))
    for block in doc.blocks:
        spans = sorted(
            (s.start, s.end)
            for chunk in chunks.chunks
            for s in chunk.spans
            if s.block_id == block.block_id
        )
        assert spans[0][0] == 0 and spans[-1][1] == len(block.text)
        assert all(left[1] == right[0] for left, right in zip(spans, spans[1:], strict=False))


def test_exception_across_pages_is_linked_without_breaking_page_strategy():
    from knowledge_docs import ChunkOptions, DocumentClient

    client = DocumentClient()
    doc = client.parse(
        b"Providers retain records.\n\nExcept when a lawful hold applies.", media_type="text/plain"
    )
    doc = doc.model_copy(
        update={
            "blocks": [
                b.model_copy(update={"page_number": i + 1}) for i, b in enumerate(doc.blocks)
            ]
        }
    )
    # Test the native packing function directly; by_page registry requires real page DTOs.
    from knowledge_docs.chunking import chunk_document

    result = chunk_document(doc, ChunkOptions(strategy="by_page"))
    assert len(result.chunks) == 2
    assert result.chunks[1].chunk_id in result.chunks[0].dependencies
    assert all(
        len({doc.blocks[int(s.block_id == doc.blocks[1].block_id)].page_number for s in c.spans})
        == 1
        for c in result.chunks
    )


@pytest.mark.parametrize(
    "strategy",
    [
        "hybrid",
        "structural",
        "by_title",
        "sentence",
        "recursive",
        "clause",
        "parent_child",
        "table",
        "sliding_window",
    ],
)
def test_short_section_headings_stay_with_following_content_without_reordering_source(strategy):
    from knowledge_docs import ChunkOptions, DocumentClient

    client = DocumentClient()
    doc = client.parse(
        b"# Payment controls\n\n## Invoices\n\nInvoice within thirty days. Retain the receipt.\n\n## Exceptions\n\nExcept during a declared outage.",
        media_type="text/markdown",
    )
    options = ChunkOptions(strategy=strategy, target_chars=150, max_chars=260, parent_chars=600)
    result = client.chunk(doc, options)
    blocks = {block.block_id: block for block in doc.blocks}
    assert all(
        any(blocks[span.block_id].type != "heading" for span in chunk.spans)
        for chunk in result.chunks
    )
    ordered_spans = [span for chunk in result.chunks for span in chunk.spans]
    assert [blocks[span.block_id].reading_order for span in ordered_spans] == sorted(
        blocks[span.block_id].reading_order for span in ordered_spans
    )
    assert set(result.covered_block_ids) == set(blocks)
    assert result.options == options
    parent_orders = [
        min(blocks[bid].reading_order for bid in parent.block_ids) for parent in result.parents
    ]
    assert parent_orders == sorted(parent_orders)


def test_table_rows_form_coherent_bounded_slices_instead_of_one_chunk_per_cell_row():
    from knowledge_docs import ChunkOptions, DocumentClient, TableArtifact, TableCell

    client = DocumentClient()
    doc = client.parse(
        "Item\tRetention\nInvoice\tSeven years\nReceipt\tSeven years\n合同\t十年".encode(),
        media_type="text/plain",
    )
    block = doc.blocks[0].model_copy(update={"type": "table"})
    doc = doc.model_copy(
        update={
            "blocks": [block],
            "tables": [
                TableArtifact(
                    table_id="retention",
                    block_id=block.block_id,
                    cells=[
                        TableCell(row=0, column=0, text="Item", is_header=True),
                        TableCell(row=0, column=1, text="Retention", is_header=True),
                    ],
                )
            ],
        }
    )
    result = client.chunk(doc, ChunkOptions(strategy="table", target_chars=100, max_chars=180))
    assert len(result.chunks) == 1
    assert result.chunks[0].display_text == block.text
    assert result.chunks[0].kind == "table_slice"
    assert "Item | Retention" in result.chunks[0].context_prefix
    assert result.chunks[0].byte_count == len(block.text.encode())


def test_canonical_reading_order_controls_chunk_and_parent_order():
    from knowledge_docs import ChunkOptions, DocumentClient

    client = DocumentClient()
    doc = client.parse(
        b"First requirement.\n\nSecond requirement.\n\nThird requirement.", media_type="text/plain"
    )
    shuffled = doc.model_copy(update={"blocks": [doc.blocks[2], doc.blocks[0], doc.blocks[1]]})
    result = client.chunk(shuffled, ChunkOptions(strategy="hybrid"))
    assert (
        result.chunks[0].display_text
        == "First requirement.\n\nSecond requirement.\n\nThird requirement."
    )
    assert result.parents[0].block_ids == [block.block_id for block in doc.blocks]


def test_heading_association_respects_hard_budget_and_reports_retained_source_heading():
    from knowledge_docs import ChunkOptions, DocumentClient

    client = DocumentClient()
    doc = client.parse(b"# Retention\n\n" + b"A" * 90, media_type="text/markdown")
    result = client.chunk(
        doc,
        ChunkOptions(strategy="structural", target_chars=60, max_chars=64, contextual_prefix=False),
    )
    heading = result.chunks[0]
    assert heading.display_text == "Retention"
    assert heading.dependencies
    assert "heading_separated_by_budget" in heading.annotations["diagnostics"]
    assert all(len(chunk.embedding_text) <= 64 for chunk in result.chunks)
    assert set(result.covered_block_ids) == {block.block_id for block in doc.blocks}


def test_genuine_terminal_heading_is_preserved_with_a_clear_coverage_diagnostic():
    from knowledge_docs import ChunkOptions, DocumentClient

    doc = DocumentClient().parse(b"Completed section.\n\n# Appendix", media_type="text/markdown")
    result = DocumentClient().chunk(doc, ChunkOptions(strategy="structural"))
    heading = next(chunk for chunk in result.chunks if chunk.display_text == "Appendix")
    assert "heading_without_following_content" in heading.annotations["diagnostics"]


def test_table_strategy_reports_missing_structure_without_discarding_source():
    from knowledge_docs import ChunkOptions, DocumentClient

    doc = DocumentClient().parse(
        b"Name | Retention\n--- | ---\nInvoice | Seven years", media_type="text/markdown"
    )
    result = DocumentClient().chunk(doc, ChunkOptions(strategy="table"))
    assert result.chunks[0].display_text == doc.blocks[0].text
    assert "table_structure_unavailable" in result.chunks[0].annotations["diagnostics"]
    assert result.covered_block_ids == [doc.blocks[0].block_id]


def test_page_strategy_associates_headings_on_their_page_and_diagnoses_cross_page_headings():
    from knowledge_docs import ChunkOptions, DocumentClient, Page

    client = DocumentClient()
    doc = client.parse(
        b"# Payments\n\nPay promptly.\n\n# Records\n\nKeep invoices.", media_type="text/markdown"
    )
    blocks = [
        block.model_copy(update={"page_number": 1 if index < 3 else 2})
        for index, block in enumerate(doc.blocks)
    ]
    doc = doc.model_copy(
        update={
            "blocks": blocks,
            "pages": [Page(page_number=number, width_pt=600, height_pt=800) for number in [1, 2]],
        }
    )
    result = client.chunk(doc, ChunkOptions(strategy="by_page"))
    lookup = {block.block_id: block for block in blocks}
    assert all(
        len({lookup[span.block_id].page_number for span in chunk.spans}) == 1
        for chunk in result.chunks
    )
    assert result.chunks[0].display_text == "Payments\n\nPay promptly."
    heading = next(chunk for chunk in result.chunks if chunk.display_text == "Records")
    assert "heading_separated_by_page" in heading.annotations["diagnostics"]
    assert heading.dependencies


def test_recursive_passages_prefer_a_complete_sentence_to_later_arbitrary_whitespace():
    from knowledge_docs import ChunkOptions, DocumentClient

    doc = DocumentClient().parse(
        b"Suppliers must invoice promptly. Retain receipts for the complete statutory retention period.",
        media_type="text/plain",
    )
    result = DocumentClient().chunk(
        doc, ChunkOptions(strategy="recursive", target_chars=60, max_chars=64)
    )
    assert result.chunks[0].display_text == "Suppliers must invoice promptly. "
    assert "".join(chunk.display_text for chunk in result.chunks) == doc.blocks[0].text


def test_protected_clause_split_reports_budget_limit_and_retains_exception_links():
    from knowledge_docs import ChunkOptions, DocumentClient

    doc = DocumentClient().parse(
        b"Suppliers retain receipts for seven years.\n\nExcept when a lawful hold requires longer retention.",
        media_type="text/plain",
    )
    result = DocumentClient().chunk(
        doc, ChunkOptions(strategy="clause", target_chars=48, max_chars=64, contextual_prefix=False)
    )
    assert all(chunk.dependencies for chunk in result.chunks)
    assert all(
        "protected_clause_split_by_budget" in chunk.annotations["diagnostics"]
        for chunk in result.chunks
    )
    assert set(result.covered_block_ids) == {block.block_id for block in doc.blocks}


def test_oversized_unicode_table_row_keeps_exact_spans_and_reports_required_split():
    from knowledge_docs import ChunkOptions, DocumentClient, TableArtifact, TableCell

    client = DocumentClient()
    doc = client.parse(
        ("Name\t金额\n合同\t" + "一二三四五六七八九十" * 8).encode(), media_type="text/plain"
    )
    block = doc.blocks[0].model_copy(update={"type": "table"})
    doc = doc.model_copy(
        update={
            "blocks": [block],
            "tables": [
                TableArtifact(
                    table_id="amounts",
                    block_id=block.block_id,
                    cells=[
                        TableCell(row=0, column=0, text="Name", is_header=True),
                        TableCell(row=0, column=1, text="金额", is_header=True),
                    ],
                )
            ],
        }
    )
    options = ChunkOptions(strategy="table", target_chars=100, max_chars=160, max_bytes=84)
    result = client.chunk(doc, options)
    assert "".join(chunk.display_text for chunk in result.chunks) == block.text
    assert all(len(chunk.embedding_text.encode()) <= 84 for chunk in result.chunks)
    assert any(
        "table_row_split_by_hard_budget" in chunk.annotations.get("diagnostics", [])
        for chunk in result.chunks
    )
    assert all(
        block.text[span.start : span.end] == chunk.display_text
        for chunk in result.chunks
        for span in chunk.spans
    )
