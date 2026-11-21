import pytest

from knowledge_docs import ChunkOptions, DocumentClient, ProcessingContext
from knowledge_docs.conformance import validate_chunk_set
from knowledge_docs.intelligence.openrouter import Embeddings
from knowledge_docs.intelligence.semantic_chunking import SemanticChunker


@pytest.mark.asyncio
async def test_semantic_partial_sentence_parents_retain_canonical_blocks_and_native_sizes():
    class Provider:
        async def embed_documents(self, texts, *, context):
            return Embeddings(
                vectors=[[1.0, 0.0] if i % 2 == 0 else [0.0, 1.0] for i in range(len(texts))],
                model="fixture",
                dimensions=2,
            )

    doc = DocumentClient().parse(
        "Unicode ₹ payment is due. Birds migrate south. Keep records.".encode(),
        media_type="text/plain",
    )
    options = ChunkOptions(strategy="semantic", semantic_threshold=0.8)
    result = await SemanticChunker(Provider()).chunk(
        doc,
        options,
        context=ProcessingContext(tenant_id="t", workspace_id="w", source_policy_ref="p"),
    )
    report = validate_chunk_set(doc, result, options=options)
    assert report.valid, report.model_dump()
    assert len(result.parents) > 1
    assert all(parent.text == doc.blocks[0].text for parent in result.parents)
    assert all(
        chunk.char_count == len(chunk.display_text)
        and chunk.byte_count == len(chunk.display_text.encode())
        for chunk in result.chunks
    )
