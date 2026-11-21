"""Real PostgreSQL semantic-pipeline regressions; no external model requests.

Set CHUNK_EMBED_TEST_POSTGRES_URL to an explicitly approved test database.
Every test uses a unique trusted tenant and retains only that tenant's test data.
"""

import json
from uuid import uuid4

import pytest
from chunk_embed import (
    ChunkDocument,
    ChunkEmbeddingPipeline,
    ChunkingClient,
    EmbeddingClient,
    ExecutionContext,
    GovernancePolicy,
)
from chunk_embed.errors import AuditPersistenceError
from chunk_embed.postgres import PostgresAuditSink
from postgres_test_support import postgres_test_url

SOURCE = (
    "Private fixture invoices are retained for seven years. "
    "Invoice owners approve retention schedules. "
    "Private fixture backups run every six hours. "
    "Backup restoration is checked quarterly."
)


class FixtureProvider:
    """Deterministic local vectors test graph mechanics, never semantic quality."""

    def __init__(self):
        self.calls = 0

    async def aembed(self, texts, **kwargs):
        self.calls += 1
        return {
            "model": "local-fixture",
            "data": [
                {
                    "index": index,
                    "embedding": [1.0, 0.25] if "invoice" in text.lower() else [0.25, 1.0],
                }
                for index, text in enumerate(texts)
            ],
        }


@pytest.fixture
def postgres_sink():
    url = postgres_test_url()
    if not url:
        pytest.skip("set CHUNK_EMBED_TEST_POSTGRES_URL for real PostgreSQL pipeline regressions")
    pytest.importorskip("sqlalchemy")
    sink = PostgresAuditSink(
        db_url=url,
        tenant_id="pipeline-test-" + str(uuid4()),
        authorize=lambda tenant, action, subject: action == "read_audit",
    )
    sink.initialize()
    yield sink
    sink.engine.dispose()


def semantic_pipeline(sink):
    provider = FixtureProvider()
    embeddings = EmbeddingClient(
        {
            "provider": "gateway",
            "base_url": "http://local-fixture.invalid/v1",
            "model": "local-fixture",
            "dimensions": 2,
            "batch_size": 2,
            "require_durable_audit": True,
        },
        provider=provider,
        # The pipeline override below must reach semantic children as well.
        policy=GovernancePolicy(),
    )
    chunking = ChunkingClient(
        {
            "strategy": "semantic",
            "semantic_batch_size": 2,
            "target_chars": 120,
            "max_chars": 200,
            "max_bytes": 800,
            "contextual_prefix": False,
            "protect_clauses": False,
        },
        embeddings=embeddings,
    )
    return ChunkEmbeddingPipeline(chunking, embeddings, sink=sink), provider


def stored_runs(sink):
    import sqlalchemy as sa

    with sink.engine.connect() as connection:
        return dict(
            connection.execute(
                sa.text("SELECT run_id, status FROM chunk_embed_runs WHERE tenant_id = :tenant"),
                {"tenant": sink.tenant_id},
            ).all()
        )


@pytest.mark.asyncio
async def test_semantic_pipeline_persists_child_runs_and_final_source_vector_graph(postgres_sink):
    pipeline, provider = semantic_pipeline(postgres_sink)
    context = ExecutionContext(tenant_id=postgres_sink.tenant_id, actor_id="fixture-worker")
    result = await pipeline.aprocess(
        SOURCE,
        context=context,
        policy=GovernancePolicy(remote_processing_consent=True),
    )
    bundle = result.provenance
    assert bundle.status == "complete" and bundle.durability == "persisted"
    assert len(result.embeddings.vectors) == len(result.chunking.chunk_set.chunks) > 0
    assert provider.calls >= 3  # Two semantic batches and the final document embedding stage.
    assert bundle.section_fingerprints
    event_run_ids = {event.run_id for event in bundle.events}
    child_runs = event_run_ids - {context.run_id}
    assert len(child_runs) == 2
    assert stored_runs(postgres_sink) == {run_id: "complete" for run_id in event_run_ids}
    assert len({record.id for record in bundle.records}) == len(bundle.records)
    assert len({event.id for event in bundle.events}) == len(bundle.events)
    source_id = ChunkDocument.from_text(SOURCE).source.source_version_id
    for chunk, embedding in zip(
        result.chunking.chunk_set.chunks, result.embeddings.items, strict=True
    ):
        assert any(
            edge.parent_id == source_id
            and edge.child_id == chunk.chunk_id
            and edge.relation == "derived_from"
            for edge in bundle.edges
        )
        assert any(
            edge.parent_id == chunk.chunk_id
            and edge.child_id == embedding["embedding_id"]
            and edge.relation == "embedded_as"
            for edge in bundle.edges
        )
    persisted = postgres_sink.history(limit=1000)
    assert {event["id"] for event in persisted} == {event.id for event in bundle.events}
    # Retrying final acceptance cannot create event/record conflicts or extra rows.
    postgres_sink.append(bundle)
    assert len(postgres_sink.history(limit=1000)) == len(persisted)
    assert SOURCE not in bundle.model_dump_json()


