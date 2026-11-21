from chunk_embed import ChunkingClient


def test_chunking_emits_semantic_run_without_changing_chunks():
    r = ChunkingClient().chunk("One sentence. Another sentence.")
    assert r.metadata[0].record_type == "semantic_run"
    assert r.metadata[0].state == "complete"
    assert r.source_document.blocks[0].text == "One sentence. Another sentence."


def test_vectors_report_only_observed_storage():
    from chunk_embed.embeddings import EmbeddingResult
    from chunk_embed.provenance import ExecutionContext, ProvenanceBundle
    from entity_extract.identity import digest

    profile = {"provider": "test", "model": "test", "dimensions": 2, "purpose": "document"}
    result = EmbeddingResult(
        [[1.0, 0.0]],
        "test",
        "test",
        2,
        {},
        profile,
        ProvenanceBundle(context=ExecutionContext()),
        [{"chunk_id": "c", "embedding_id": "v", "input_sha256": digest("source")}],
    )
    record = result.metadata[1]
    assert record.record_type == "chunk_vector"
    assert record.storage_state == "returned_only"
    assert record.vector_sha256 == digest([1.0, 0.0])
    materialized = result.record_materialization(
        "v", artifact_ref="artifact:1", receipt_ref="receipt:1", actual_sha256=digest([1.0, 0.0])
    )
    assert materialized.storage_state == "materialized"
    assert materialized.previous_id == record.id
    assert result.metadata[1].storage_state == "returned_only"
