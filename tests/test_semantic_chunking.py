import pytest


@pytest.mark.asyncio
async def test_semantic_boundaries_are_model_driven_and_spans_reference_original_parse():
    from knowledge_docs import ChunkOptions, DocumentClient, ProcessingContext
    from knowledge_docs.intelligence.openrouter import Embeddings
    from knowledge_docs.intelligence.semantic_chunking import SemanticChunker

    class Provider:
        async def embed_documents(self, texts, *, context):
            return Embeddings(
                vectors=[[1.0, 0.0], [1.0, 0.01], [0.0, 1.0]][: len(texts)],
                model="fixture",
                dimensions=2,
            )

    doc = DocumentClient().parse(
        b"Payment is due. Invoices are retained. Birds migrate south.", media_type="text/plain"
    )
    result = await SemanticChunker(Provider()).chunk(
        doc,
        ChunkOptions(strategy="semantic", semantic_threshold=0.8),
        context=ProcessingContext(tenant_id="t", workspace_id="w", source_policy_ref="p"),
    )
    assert len(result.chunks) == 2
    assert result.document_generation_id == doc.generation_id
    assert all(s.block_id == doc.blocks[0].block_id for c in result.chunks for s in c.spans)
    spans = [s for c in result.chunks for s in c.spans]
    assert "".join(doc.blocks[0].text[s.start : s.end] for s in spans) == doc.blocks[0].text


@pytest.mark.asyncio
async def test_semantic_sentence_view_keeps_canonical_heading_and_content_order():
    from knowledge_docs import ChunkOptions, DocumentClient, ProcessingContext
    from knowledge_docs.intelligence.openrouter import Embeddings
    from knowledge_docs.intelligence.semantic_chunking import SemanticChunker

    class Provider:
        async def embed_documents(self, texts, *, context):
            return Embeddings(vectors=[[1.0, 0.0] for _ in texts], model="fixture", dimensions=2)

    doc = DocumentClient().parse(
        b"# Payment\n\nInvoice promptly. Retain receipts. Review disputes.\n\n# Records\n\nKeep records securely.",
        media_type="text/markdown",
    )
    result = await SemanticChunker(Provider()).chunk(
        doc,
        ChunkOptions(strategy="semantic", target_chars=150, max_chars=260),
        context=ProcessingContext(tenant_id="t", workspace_id="w", source_policy_ref="p"),
    )
    lookup = {block.block_id: block for block in doc.blocks}
    orders = [
        lookup[span.block_id].reading_order for chunk in result.chunks for span in chunk.spans
    ]
    assert orders == sorted(orders)
    assert all(
        any(lookup[span.block_id].type != "heading" for span in chunk.spans)
        for chunk in result.chunks
    )
