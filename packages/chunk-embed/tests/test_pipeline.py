import pytest


@pytest.mark.asyncio
async def test_pipeline_links_source_chunks_vectors_and_one_run():
    from chunk_embed import (
        ChunkEmbeddingPipeline,
        ChunkingClient,
        EmbeddingClient,
        GovernancePolicy,
    )
    from chunk_embed.provenance import ExecutionContext

    class Provider:
        async def aembed(self, texts, **kwargs):
            return {
                "model": "fixture",
                "data": [{"index": i, "embedding": [1.0, float(i + 1)]} for i in range(len(texts))],
            }

    embeddings = EmbeddingClient(
        {"provider": "gateway", "base_url": "http://fixture/v1", "model": "fixture"},
        provider=Provider(),
        policy=GovernancePolicy(remote_processing_consent=True),
    )
    pipeline = ChunkEmbeddingPipeline(ChunkingClient({"strategy": "sentence"}), embeddings)
    result = await pipeline.aprocess(
        "First. Second!", context=ExecutionContext(run_id="pipeline-run")
    )
    assert len(result.embeddings.vectors) == len(result.chunking.chunk_set.chunks) == 2
    assert result.provenance.context.run_id == "pipeline-run"
    assert result.provenance.section_fingerprints
    assert any(e.relation == "embedded_as" for e in result.provenance.edges)


@pytest.mark.asyncio
async def test_pipeline_policy_denies_semantic_disclosure_before_any_call():
    from chunk_embed import (
        ChunkEmbeddingPipeline,
        ChunkingClient,
        EmbeddingClient,
        GovernancePolicy,
    )
    from chunk_embed.errors import GovernanceError

    class Provider:
        calls = 0

        async def aembed(self, texts, **kwargs):
            self.calls += 1
            return {
                "model": "fixture",
                "data": [{"index": i, "embedding": [1.0, 1.0]} for i in range(len(texts))],
            }

    provider = Provider()
    client = EmbeddingClient(
        {"provider": "gateway", "base_url": "http://fixture/v1", "model": "fixture"},
        provider=provider,
        policy=GovernancePolicy(remote_processing_consent=True),
    )
    pipeline = ChunkEmbeddingPipeline(
        ChunkingClient({"strategy": "semantic"}, embeddings=client), client
    )
    with pytest.raises(GovernanceError):
        await pipeline.aprocess(
            "First. Second.", policy=GovernancePolicy(remote_processing_consent=False)
        )
    assert provider.calls == 0


@pytest.mark.asyncio
async def test_pipeline_chunks_retain_one_parent_run_item_even_with_identical_vectors():
    from chunk_embed import (
        ChunkEmbeddingPipeline,
        ChunkingClient,
        EmbeddingClient,
        GovernancePolicy,
    )

    class Provider:
        async def aembed(self, texts, **kwargs):
            return {
                "model": "fixture",
                "data": [{"index": i, "embedding": [1.0, 1.0]} for i in range(len(texts))],
            }

    embeddings = EmbeddingClient(
        {"provider": "gateway", "base_url": "http://fixture/v1", "model": "fixture"},
        provider=Provider(),
        policy=GovernancePolicy(remote_processing_consent=True),
    )
    result = await ChunkEmbeddingPipeline(
        ChunkingClient({"strategy": "sentence"}), embeddings
    ).aprocess("One. Two.")
    parent = result.chunking.provenance.run_items[-1]
    assert {item["run_item_id"] for item in result.embeddings.items} == {parent.id}
    assert len({item["embedding_id"] for item in result.embeddings.items}) == 2
    assert result.provenance.run_items == (parent,)
