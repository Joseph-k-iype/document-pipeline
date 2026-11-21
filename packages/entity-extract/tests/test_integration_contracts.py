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


def test_legacy_runtime_uses_same_extraction_classes():
    from entity_extract.intelligence.extraction import Extractor

    from knowledge_docs.intelligence.extraction import Extractor as Legacy

    assert Extractor is Legacy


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


@pytest.mark.asyncio
async def test_runtime_factory_keeps_legacy_and_allows_sdk_profile():
    from types import SimpleNamespace

    from chunk_embed.contracts import ProcessingContext
    from chunk_embed.documents import ChunkDocument
    from entity_extract.intelligence.extraction import Extractor
    from entity_extract.ontology import OntologyManager
    from test_client import Provider

    from knowledge_docs.runtime.extraction import configured_extractor

    runtime = SimpleNamespace(
        settings=SimpleNamespace(extraction_configuration=None),
        adapters=SimpleNamespace(extraction=None),
    )
    provider = Provider()
    assert isinstance(configured_extractor(runtime, provider, OntologyManager()), Extractor)
    runtime.settings.extraction_configuration = {"strategy": "llm_joint"}
    engine = configured_extractor(runtime, provider, OntologyManager())
    ctx = ProcessingContext(
        tenant_id="t",
        workspace_id="w",
        source_policy_ref="p",
        allow_external_processing=True,
        allowed_models=["test-model"],
    )
    candidate = await engine.extract(ChunkDocument.from_text("Alice works at Acme."), context=ctx)
    assert len(candidate.assertions) == 1


def test_host_ledger_metadata_is_revisioned(tmp_path):
    from entity_extract.ledger import LedgerMetadataStore
    from entity_extract.metadata import KGRun

    from knowledge_docs.runtime.ledger import Ledger

    ledger = Ledger(postgres_test_url("" + str(tmp_path / "ledger.db")))
    store = LedgerMetadataStore(
        ledger, tenant_id="t", actor="operator", authorize=lambda action, record: True
    )
    first = KGRun(id="s1", logical_id="kg", strategy="llm_joint", tenant_id="t")
    store.put(first, expected_revision=0)
    second = KGRun(
        id="s2", logical_id="kg", revision=2, previous_id="s1", strategy="llm_joint", tenant_id="t"
    )
    store.put(second, expected_revision=1)
    assert store.get("kg") == second
    assert store.history("kg") == [first, second]


def test_runtime_sdk_pins_config_and_persists_metadata_to_host_ledger(tmp_path):
    from entity_extract.ledger import LedgerMetadataStore
    from test_client import Provider
    from test_disclosure import Executor

    from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
    from knowledge_docs.runtime.extensions import RuntimeAdapters
    from knowledge_docs.runtime.security import Principal

    runtime = DocumentRuntime(
        RuntimeSettings(
            data_dir=tmp_path,
            database_url=postgres_test_url("sdk-runtime"),
            extraction_configuration={"strategy": "llm_joint"},
        ),
        adapters=RuntimeAdapters(model=Provider(), executor=Executor()),
    )
    actor = Principal(tenant_id="t", actor_id="operator", roles=["operator"])
    job = runtime.submit_files(
        [("a.txt", "text/plain", b"Alice works at Acme.")], actor, allow_external_processing=True
    )[0]
    assert (
        runtime.ledger.get("job", job["id"], tenant="t")["payload"]["extraction_configuration"][
            "strategy"
        ]
        == "llm_joint"
    )
    runtime.settings = runtime.settings.model_copy(
        update={"extraction_configuration": {"strategy": "agentic_deep"}}
    )
    runtime.run_pending()
    state = runtime.ledger.get("job", job["id"], tenant="t")["payload"]
    assert state["state"] == "complete", state.get("error")
    store = LedgerMetadataStore(
        runtime.ledger, tenant_id="t", actor="operator", authorize=lambda *args: True
    )
    assert any(r.record_type == "kg_run" for r in store.query())
    assert store.lineage(next(r.id for r in store.query() if r.record_type == "kg_run"))["records"]
    from entity_extract.checkpoints import AcceptedWindow, LedgerCheckpointStore

    windows = runtime.ledger.list("extraction_sdk_window", tenant="t")
    assert len(windows) == 1
    checkpoint = LedgerCheckpointStore(
        runtime.ledger, tenant_id="t", actor="operator", authorize=lambda *args: True
    )
    accepted_window = AcceptedWindow.model_validate(checkpoint.load(windows[0]["id"]))
    assert accepted_window.state == "complete"
    assert accepted_window.provenance.records
    assert accepted_window.provenance.context.tenant_id == "t"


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
