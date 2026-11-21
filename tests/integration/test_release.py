import os
import uuid

import pytest

pytestmark = pytest.mark.integration


def test_postgres_corpus_seal_drains_inflight_writers_across_ledger_instances():
    if not os.getenv("KDOCS_INTEGRATION"):
        pytest.skip("Requires reference PostgreSQL")
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from knowledge_docs.runtime.ledger import Ledger

    url = "postgresql+psycopg://kdocs:local-development-only@127.0.0.1:15432/knowledge_docs"
    writer, publisher = Ledger(url), Ledger(url)
    tenant = uuid.uuid4().hex
    holding, attempted, release = Event(), Event(), Event()

    def write():
        with writer.corpus_guard(tenant, "default"):
            holding.set()
            assert release.wait(5)

    def seal():
        attempted.set()
        with publisher.corpus_guard(tenant, "default", exclusive=True):
            return "drained"

    with ThreadPoolExecutor(max_workers=2) as pool:
        mutation = pool.submit(write)
        assert holding.wait(5)
        sealing = pool.submit(seal)
        assert attempted.wait(5)
        try:
            assert not sealing.done()
        finally:
            release.set()
        mutation.result(timeout=5)
        assert sealing.result(timeout=5) == "drained"
    writer.engine.dispose()
    publisher.engine.dispose()


@pytest.mark.asyncio
async def test_release_pins_graph_index_and_revocation_overrides_old_release(tmp_path):
    if not os.getenv("KDOCS_INTEGRATION"):
        pytest.skip("Requires reference stack")
    from test_disclosure import Model

    from knowledge_docs.errors import ValidationFailure
    from knowledge_docs.runtime.extensions import RuntimeAdapters
    from knowledge_docs.runtime.security import Principal
    from knowledge_docs.workbench.service import Settings, WorkbenchService

    service = WorkbenchService(
        Settings(
            data_dir=tmp_path,
            database_url="postgresql+psycopg://kdocs:local-development-only@127.0.0.1:15432/knowledge_docs",
            falkordb_url="redis://127.0.0.1:16379",
            elasticsearch_url="http://127.0.0.1:19200",
        ),
        adapters=RuntimeAdapters(model=Model()),
    )
    principal = Principal(
        tenant_id="test_" + uuid.uuid4().hex,
        actor_id="operator",
        roles=["viewer", "curator", "operator"],
    )
    service.submit_files(
        [("contract.txt", "text/plain", b"Supplier contract payment obligations.")], principal
    )
    service.run_pending()
    documents = service.documents(principal)
    assert len(documents) == 1
    with pytest.raises(ValidationFailure, match="Incomplete"):
        service.create_release({"document_ids": [documents[0]["id"]]}, principal)
    # Legacy preparation with no completion flag cannot masquerade as a fully
    # extracted product when a new release is built.
    legacy = service._get("document", documents[0]["id"], principal)["payload"]
    legacy.pop("extraction_complete")
    service._save("document", documents[0]["id"], legacy, principal)
    with pytest.raises(ValidationFailure, match="Incomplete"):
        service.create_release({"document_ids": [documents[0]["id"]]}, principal)
    prepared = service.document(documents[0]["id"], principal)["metadata"]
    plan = service.preview_reprocessing(
        dict(
            document_id=documents[0]["id"],
            base_processing_generation=prepared["processing_generation"],
            ontology_version_id=None,
            allow_external_processing=True,
        ),
        principal,
    )
    service.submit_reprocessing(plan["id"], principal)
    service.run_pending()
    release = service.create_release(
        {"name": "First", "document_ids": [documents[0]["id"]]}, principal
    )
    assert release["state"] == "ready"
    service.publish_release(release["id"], principal)
    hits = await service.search({"query": "payment", "mode": "lexical"}, principal)
    assert len(hits["hits"]) == 1
    service.authorization.set_acl(documents[0]["id"], tenant=principal.tenant_id, readers=[])
    denied = await service.search(
        {"query": "payment", "mode": "lexical", "release_id": release["id"]}, principal
    )
    assert denied["hits"] == []
    assert denied["facets"]["documents"]["value"] == 0
    from knowledge_docs.adapters.elastic import ElasticSearch
    from knowledge_docs.adapters.falkor import FalkorGraph

    FalkorGraph(service.settings.falkordb_url, release["graph"]).delete()
    FalkorGraph(service.settings.falkordb_url, release["next_graph"]).delete()
    ElasticSearch(service.settings.elasticsearch_url, release["index"]).delete()
