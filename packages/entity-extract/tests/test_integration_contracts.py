import pytest
from postgres_test_support import postgres_test_url


def test_pipeline_keeps_source_and_shared_lineage():
    from chunk_embed.provenance import ExecutionContext
    from entity_extract import ExtractionClient, ExtractionPipeline
    from test_client import Provider

    r = ExtractionPipeline(
        extraction=ExtractionClient({"strategy": "llm_joint"}, provider=Provider())
    ).process(
        b"Alice works at Acme.",
        media_type="text/plain",
        context=ExecutionContext(tenant_id="local"),
    )
    assert len(r.extraction.assertions) == 1
    assert r.provenance.context.run_id == r.extraction.provenance.context.run_id
    assert {"source_record", "document_section", "section_fingerprint"} <= {
        v.record_type for v in r.extraction.metadata.records
    }


def test_postgres_snapshot_compare_and_swap(tmp_path):
    from entity_extract.errors import ConflictError
    from entity_extract.metadata import KGRun
    from entity_extract.postgres import PostgresMetadataStore
    from sqlalchemy import create_engine

    store = PostgresMetadataStore(
        engine=create_engine(postgres_test_url("" + str(tmp_path / "meta.db"))),
        tenant_id="t",
        authorize=lambda action, record: True,
    )
    store.initialize()
    first = KGRun(id="one", logical_id="kg", tenant_id="t", strategy="llm_joint")
    store.put(first, expected_revision=0)
    assert store.get("kg") == first
    second = KGRun(
        id="two",
        logical_id="kg",
        revision=2,
        previous_id="one",
        tenant_id="t",
        strategy="llm_joint",
    )
    store.put(second, expected_revision=1)
    assert len(store.history("kg")) == 2
    with pytest.raises(ConflictError):
        store.put(first.model_copy(update={"id": "conflict"}), expected_revision=0)


def test_postgres_metadata_concurrent_advance_is_atomic():
    from concurrent.futures import ThreadPoolExecutor

    from entity_extract.errors import ConflictError
    from entity_extract.metadata import KGRun
    from entity_extract.postgres import PostgresMetadataStore
    from sqlalchemy import create_engine

    engine = create_engine(postgres_test_url("cas"))
    store = PostgresMetadataStore(engine=engine, tenant_id="t")
    store.initialize()
    first = KGRun(id="initial", logical_id="run", strategy="joint", tenant_id="t")
    store.put(first, expected_revision=0)

    def advance(n):
        try:
            store.put(
                first.model_copy(update={"id": str(n), "revision": 2, "previous_id": "initial"}),
                expected_revision=1,
            )
            return True
        except ConflictError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(advance, [1, 2])) == 1
    assert len(store.history("run")) == 2
    engine.dispose()


def test_chunk_embedding_pipeline_result_retains_original_evidence():
    from chunk_embed import (
        ChunkEmbeddingPipeline,
        ChunkingClient,
        EmbeddingClient,
        GovernancePolicy,
    )
    from entity_extract import ExtractionClient
    from test_client import Provider

    class Embeddings:
        async def aembed(self, texts, **kwargs):
            return {
                "model": "fixture",
                "data": [{"index": i, "embedding": [1.0, 1.0]} for i in range(len(texts))],
            }

    upstream = ChunkEmbeddingPipeline(
        ChunkingClient(),
        EmbeddingClient(
            {"provider": "gateway", "base_url": "http://localhost/fixture", "model": "fixture"},
            provider=Embeddings(),
            policy=GovernancePolicy(remote_processing_consent=True),
        ),
    ).process("Alice works at Acme.")
    r = ExtractionClient({"strategy": "llm_joint"}, provider=Provider()).extract(upstream)
    assert r.evidence[0].spans[0].quote == "Alice works at Acme"
    assert any(v.record_type == "chunk_vector" for v in r.metadata.records)
    assert {v.id for v in upstream.provenance.external_service_calls} <= {
        v.id for v in r.provenance.external_service_calls
    }