@pytest.mark.asyncio
async def test_final_acceptance_outage_preserves_audit_error_and_partial_evidence(postgres_sink):
    class AcceptanceOutage:
        durable = True

        def __init__(self, delegate):
            self.delegate = delegate
            self.unavailable = False

        def append(self, bundle):
            if bundle.status == "complete" and any(
                event.event_type == "pipeline.accepted" for event in bundle.events
            ):
                self.unavailable = True
            if self.unavailable:
                raise OSError("fixture outage with password=private-sink-credential")
            self.delegate.append(bundle)

    sink = AcceptanceOutage(postgres_sink)
    pipeline, provider = semantic_pipeline(sink)
    context = ExecutionContext(tenant_id=postgres_sink.tenant_id)
    with pytest.raises(AuditPersistenceError) as caught:
        await pipeline.aprocess(
            SOURCE, context=context, policy=GovernancePolicy(remote_processing_consent=True)
        )
    error = caught.value
    assert provider.calls >= 3
    assert error.provenance.status == "failed"
    assert error.provenance.durability == "partial"
    assert stored_runs(postgres_sink)[context.run_id] == "running"
    assert not any(
        event["event_type"] == "pipeline.accepted" for event in postgres_sink.history(limit=1000)
    )
    serialized = error.provenance.model_dump_json()
    assert "Private fixture" not in serialized
    assert "private-sink-credential" not in serialized
    assert "private-sink-credential" not in str(error)
    assert json.loads(serialized)["context"]["run_id"] == context.run_id


@pytest.mark.asyncio
async def test_semantic_child_outage_keeps_original_audit_error_and_all_child_lineage(
    postgres_sink,
):
    class SecondChildAcceptanceOutage:
        durable = True

        def __init__(self, delegate, parent_run_id):
            self.delegate = delegate
            self.parent_run_id = parent_run_id
            self.completed_children = 0
            self.unavailable = False

        def append(self, bundle):
            if bundle.context.run_id != self.parent_run_id and bundle.status == "complete":
                self.completed_children += 1
                if self.completed_children == 2:
                    self.unavailable = True
            if self.unavailable:
                raise OSError("private semantic acceptance outage")
            self.delegate.append(bundle)

    context = ExecutionContext(tenant_id=postgres_sink.tenant_id)
    sink = SecondChildAcceptanceOutage(postgres_sink, context.run_id)
    pipeline, provider = semantic_pipeline(sink)
    with pytest.raises(AuditPersistenceError) as caught:
        await pipeline.aprocess(
            SOURCE, context=context, policy=GovernancePolicy(remote_processing_consent=True)
        )
    bundle = caught.value.provenance
    assert provider.calls == 2  # Final chunk embeddings must never begin.
    assert bundle.context.run_id == context.run_id
    assert bundle.status == "failed" and bundle.durability == "partial"
    run_ids = {event.run_id for event in bundle.events}
    assert len(run_ids - {context.run_id}) == 2
    states = stored_runs(postgres_sink)
    assert states[context.run_id] == "running"
    assert sorted(state for run_id, state in states.items() if run_id != context.run_id) == [
        "complete",
        "running",
    ]
    assert not any(event.event_type == "pipeline.accepted" for event in bundle.events)
    assert "Private fixture" not in bundle.model_dump_json()
    assert "private semantic acceptance outage" not in bundle.model_dump_json()
