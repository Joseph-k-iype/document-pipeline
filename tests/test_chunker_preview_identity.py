import pytest
from test_open_knowledge_product import prepared

from knowledge_docs.contracts import ChunkOptions
from knowledge_docs.errors import ConflictError
from knowledge_docs.strategies import ChunkStrategy


@pytest.mark.asyncio
async def test_provider_change_invalidates_cached_preview_and_old_activation(tmp_path):
    from knowledge_docs.chunking import chunk_document

    runtime, _, actor, job = prepared(tmp_path, consent=False)

    class Provider:
        version = "1"

        def cache_identity(self):
            return {"provider": "public-test-planner", "version": self.version}

        def __call__(self, document, options):
            return chunk_document(
                document,
                options,
                range_planner=lambda text, chars, byte_budget: [(0, len(text))] if text else [],
                planner_identity=self.cache_identity(),
            )

    provider = Provider()
    runtime.client.chunk_registry.register(
        ChunkStrategy(
            id="public-test-planner",
            label="Test planner",
            category="Language",
            description="Versioned public extension",
        ),
        provider,
    )
    options = ChunkOptions(strategy="public-test-planner").model_dump()
    first = await runtime.preview_chunks(job["document_id"], options, actor)
    assert (await runtime.preview_chunks(job["document_id"], options, actor))["id"] == first["id"]
    provider.version = "2"
    second = await runtime.preview_chunks(job["document_id"], options, actor)
    assert second["id"] != first["id"]
    assert second["chunks"]["generation_id"] != first["chunks"]["generation_id"]
    with pytest.raises(ConflictError, match="version or configuration changed"):
        runtime.activate_chunks(job["document_id"], first["id"], actor)
    runtime.activate_chunks(job["document_id"], second["id"], actor)
