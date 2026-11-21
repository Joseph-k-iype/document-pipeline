import json
import os
import time
import uuid

import httpx
import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("guided", [True, False], ids=["ontology-guided", "open-knowledge-product"])
def test_http_ontology_parallel_ingestion_review_publish_search_rollback(tmp_path, guided):
    if not os.getenv("KDOCS_INTEGRATION"):
        pytest.skip("Requires reference PostgreSQL, FalkorDB and Elasticsearch")
    from knowledge_docs.intelligence.openrouter import OpenRouter, OpenRouterConfig
    from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
    from knowledge_docs.runtime.extensions import RuntimeAdapters
    from knowledge_docs.workbench.app import create_app

    # Model transport is deterministic and local. All persistence, graph writes,
    # release cloning, indexing, HTTP and authorization use actual implementations.
    calls = []

    def model(request):
        body = json.loads(request.content)
        calls.append(request.url.path)
        if request.url.path.endswith("/embeddings"):
            return httpx.Response(
                200,
                json={
                    "model": "fixture-embed",
                    "data": [
                        {"index": i, "embedding": [1.0, 0.1, 0.01]}
                        for i, _ in enumerate(body["input"])
                    ],
                    "usage": {"prompt_tokens": 3},
                },
            )
        data = json.loads(body["messages"][1]["content"])
        block = data["blocks"][0]
        output = {
            "entities": [
                {
                    "mention_id": "a",
                    "label": "Acme",
                    "class_uri": "urn:example:Company"
                    if guided
                    else "urn:knowledge-docs:open:class:company",
                    "block_id": block["block_id"],
                    "start": 0,
                    "end": 4,
                    "quote": "Acme",
                }
            ],
            "assertions": [
                {
                    "subject_mention": "a",
                    "predicate_uri": "urn:example:supplies"
                    if guided
                    else "urn:knowledge-docs:open:property:supplies",
                    "object_mention": None,
                    "literal": "components",
                    "block_id": block["block_id"],
                    "start": 0,
                    "end": len(block["text"]),
                    "quote": block["text"],
                }
            ],
        }
        return httpx.Response(
            200,
            json={
                "model": "fixture-model",
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(output)}}],
                "usage": {"total_tokens": 42},
            },
        )

    provider = OpenRouter(
        OpenRouterConfig(
            api_key="fixture", model="fixture-model", embedding_model="fixture-embed", dimensions=3
        ),
        transport=httpx.MockTransport(model),
    )
    settings = RuntimeSettings(
        data_dir=tmp_path,
        database_url="postgresql+psycopg://kdocs:local-development-only@127.0.0.1:15432/knowledge_docs",
        falkordb_url="redis://127.0.0.1:16379",
        elasticsearch_url="http://127.0.0.1:19200",
    )
    runtime = DocumentRuntime(settings, adapters=RuntimeAdapters(model=provider))
    from knowledge_docs.runtime.security import Principal

    actor = Principal(
        tenant_id="e2e_" + uuid.uuid4().hex,
        actor_id="tester",
        roles=["viewer", "curator", "operator"],
    )

    class Identity:
        async def authenticate(self, request):
            return actor

    app = create_app(settings, identity_provider=Identity(), service=runtime)
    with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 12345)) as api:
        original_ontology = (
            b"<urn:example:Company> a <http://www.w3.org/2002/07/owl#Class> .\r\n"
            b"<urn:example:supplies> a <http://www.w3.org/1999/02/22-rdf-syntax-ns#Property> .\r\n"
        )
        imported = api.post(
            "/api/ontologies/upload",
            files={"file": ("e2e-v1.ttl", original_ontology, "text/turtle")},
            data={"name": "E2E", "syntax": "turtle"},
        )
        assert imported.status_code == 200, imported.text
        ontology = imported.json()
        upload = api.post(
            "/api/documents",
            files=[
                ("files", ("supply.txt", b"Acme supplies components.", "text/plain")),
                ("files", ("second.txt", b"Acme supplies components for review.", "text/plain")),
            ],
            data={
                **({"ontology_version_id": ontology["version_id"]} if guided else {}),
                "allow_external_processing": "true",
            },
        )
        assert upload.status_code == 202, upload.text
        for _ in range(200):
            runtime.run_pending()
            jobs = api.get("/api/jobs").json()["items"]
            if len(jobs) == 2 and all(j["state"] in ["complete", "failed"] for j in jobs):
                break
            time.sleep(0.02)
        assert all(j["state"] == "complete" for j in jobs), json.dumps(jobs)
        review = api.get("/api/graph?review=true").json()
        assert len(review["assertions"]) == 2, review
        for job in jobs:
            inspected = api.get(f"/api/documents/{job['document_id']}/candidates")
            assert inspected.status_code == 200, inspected.text
            assert inspected.json()["extraction_mode"] == ("ontology_guided" if guided else "open")
        assert api.get("/api/graph").json()["assertions"] == []
        change = api.post(
            "/api/changesets",
            json={
                "title": "Verify evidence",
                "target_type": "graph",
                "base_version": review["revision"],
                "rationale": "Manual inspection of exact source quotes",
                "operations": [
                    {
                        "type": "assertion_decision",
                        "id": a["id"],
                        "state": "human_verified",
                        "rationale": "Reviewed source evidence",
                        "actor_id": actor.actor_id,
                    }
                    for a in review["assertions"]
                ],
            },
        ).json()
        for action in ["preview", "validate", "apply"]:
            response = api.post(f"/api/changesets/{change['id']}/{action}")
            assert response.status_code == 200, response.text
        documents = api.get("/api/documents").json()["items"]
        release = api.post(
            "/api/releases",
            json={
                "name": "First",
                "document_ids": [d["id"] for d in documents],
                **({"ontology_id": ontology["ontology_id"]} if guided else {}),
            },
        )
        assert release.status_code == 200, release.text
        first = release.json()
        assert api.post(f"/api/releases/{first['id']}/publish").status_code == 200
        found = api.post(
            "/api/search",
            json={"query": "components", "mode": "hybrid", "allow_external_processing": True},
        )
        assert found.status_code == 200, found.text
        assert len(found.json()["hits"]) == 2
        assert len(found.json()["graph_assertions"]) == 2
        for hit in found.json()["hits"]:
            assert hit["release_id"] == first["id"]
            assert hit["graph_name"] == first["graph"]
            assert hit["graph_revision"] == first["graph_revision"]
            assert hit["corpus_id"] == "default"
            assert len(hit["assertion_ids"]) == len(hit["entity_ids"]) == 1
            fact = next(
                a for a in found.json()["graph_assertions"] if a["id"] == hit["assertion_ids"][0]
            )
            assert fact["document_ids"] == [hit["document_id"]]
            assert fact["subject_id"] == hit["entity_ids"][0]
        second = api.post(
            "/api/releases",
            json={
                "name": "Second",
                "document_ids": [d["id"] for d in documents],
                **({"ontology_id": ontology["ontology_id"]} if guided else {}),
            },
        ).json()
        assert api.post(f"/api/releases/{second['id']}/publish").status_code == 200
        assert api.post(f"/api/releases/{first['id']}/rollback").status_code == 200
        assert api.get("/api/status").json()["active_release_id"] == first["id"]
        assert "/api/v1/embeddings" in calls
        # Upload a second immutable ontology version after publishing. Existing
        # sources and releases remain pinned to the original uploaded artifact.
        next_ontology = original_ontology + (
            b"<urn:example:Customer> a <http://www.w3.org/2002/07/owl#Class> .\r\n"
        )
        appended = api.post(
            "/api/ontologies/upload",
            files={"file": ("e2e-v2.ttl", next_ontology, "text/turtle")},
            data={"ontology_id": ontology["ontology_id"], "base_version": ontology["version_id"]},
        )
        assert appended.status_code == 200, appended.text
        latest = appended.json()
        assert latest["ontology_id"] == ontology["ontology_id"]
        assert latest["version_id"] != ontology["version_id"]
        original_source = api.get(f"/api/ontology-versions/{ontology['version_id']}/source")
        assert original_source.status_code == 200
        assert original_source.content == original_ontology
        assert "attachment" in original_source.headers["content-disposition"]
        original_detail = api.get(f"/api/ontology-versions/{ontology['version_id']}")
        assert original_detail.status_code == 200
        assert original_detail.json()["content"] == original_ontology.decode()
        assert (
            api.get(f"/api/ontology-versions/{latest['version_id']}/source").content
            == next_ontology
        )
        versions_path = f"/api/ontologies/{ontology['ontology_id']}/versions"
        versions = api.get(versions_path)
        assert versions.status_code == 200, versions.text
        expected_versions = {ontology["version_id"], latest["version_id"]}
        assert {item["version_id"] for item in versions.json()["items"]} == expected_versions
        stale = api.post(
            "/api/ontologies/upload",
            files={"file": ("stale.ttl", next_ontology + b"# Stale upload\r\n", "text/turtle")},
            data={"ontology_id": ontology["ontology_id"], "base_version": ontology["version_id"]},
        )
        assert stale.status_code == 409, stale.text
        assert stale.json()["error"]["code"] == "revision_conflict"
        assert {
            item["version_id"] for item in api.get(versions_path).json()["items"]
        } == expected_versions
        registry = api.get("/api/releases").json()["items"]
        pinned_releases = [item for item in registry if item["id"] in {first["id"], second["id"]}]
        assert len(pinned_releases) == 2
        assert all(
            item["ontology_version_id"] == (ontology["version_id"] if guided else None)
            for item in pinned_releases
        )
        assert api.get("/api/status").json()["active_release_id"] == first["id"]
        # Live denial wins over both historical releases and all search facets.
        for d in documents:
            runtime.authorization.set_acl(d["id"], tenant=actor.tenant_id, readers=[])
        denied = api.post("/api/search", json={"query": "components", "mode": "lexical"}).json()
        assert denied["hits"] == [] and denied["facets"]["documents"]["value"] == 0
        for release in [first, second]:
            runtime._graph(release["graph"]).delete()
            runtime._search(release["index"], 3).delete()
        runtime._graph(second["next_graph"]).delete()
