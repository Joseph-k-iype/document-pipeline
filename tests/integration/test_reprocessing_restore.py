"""Real stores, synthetic evidence and a deterministic local model transport."""

import asyncio
import json
import os
import uuid

import httpx
import pytest

pytestmark = pytest.mark.integration


def test_narrower_scope_preserves_published_curation_and_restored_history(tmp_path):
    if not os.getenv("KDOCS_INTEGRATION"):
        pytest.skip("Requires the isolated reference stores")
    from knowledge_docs.intelligence.openrouter import OpenRouter, OpenRouterConfig
    from knowledge_docs.runtime.artifacts import ArtifactRef
    from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
    from knowledge_docs.runtime.extensions import RuntimeAdapters
    from knowledge_docs.runtime.security import Principal
    from knowledge_docs.semantic import AssertionDecision, GraphMutation

    def model(request):
        payload = json.loads(json.loads(request.content)["messages"][1]["content"])
        block = payload["blocks"][0]
        output = {"entities": [], "assertions": []}
        if "urn:scope:Company" in payload["allowed_class_uris"]:
            output = {
                "entities": [
                    {
                        "mention_id": "a",
                        "label": "Acme",
                        "class_uri": "urn:scope:Company",
                        "block_id": block["block_id"],
                        "start": 0,
                        "end": 4,
                        "quote": "Acme",
                    }
                ],
                "assertions": [
                    {
                        "subject_mention": "a",
                        "predicate_uri": "urn:scope:supplies",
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
                "model": "fixture",
                "usage": {},
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(output)}}],
            },
        )

    provider = OpenRouter(
        OpenRouterConfig(api_key="fixture", model="fixture"), transport=httpx.MockTransport(model)
    )
    # Composition reads private reference service configuration without exposing
    # it in fixtures, history, outputs or frontend artifacts. No live LLM call.
    settings = RuntimeSettings.from_env().model_copy(update={"data_dir": tmp_path})
    runtime = DocumentRuntime(settings, adapters=RuntimeAdapters(model=provider))
    actor = Principal(
        tenant_id="scope_" + uuid.uuid4().hex, actor_id="reviewer", roles=["operator"]
    )
    ontology = runtime.import_ontology(
        dict(
            content="""
      @prefix ex: <urn:scope:> .
      @prefix owl: <http://www.w3.org/2002/07/owl#> .
      @prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
      ex:Company a owl:Class; rdfs:comment "Acme supplies components" .
      ex:Product a owl:Class .
      ex:supplies a owl:DatatypeProperty; rdfs:domain ex:Company .
    """
        ),
        actor,
    )
    job = runtime.submit_files(
        [("source.txt", "text/plain", b"Acme supplies components.")],
        actor,
        ontology_version_id=ontology["version_id"],
        allow_external_processing=True,
    )[0]
    runtime.run_pending()
    assert runtime._get("job", job["id"], actor)["payload"]["state"] == "complete"
    graph = runtime.graph_for(actor)
    assertion = graph.assertions(states=["candidate"], require_complete=True)[0]
    correction = GraphMutation(
        operation_id="verified_" + uuid.uuid4().hex,
        expected_revision=graph.head()["revision"],
        decisions=[
            AssertionDecision(
                id=assertion["id"],
                state="human_verified",
                rationale="Inspected exact source",
                actor_id=actor.actor_id,
            )
        ],
    )
    runtime.write_graph(correction, actor)
    release = runtime.create_release({"document_ids": [job["document_id"]]}, actor)
    runtime.publish_release(release["id"], actor)
    original = runtime.document(job["document_id"], actor)
    plan = runtime.preview_reprocessing(
        dict(
            document_id=job["document_id"],
            base_processing_generation=original["metadata"]["processing_generation"],
            ontology_version_id=ontology["version_id"],
            extraction_scope={"class_uris": ["urn:scope:Product"]},
            allow_external_processing=True,
        ),
        actor,
    )
    assert plan["conflicts"][0]["assertion_id"] == assertion["id"]
    operation = runtime.submit_reprocessing(plan["id"], actor)
    runtime.run_pending()
    assert runtime._get("job", operation["id"], actor)["payload"]["state"] == "complete"
    assert runtime.document(job["document_id"], actor)["document"] == original["document"]
    assert (
        runtime.graph_for(actor).assertions_by_ids([assertion["id"]])[0]["state"]
        == "human_verified"
    )
    sealed = runtime._graph(release["graph"])
    assert sealed.assertions_by_ids([assertion["id"]])[0]["state"] == "human_verified"
    # The latest extraction is empty after narrowing scope. A new product must
    # nevertheless map the retained approved fact using frozen historical
    # grounding from the same neutral parse, never erase it or invent a link.
    narrowed_release = runtime.create_release({"document_ids": [job["document_id"]]}, actor)
    runtime.publish_release(narrowed_release["id"], actor)
    found = asyncio.run(runtime.search({"query": "components", "mode": "lexical"}, actor))
    assert len(found["hits"]) == 1
    assert found["hits"][0]["assertion_ids"] == [assertion["id"]]
    assert found["hits"][0]["entity_ids"] == [assertion["subject_id"]]
    assert found["graph_assertions"][0]["state"] == "human_verified"
    assert len(narrowed_release["documents"][0]["graph_link_candidates"]) == 2
    restored = sealed.restore(
        "restore_" + uuid.uuid4().hex,
        runtime.artifacts.get(ArtifactRef.model_validate(release["graph_backup"])),
    )
    try:
        assert restored.head() == sealed.head()
        assert restored.marker(correction.operation_id) == sealed.marker(correction.operation_id)
        assert restored.assertions_by_ids([assertion["id"]]) == sealed.assertions_by_ids(
            [assertion["id"]]
        )
        assert restored._rows("MATCH (c:CurationDecision) RETURN count(c)")[0][0] == 1
    finally:
        restored.delete()
        sealed.delete()
        runtime._graph(release["next_graph"]).delete()
        runtime._search(release["index"]).delete()
        runtime._graph(narrowed_release["next_graph"]).delete()
        runtime._search(narrowed_release["index"]).delete()
