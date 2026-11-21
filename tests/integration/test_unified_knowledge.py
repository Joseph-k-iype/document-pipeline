"""Real local PostgreSQL/FalkorDB/Elasticsearch knowledge API qualification.

The deterministic extraction provider is a source fixture, not an extraction
accuracy measurement. No graph, search or operational-database adapter is mocked.
Only UUID-scoped test tenants and their derived stores are mutated or removed.
"""

import json
import os
import uuid
from contextlib import closing

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from knowledge_docs.intelligence.openrouter import Completion
from knowledge_docs.runtime.client import RuntimeSettings
from knowledge_docs.runtime.extensions import RuntimeAdapters
from knowledge_docs.runtime.ledger import claim_limits, metadata, outbox, records
from knowledge_docs.runtime.security import Principal
from knowledge_docs.semantic import AssertionDecision, GraphMutation
from knowledge_docs.workbench.app import create_app
from knowledge_docs.workbench.service import WorkbenchService

PG = "postgresql+psycopg://kdocs:local-development-only@127.0.0.1:15432/knowledge_docs"
FALKOR = "redis://127.0.0.1:16379"
ELASTIC = "http://127.0.0.1:19200"
SOURCE = "Northwind supplies sensors."

pytestmark = pytest.mark.integration


class SourceFixtureProvider:
    capabilities = {"model": "source-fixture", "embedding_model": None, "dimensions": None}

    def __init__(self):
        self.calls = 0

    async def complete_json(self, system, user, schema, *, context):
        self.calls += 1
        block = json.loads(user)["blocks"][0]
        assert block["text"] == SOURCE
        return Completion(
            model="source-fixture",
            content={
                "entities": [
                    {
                        "mention_id": "northwind",
                        "label": "Northwind",
                        "class_uri": "urn:knowledge-docs:open:class:company",
                        "block_id": block["block_id"],
                        "start": 0,
                        "end": 9,
                        "quote": "Northwind",
                    }
                ],
                "assertions": [
                    {
                        "subject_mention": "northwind",
                        "predicate_uri": "urn:knowledge-docs:open:property:supplies",
                        "object_mention": None,
                        "literal": "sensors",
                        "block_id": block["block_id"],
                        "start": 0,
                        "end": len(SOURCE),
                        "quote": SOURCE,
                        "qualifiers": {"polarity": "positive", "modality": "asserted"},
                    }
                ],
            },
        )


class FixtureIdentity:
    def __init__(self, *principals):
        self.principals = {principal.actor_id: principal for principal in principals}

    async def authenticate(self, request):
        return self.principals[request.headers.get("x-fixture-actor", "alice")]


@pytest.fixture
def stack(tmp_path):
    if not os.getenv("KDOCS_INTEGRATION"):
        pytest.skip("Requires explicitly enabled isolated local reference stack")
    model = SourceFixtureProvider()
    runtime = WorkbenchService(
        RuntimeSettings(
            data_dir=tmp_path,
            database_url=PG,
            falkordb_url=FALKOR,
            elasticsearch_url=ELASTIC,
            memory_enabled=True,
            parser_configuration={"bridges": [], "native_layout": False},
        ),
        adapters=RuntimeAdapters(model=model),
    )
    tenant = "unified_" + uuid.uuid4().hex
    owner = Principal(tenant_id=tenant, actor_id="alice", roles=["operator", "curator", "viewer"])
    other = Principal(tenant_id=tenant, actor_id="bob", roles=["viewer"])
    try:
        yield runtime, owner, other, model
    finally:
        from elasticsearch import Elasticsearch

        from knowledge_docs.adapters.falkor import FalkorGraph
        from knowledge_docs.identity import identifier

        rows = runtime.ledger.list("release", tenant=tenant)
        editions = runtime.ledger.list("wiki_edition", tenant=tenant)
        indices = {row["payload"]["index"] for row in rows + editions}
        indices.add(identifier("memory-index", tenant, "default"))
        graphs = set(runtime.knowledge.graphs)
        with runtime.ledger.engine.connect() as connection:
            all_records = (
                connection.execute(select(records).where(records.c.tenant == tenant))
                .mappings()
                .all()
            )
            work_ids = (
                connection.execute(select(outbox.c.id).where(outbox.c.tenant == tenant))
                .scalars()
                .all()
            )
        for row in all_records:
            for field in ("graph", "draft_graph", "next_graph", "graph_name"):
                value = row["payload"].get(field)
                if isinstance(value, str) and value:
                    graphs.add(value)
        elastic = Elasticsearch(ELASTIC, request_timeout=10, max_retries=0)
        try:
            for name in indices:
                if elastic.indices.exists(index=name):
                    elastic.indices.delete(index=name)
            for name in graphs:
                graph = FalkorGraph(FALKOR, name)
                if graph.exists():
                    graph.delete()
                graph.db.connection.close()
        finally:
            elastic.close()
        with runtime.ledger.engine.begin() as connection:
            if work_ids:
                connection.execute(delete(claim_limits).where(claim_limits.c.id.in_(work_ids)))
            for table in reversed(metadata.sorted_tables):
                if "tenant" in table.c:
                    connection.execute(delete(table).where(table.c.tenant == tenant))
        runtime.ledger.engine.dispose()


