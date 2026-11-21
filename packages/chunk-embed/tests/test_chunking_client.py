import pytest


def test_standalone_chunking_preserves_native_source_and_has_audit_context():
    from chunk_embed import ChunkConfig, ChunkingClient

    source = "First sentence.  汉字 😀\nSecond sentence!"
    client = ChunkingClient(
        ChunkConfig(
            strategy="fixed_character",
            target_chars=7,
            max_chars=10,
            max_bytes=20,
            contextual_prefix=False,
        )
    )
    result = client.chunk(source)
    assert "".join(c.display_text for c in result.chunk_set.chunks) == source
    assert all(len(c.embedding_text.encode()) <= 20 for c in result.chunk_set.chunks)
    assert result.provenance.context.run_id
    assert result.resolved_config.strategy == "fixed_character"
    assert result.fingerprint
    assert result.provenance.section_fingerprints


def test_execution_identity_does_not_change_content_generation():
    from chunk_embed import ChunkingClient, ExecutionContext

    client = ChunkingClient()
    a = client.chunk("Original text.", context=ExecutionContext(run_id="a"))
    b = client.chunk("Original text.", context=ExecutionContext(run_id="b"))
    assert a.chunk_set.generation_id == b.chunk_set.generation_id
    assert a.provenance.context.run_id != b.provenance.context.run_id


def test_sentence_window_embeds_central_source_only_and_tracks_window_spans():
    from chunk_embed import ChunkConfig, ChunkingClient

    result = ChunkingClient(ChunkConfig(strategy="sentence_window")).chunk("One. Two! Three?")
    chunks = result.chunk_set.chunks
    assert [c.embedding_text for c in chunks] == ["One. ", "Two! ", "Three?"]
    assert chunks[1].annotations["retrieval_window"]["text"] == "One. Two! Three?"
    assert len(chunks[1].annotations["retrieval_window"]["spans"]) == 3
    assert result.resolved_config.window_sentences == 1


def test_empty_text_is_empty_result_not_fabricated_evidence():
    from chunk_embed import ChunkingClient

    result = ChunkingClient().chunk("")
    assert result.chunk_set.chunks == []
    assert result.provenance.completeness != "complete"


@pytest.mark.asyncio
async def test_batch_stream_is_ordered_and_preserves_failures():
    from chunk_embed import ChunkingClient

    items = [item async for item in ChunkingClient().aiter_chunk(["First.", object(), "Third."])]
    assert [i.index for i in items] == [0, 1, 2]
    assert items[0].result and items[1].error and items[2].result


@pytest.mark.asyncio
async def test_semantic_client_accepts_sdk_async_embedding_client():
    import json

    import httpx
    from chunk_embed import ChunkingClient, EmbeddingClient, GovernancePolicy
    from chunk_embed.embeddings import EmbeddingConfig
    from chunk_embed.providers import HTTPProvider

    config = EmbeddingConfig(dimensions=2)

    def response(request):
        texts = json.loads(request.content)["input"]
        return httpx.Response(
            200,
            json={
                "data": [{"index": i, "embedding": [1.0, float(i + 1)]} for i in range(len(texts))]
            },
        )

    embeddings = EmbeddingClient(
        config,
        provider=HTTPProvider(config, transport=httpx.MockTransport(response)),
        policy=GovernancePolicy(remote_processing_consent=True),
    )
    result = await ChunkingClient({"strategy": "semantic"}, embeddings=embeddings).achunk(
        "First. Second."
    )
    assert result.chunk_set.chunks


@pytest.mark.asyncio
async def test_rejected_semantic_failure_history_preserves_the_original_error():
    from chunk_embed import ChunkingClient
    from chunk_embed.errors import ProviderError
    from chunk_embed.provenance import AuditEvent, ProvenanceBundle

    event = AuditEvent(id="conflicting-history", run_id="producer", event_type="original")
    invalid = ProvenanceBundle(events=(event, event.model_copy(update={"event_type": "changed"})))

    class FailedEmbeddings:
        def embed_documents(self, *args, **kwargs):
            raise AssertionError("Async execution expected")

        async def aembed_documents(self, *args, **kwargs):
            raise ProviderError("Embedding failed", provenance=invalid)

    with pytest.raises(ProviderError) as failure:
        await ChunkingClient({"strategy": "semantic"}, embeddings=FailedEmbeddings()).achunk(
            "First. Second."
        )
    assert failure.value.provenance.status == "failed"
    assert all(e.id != event.id for e in failure.value.provenance.events)
    assert any(
        e.event_type == "provenance.import.rejected" for e in failure.value.provenance.events
    )


