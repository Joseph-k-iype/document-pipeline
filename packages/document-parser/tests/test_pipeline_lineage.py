import pytest
from chunk_embed import ChunkingClient, EmbeddingClient, ExecutionContext, GovernancePolicy
from chunk_embed.audit import MemoryAuditSink
from document_parser import DocumentPipeline, ParserClient
from document_parser.lineage import trace_lineage


class Provider:
    async def aembed(self, texts, **kwargs):
        return {
            "model": "fixture",
            "data": [{"index": i, "embedding": [1.0, float(i + 1)]} for i in range(len(texts))],
        }


@pytest.mark.asyncio
async def test_pipeline_links_sections_exact_spans_and_embeddings_one_run():
    sink = MemoryAuditSink()
    embeddings = EmbeddingClient(
        {"provider": "gateway", "base_url": "http://fixture/v1", "model": "fixture"},
        provider=Provider(),
        policy=GovernancePolicy(remote_processing_consent=True),
    )
    pipeline = DocumentPipeline(
        ParserClient(), ChunkingClient({"strategy": "sentence"}), embeddings, sink=sink
    )
    result = await pipeline.aprocess(
        b"First sentence. Second sentence.",
        media_type="text/plain",
        context=ExecutionContext(tenant_id="t"),
    )
    assert len(result.embeddings.vectors) == 2
    assert all(
        bundle.completeness == "partial"
        for bundle in (
            result.parsing.provenance,
            result.chunking.provenance,
            result.embeddings.provenance,
            result.provenance,
        )
    )
    assert len({event.run_id for event in result.provenance.events}) == 1
    assert all(bundle.status == "running" for bundle in sink.bundles[:-1])
    assert sink.bundles[-1].status == "complete"
    chunk = result.chunking.chunk_set.chunks[0]
    assert any(
        edge.parent_id == result.parsing.sections[0].id and edge.child_id == chunk.chunk_id
        for edge in result.provenance.edges
    )
    embedding_id = result.embeddings.items[0]["embedding_id"]
    traced = trace_lineage(result.provenance, embedding_id, direction="upstream", max_depth=12)
    assert result.provenance.source_records[0].id in traced["node_ids"]
    assert any(
        r.record_type == "derivation_mapping" and r.transformation == "chunk"
        for r in result.provenance.records
    )


def test_offline_pipeline_and_bounded_impact():
    result = DocumentPipeline().process(b"Keep invoices.", media_type="text/plain")
    assert result.embeddings is None
    assert result.provenance.completeness == "partial"
    traced = trace_lineage(
        result.provenance,
        result.provenance.source_records[0].id,
        direction="downstream",
        max_nodes=2,
    )
    assert traced["truncated"]
    assert len(traced["node_ids"]) <= 2


@pytest.mark.parametrize("consumer", ["parser", "chunker", "materialization"])
def test_conflicting_event_history_is_rejected_by_every_document_consumer(consumer):
    from chunk_embed.errors import ConflictError
    from chunk_embed.provenance import OutputMaterialization
    from document_parser.lineage import record_materialization

    parsed = ParserClient().parse(b"Original source.", media_type="text/plain")
    original = parsed.provenance.events[0]
    bad = parsed.provenance.model_copy(
        update={
            "events": (
                *parsed.provenance.events,
                original.model_copy(update={"event_type": "changed"}),
            )
        }
    )
    with pytest.raises(ConflictError) as failure:
        if consumer == "parser":
            ParserClient().parse(b"Consumer input.", media_type="text/plain", provenance=bad)
        elif consumer == "chunker":
            ChunkingClient().chunk(
                parsed.to_chunk_document().model_copy(update={"provenance": bad})
            )
        else:
            record_materialization(
                bad,
                OutputMaterialization(
                    artifact_ids=(parsed.artifact.id,),
                    destination_ref="host-index",
                    receipt_ref="host-receipt",
                ),
            )
    assert all(event.id != original.id for event in failure.value.provenance.events)
    assert not failure.value.provenance.source_records


def test_materialization_cannot_sanitize_invalid_history_into_a_valid_receipt():
    from chunk_embed.errors import ValidationFailure
    from chunk_embed.provenance import OutputMaterialization
    from document_parser.lineage import record_materialization

    parsed = ParserClient().parse(b"Original source.", media_type="text/plain")
    event = parsed.provenance.events[0].model_copy(update={"details": {"score": float("nan")}})
    invalid = parsed.provenance.model_copy(update={"events": (event,)})
    sink = MemoryAuditSink()
    with pytest.raises(ValidationFailure):
        record_materialization(
            invalid,
            OutputMaterialization(
                artifact_ids=(parsed.artifact.id,),
                destination_ref="host-index",
                receipt_ref="host-receipt",
            ),
            sink=sink,
        )
    assert sink.bundles == []


def test_host_feedback_traces_through_turn_and_exact_sdk_source_entities():
    from datetime import UTC, datetime

    import chunk_embed
    import document_parser
    from chunk_embed import Interaction, LineageReference, UserFeedback, attach_metadata

    assert chunk_embed.Interaction is document_parser.Interaction
    assert chunk_embed.attach_metadata is document_parser.attach_metadata
    processed = DocumentPipeline().process(b"Keep invoices.", media_type="text/plain")
    section = processed.parsing.sections[0]
    chunk = processed.chunking.chunk_set.chunks[0]
    answer = LineageReference(
        scope="host", namespace="host-app", kind="answer", identity="answer-v1"
    )
    turn = Interaction(
        id="turn",
        session_ref="session",
        role="assistant",
        occurred_at=datetime.now(UTC),
        consumed=(
            LineageReference(
                identity=section.id, kind="section", version=section.document_generation_id
            ),
            LineageReference(identity=chunk.chunk_id, kind="chunk"),
        ),
        produced=(answer,),
    )
    feedback = UserFeedback(
        id="feedback",
        targets=(answer,),
        signal="rating",
        rating_label="negative",
        interaction_ref=LineageReference(identity="turn", kind="interaction"),
    )
    attached = attach_metadata(processed.provenance, turn, feedback)
    upstream = trace_lineage(attached, feedback.id, direction="upstream", max_depth=12)
    assert {section.id, chunk.chunk_id, processed.provenance.source_records[0].id} <= set(
        upstream["node_ids"]
    )
    assert attached.completeness == "partial"
