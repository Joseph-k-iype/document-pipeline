"""Reprocessing effects remain isolated until a current curator promotes them."""

import json
import os
import uuid

import httpx
import pytest

from knowledge_docs.errors import ConflictError

pytestmark = pytest.mark.integration


def test_stale_activation_cannot_modify_authoring_graph(tmp_path):
    if not os.getenv("KDOCS_INTEGRATION"):
        pytest.skip("Requires isolated reference stores")
    from knowledge_docs.intelligence.openrouter import OpenRouter, OpenRouterConfig
    from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
    from knowledge_docs.runtime.extensions import RuntimeAdapters
    from knowledge_docs.runtime.security import Principal

    def answer(request):
        body = json.loads(json.loads(request.content)["messages"][1]["content"])
        block = body["blocks"][0]
        output = {
            "entities": [
                {
                    "mention_id": "a",
                    "label": "Acme",
                    "class_uri": "urn:isolate:Company",
                    "block_id": block["block_id"],
                    "start": 0,
                    "end": 4,
                    "quote": "Acme",
                }
            ],
            "assertions": [
                {
                    "subject_mention": "a",
                    "predicate_uri": "urn:isolate:produces",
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
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(output)}}],
            },
        )

    settings = RuntimeSettings.from_env().model_copy(update={"data_dir": tmp_path})
    provider = OpenRouter(
        OpenRouterConfig(api_key="fixture", model="fixture"), transport=httpx.MockTransport(answer)
    )
    runtime = DocumentRuntime(settings, adapters=RuntimeAdapters(model=provider))
    actor = Principal(
        tenant_id="isolate_" + uuid.uuid4().hex, actor_id="curator", roles=["operator"]
    )
    ontology = runtime.import_ontology(
        {
            "content": """
        @prefix ex: <urn:isolate:> .
        @prefix owl: <http://www.w3.org/2002/07/owl#> .
        ex:Company a owl:Class . ex:produces a owl:DatatypeProperty .
    """
        },
        actor,
    )
    job = runtime.submit_files(
        [("isolation.txt", "text/plain", b"Acme produces components.")],
        actor,
        ontology_version_id=ontology["version_id"],
        allow_external_processing=True,
    )[0]
    runtime.run_pending()
    original = runtime.document(job["document_id"], actor)
    main = runtime.graph_for(actor)
    before = main.head()
    initial_assertions = main.assertions(states=["candidate"], require_complete=True)
    request = dict(
        document_id=job["document_id"],
        base_processing_generation=original["metadata"]["processing_generation"],
        ontology_version_id=ontology["version_id"],
        extraction_scope={"class_uris": None},
        allow_external_processing=True,
    )
    put = runtime.artifacts.put
    changed = False

    def change_document(*args, **kwargs):
        nonlocal changed
        ref = put(*args, **kwargs)
        if kwargs.get("kind") == "candidates" and not changed:
            changed = True
            row = runtime._get("document", job["document_id"], actor)
            runtime.ledger.put(
                "document",
                row["id"],
                {**row["payload"], "name": "curator-edit.txt"},
                tenant=actor.tenant_id,
                expected_revision=row["revision"],
            )
        return ref

    try:
        plan = runtime.preview_reprocessing(request, actor)
        operation = runtime.submit_reprocessing(plan["id"], actor)
        runtime.artifacts.put = change_document
        runtime.run_pending()
        assert changed
        assert runtime._get("job", operation["id"], actor)["payload"]["state"] == "failed"
        assert main.head() == before
        assert main.assertions(states=["candidate"], require_complete=True) == initial_assertions
        runtime.artifacts.put = put
        plan = runtime.preview_reprocessing(request, actor)
        operation = runtime.submit_reprocessing(plan["id"], actor)
        runtime.run_pending()
        assert runtime._get("job", operation["id"], actor)["payload"]["state"] == "complete"
        detail = runtime.document(job["document_id"], actor)
        assert detail["metadata"]["integration_state"] == "isolated_needs_review"
        assert main.head() == before
        with pytest.raises(ConflictError):
            runtime.promote_reprocessing(
                job["document_id"], actor, expected_revision=detail["metadata"]["revision"] - 1
            )
        runtime.promote_reprocessing(
            job["document_id"], actor, expected_revision=detail["metadata"]["revision"]
        )
        assert main.head()["revision"] > before["revision"]
        assert len(main.assertions(states=["candidate"], require_complete=True)) == 2
    finally:
        main.delete()
        for record in runtime.ledger.list("graph_intent", tenant=actor.tenant_id):
            name = record["payload"]["graph"]
            if name != main.name:
                runtime._graph(name).delete()