def api(runtime, owner, other):
    app = create_app(
        runtime.settings, service=runtime, identity_provider=FixtureIdentity(owner, other)
    )
    return TestClient(
        app,
        base_url="http://localhost",
        client=("127.0.0.1", 12345),
        headers={"Origin": "http://localhost"},
    )


def successful(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def test_memory_api_owner_visibility_versions_and_real_live_store_purge(stack):
    from knowledge_docs.runtime.artifacts import ArtifactRef
    from knowledge_docs.runtime.knowledge_projections import KnowledgeProjections

    runtime, owner, other, model = stack
    initial_text = "Saffron project uses EUR for invoices."
    changed_text = "Saffron project uses USD for invoices."
    with closing(api(runtime, owner, other)) as client:
        saved = successful(
            client.post(
                "/api/memory",
                json={
                    "content": initial_text,
                    "explicit_capture": True,
                    "idempotency_key": "initial",
                },
            )
        )
        assert saved["owner_id"] == "alice" and saved["version"] == 1
        found = successful(client.post("/api/memory/search", json={"query": "Saffron"}))
        assert [item["content"] for item in found["items"]] == [initial_text]
        assert found["retrieval_mode"] == "bm25"
        denied = successful(
            client.post(
                "/api/memory/search", json={"query": "Saffron"}, headers={"X-Fixture-Actor": "bob"}
            )
        )
        assert denied["items"] == []
        assert (
            client.put(
                "/api/memory/" + saved["id"],
                json={
                    "content": "Unauthorized edit",
                    "explicit_capture": True,
                    "idempotency_key": "hijack",
                    "expected_version": 1,
                },
                headers={"X-Fixture-Actor": "bob"},
            ).status_code
            == 403
        )
        updated = successful(
            client.put(
                "/api/memory/" + saved["id"],
                json={
                    "content": changed_text,
                    "explicit_capture": True,
                    "idempotency_key": "update",
                    "expected_version": 1,
                },
            )
        )
        assert updated["version"] == 2 and updated["record_id"] != saved["record_id"]
        history = successful(client.get("/api/memory/" + saved["id"] + "/history"))
        assert [item["version"] for item in history["items"]] == [1, 2]
        current = successful(client.post("/api/memory/search", json={"query": "Saffron"}))
        assert [(item["version"], item["content"]) for item in current["items"]] == [
            (2, changed_text)
        ]
        refs = runtime.ledger.list("memory_request", tenant=owner.tenant_id)
        artifacts = [ArtifactRef.model_validate(row["payload"]["artifact"]) for row in refs]
        head = runtime.ledger.get("memory_head", saved["id"], tenant=owner.tenant_id)["payload"]
        graph = runtime._graph(head["graph"])
        ids = [saved["record_id"], updated["record_id"]]
        assert len(graph.records_by_ids(ids)) == 2
        projection = KnowledgeProjections(runtime).memory_index(owner)
        assert projection.client.count(index=projection.index)["count"] == 2
        stale_rows = [
            hit["_source"]
            for hit in projection.client.search(
                index=projection.index,
                size=10,
                query={"match_all": {}},
            )["hits"]["hits"]
        ]
        backup = runtime.artifacts.put(
            graph.backup(), tenant_id=owner.tenant_id, kind="test-memory-backups"
        )
        tombstone = successful(client.delete("/api/memory/" + saved["id"]))
        assert tombstone["state"] == "deleted"
        assert (
            successful(client.post("/api/memory/search", json={"query": "Saffron"}))["items"] == []
        )
        # Execute only this fixture's authorized erasure, never consume another
        # tenant's queued purge using this runtime's temporary artifact root.
        runtime.purge_memory(saved["id"], owner)
        purge = successful(client.get("/api/memory/" + saved["id"] + "/purge"))
        assert purge["live_stores"] == "complete", purge
        assert purge["backups"] == purge["object_history"] == "unverified"
        assert purge["purge_state"] == "pending"
        assert graph.records_by_ids(ids) == []
        assert projection.client.count(index=projection.index)["count"] == 0
        # A stale restored graph/index may contain private bytes again. The
        # operational tombstone must continue to deny every serving path.
        graph.delete()
        restored = graph.restore(graph.name, runtime.artifacts.get(backup))
        assert len(restored.records_by_ids(ids)) == 2
        projection.index_records(stale_rows)
        assert projection.client.count(index=projection.index)["count"] == 2
        assert (
            successful(client.post("/api/memory/search", json={"query": "Saffron"}))["items"] == []
        )
        assert successful(client.get("/api/memory/" + saved["id"] + "/history"))["items"] == []
        assert (
            client.post(
                "/api/memory",
                json={
                    "content": initial_text,
                    "explicit_capture": True,
                    "idempotency_key": "initial",
                },
            ).status_code
            == 409
        )
        assert runtime.artifacts.get(backup)  # backup erasure remains explicitly unverified
        for ref in artifacts:
            with pytest.raises(FileNotFoundError):
                runtime.artifacts.get(ref)
        assert (
            client.get(
                "/api/memory/" + saved["id"] + "/purge", headers={"X-Fixture-Actor": "bob"}
            ).status_code
            == 403
        )
    assert model.calls == 0
    with runtime.ledger.engine.connect() as connection:
        payloads = (
            connection.execute(select(records.c.payload).where(records.c.tenant == owner.tenant_id))
            .scalars()
            .all()
        )
    assert initial_text not in json.dumps(payloads) and changed_text not in json.dumps(payloads)


def test_wiki_api_uses_frozen_candidates_publishes_separate_edition_and_assembles_context(stack):
    runtime, owner, other, model = stack
    submitted = runtime.submit_files(
        [("source.txt", "text/plain", SOURCE.encode())], owner, allow_external_processing=True
    )[0]
    runtime.run_pending()
    job = runtime.ledger.get("job", submitted["id"], tenant=owner.tenant_id)["payload"]
    assert job["state"] == "complete", job
    candidate = runtime.candidate_details(submitted["document_id"], owner)
    assert len(candidate.assertions) == 1 and candidate.assertion_grounding[0].quote == SOURCE
    fact = candidate.assertions[0]
    draft = runtime.graph_for(owner)
    runtime.write_graph(
        GraphMutation(
            operation_id="approved-" + uuid.uuid4().hex,
            expected_revision=draft.head()["revision"],
            decisions=[
                AssertionDecision(
                    id=fact.id,
                    state="human_verified",
                    rationale="Reviewed the literal synthetic original source.",
                    actor_id=owner.actor_id,
                )
            ],
        ),
        owner,
    )
    release = runtime.create_release(
        {"name": "Synthetic source fixture", "document_ids": [submitted["document_id"]]}, owner
    )
    runtime.publish_release(release["id"], owner)
    frozen = runtime.ledger.get("release", release["id"], tenant=owner.tenant_id)["payload"]
    assert frozen["documents"][0]["graph_link_candidates"][0]["id"] == candidate.id
    source_head = runtime._graph(frozen["graph"]).head()
    source_index = runtime._search(frozen["index"], frozen["embedding_dimensions"])
    before_projection = source_index.projection_fingerprint()
    with closing(api(runtime, owner, other)) as client:
        page = successful(
            client.post(
                "/api/wiki/compile",
                json={
                    "page_type": "entity",
                    "subject_id": fact.subject_id,
                    "release_id": release["id"],
                },
            )
        )
        assert page["state"] == "draft" and page["assertion_ids"] == [fact.id]
        assert page["evidence"][0]["quote"] == SOURCE and SOURCE in page["body"]
        published = successful(client.post("/api/wiki/" + page["id"] + "/publish"))
        assert published["state"] == "published" and published["id"] != page["id"]
        edition = runtime.ledger.list("wiki_edition", tenant=owner.tenant_id)[0]["payload"]
        assert edition["index"] != frozen["index"]
        from knowledge_docs.runtime.knowledge_projections import KnowledgeProjections

        assert KnowledgeProjections(runtime).index(edition["index"]).is_sealed()
        bundle = successful(
            client.post(
                "/api/context/assemble",
                json={"query": "Northwind", "release_id": release["id"], "include_wiki": True},
            )
        )
        assert bundle["release_id"] == release["id"] and bundle["graph_name"] == frozen["graph"]
        assert {item["kind"] for item in bundle["items"]} >= {"source", "assertion", "wiki"}
        claim = next(item for item in bundle["items"] if item["kind"] == "assertion")
        assert claim["evidence"][0]["quote"] == SOURCE
        assert claim["evidence"][0]["generation_id"] == frozen["documents"][0]["generation_id"]
        assert runtime._graph(frozen["graph"]).head() == source_head
        assert source_index.projection_fingerprint() == before_projection
        runtime.authorization.set_acl(submitted["document_id"], tenant=owner.tenant_id, readers=[])
        assert client.get("/api/wiki/" + published["id"]).status_code == 403
        denied = successful(
            client.post(
                "/api/context/assemble",
                json={"query": "Northwind", "release_id": release["id"], "include_wiki": True},
            )
        )
        assert denied["items"] == []
    assert model.calls == 1