def test_chunking_preserves_upstream_records_and_rejects_mismatched_staged_bytes():
    from chunk_embed import ChunkDocument, ChunkingClient
    from chunk_embed.errors import GovernanceError
    from chunk_embed.provenance import ProvenanceBundle, StagedObject

    upstream = ProvenanceBundle(
        records=(
            StagedObject(
                source_object_id="object", expected_sha256="a" * 64, actual_sha256="b" * 64
            ),
        )
    )
    doc = ChunkDocument.from_text("Original.")
    data = doc.model_dump()
    data["provenance"] = upstream
    with pytest.raises(GovernanceError) as error:
        ChunkingClient().chunk(data)
    assert error.value.provenance.staged_objects[0].verification_status == "mismatch"


def test_batch_child_runs_preserve_trusted_parent_scope():
    from chunk_embed import ChunkingClient, ExecutionContext

    parent = ExecutionContext(
        tenant_id="tenant", actor_id="actor", ingestion_id="intake", run_id="batch"
    )
    results = list(ChunkingClient().iter_chunk(["One.", "Two."], context=parent))
    runs = [item.result.provenance.context for item in results]
    assert len({ctx.run_id for ctx in runs}) == 2
    assert all(
        ctx.parent_run_id == "batch"
        and ctx.tenant_id == "tenant"
        and ctx.actor_id == "actor"
        and ctx.ingestion_id == "intake"
        for ctx in runs
    )


@pytest.mark.asyncio
async def test_failed_semantic_stage_retains_successful_and_failed_child_attempts():
    from chunk_embed import ChunkingClient, EmbeddingClient, GovernancePolicy
    from chunk_embed.errors import ProviderError

    class Provider:
        calls = 0

        async def aembed(self, texts, **kwargs):
            self.calls += 1
            if self.calls == 2:
                raise ProviderError("unavailable")
            return {
                "model": "fixture",
                "data": [{"index": i, "embedding": [1.0, 1.0]} for i in range(len(texts))],
            }

    client = EmbeddingClient(
        {"provider": "gateway", "base_url": "http://fixture/v1", "model": "fixture"},
        provider=Provider(),
        policy=GovernancePolicy(remote_processing_consent=True),
    )
    chunker = ChunkingClient({"strategy": "semantic", "semantic_batch_size": 1}, embeddings=client)
    with pytest.raises(ProviderError) as caught:
        await chunker.achunk("One. Two. Three.")
    assert (
        sum(e.event_type == "external_service_intent" for e in caught.value.provenance.events) == 2
    )
    assert caught.value.provenance.external_service_calls
    assert any(
        item.status == "failed" and item.run_id == caught.value.provenance.context.run_id
        for item in caught.value.provenance.run_items
    )


def test_verified_capture_must_match_the_structured_document_source_digest():
    import hashlib

    from chunk_embed import ChunkDocument, ChunkingClient
    from chunk_embed.errors import GovernanceError
    from chunk_embed.provenance import (
        ExecutionContext,
        ProvenanceBundle,
        SourceObject,
        StagedObject,
    )

    document = ChunkDocument.from_text("B")
    other = hashlib.sha256(b"A").hexdigest()
    source = SourceObject(
        source_id="source",
        logical_object_id="object",
        version="v1",
        source_version_id=document.source.source_version_id,
        content_sha256=other,
    )
    staged = StagedObject(source_object_id=source.id, expected_sha256=other, actual_sha256=other)
    document = document.model_copy(
        update={
            "provenance": ProvenanceBundle(context=ExecutionContext(), records=(source, staged))
        }
    )
    with pytest.raises(GovernanceError) as caught:
        ChunkingClient().chunk(document)
    assert caught.value.provenance.staged_objects[0].verified
