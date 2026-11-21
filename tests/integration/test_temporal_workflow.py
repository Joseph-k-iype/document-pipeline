import asyncio
import os
import uuid

import pytest
from postgres_test_support import postgres_test_url

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
async def test_real_temporal_workflow_uses_separate_resource_workers(tmp_path):
    if not os.getenv("KDOCS_TEMPORAL_INTEGRATION"):
        pytest.skip("Set KDOCS_TEMPORAL_INTEGRATION=1 to start the official Temporal test server")
    from temporalio.testing import WorkflowEnvironment
    from temporalio.worker import Worker

    from knowledge_docs.contracts import ProcessingContext
    from knowledge_docs.runtime.artifacts import LocalArtifactStore
    from knowledge_docs.runtime.ledger import Ledger
    from knowledge_docs.runtime.temporal import DocumentActivities, DocumentWorkflow

    artifacts = LocalArtifactStore(tmp_path / "objects")
    ledger = Ledger(postgres_test_url(f"{tmp_path}/ops.db"))
    source = artifacts.put(
        b"Durable workflow evidence.", tenant_id="t", kind="source", content_type="text/plain"
    )
    queue = "test-" + uuid.uuid4().hex
    request = {
        "queue_prefix": queue,
        "source": source.model_dump(),
        "document_id": "d",
        "context": ProcessingContext(
            tenant_id="t", workspace_id="w", source_policy_ref="p"
        ).model_dump(),
    }
    activities = DocumentActivities(ledger, artifacts)
    async with await WorkflowEnvironment.start_local() as env:
        async with (
            Worker(env.client, task_queue=queue, workflows=[DocumentWorkflow]),
            Worker(
                env.client,
                task_queue=queue + "-native",
                activities=[activities.profile, activities.parse, activities.chunk],
                max_concurrent_activities=2,
            ),
            Worker(
                env.client,
                task_queue=queue + "-layout",
                activities=[activities.parse],
                max_concurrent_activities=1,
            ),
        ):
            result = await asyncio.wait_for(
                env.client.execute_workflow(
                    DocumentWorkflow.run, request, id=queue, task_queue=queue
                ),
                timeout=60,
            )
            assert result["chunk_generation_id"]


@pytest.mark.asyncio
async def test_real_temporal_runtime_job_replay_uses_authoritative_acceptance(tmp_path):
    if not os.getenv("KDOCS_TEMPORAL_INTEGRATION"):
        pytest.skip("Set KDOCS_TEMPORAL_INTEGRATION=1 for the cached official Temporal test server")
    from temporalio.testing import WorkflowEnvironment
    from temporalio.worker import Replayer, Worker

    from knowledge_docs.runtime.security import Principal
    from knowledge_docs.runtime.temporal import DocumentActivities, DocumentWorkflow
    from knowledge_docs.workbench.service import Settings, WorkbenchService

    runtime = WorkbenchService(
        Settings(data_dir=tmp_path, database_url=postgres_test_url("runtime"))
    )
    principal = Principal(tenant_id="t", actor_id="op", roles=["operator"])
    job = runtime.submit_files(
        [("doc.txt", "text/plain", b"Authoritative Temporal processing.")], principal
    )[0]
    queue = "runtime-" + uuid.uuid4().hex
    calls = []
    original = runtime.executor.process

    def process(*args, **kwargs):
        calls.append(True)
        return original(*args, **kwargs)

    runtime.executor.process = process
    activities = DocumentActivities(
        runtime.ledger,
        runtime.artifacts,
        runtime=runtime,
        principal_resolver=lambda tenant, actor: principal,
        allowed_tenants={"t"},
    )
    request = {
        "queue_prefix": queue,
        "operation": {
            "tenant_id": "t",
            "operation_id": job["id"],
            "actor_id": "op",
            "stage": "process",
        },
    }
    async with await WorkflowEnvironment.start_local() as env:
        async with (
            Worker(env.client, task_queue=queue, workflows=[DocumentWorkflow]),
            Worker(
                env.client,
                task_queue=queue + "-native",
                activities=[activities.document_stage],
                max_concurrent_activities=2,
            ),
            Worker(
                env.client,
                task_queue=queue + "-model",
                activities=[activities.document_stage, activities.release_stage],
                max_concurrent_activities=1,
            ),
            Worker(
                env.client,
                task_queue=queue + "-graph",
                activities=[activities.document_stage],
                max_concurrent_activities=1,
            ),
        ):
            handle = await env.client.start_workflow(
                DocumentWorkflow.run, request, id=queue, task_queue=queue
            )
            result = await asyncio.wait_for(handle.result(), 60)
            repeated = await asyncio.wait_for(
                env.client.execute_workflow(
                    DocumentWorkflow.run, request, id=queue + "-repeated", task_queue=queue
                ),
                60,
            )
            assert result == repeated and result["state"] == "complete" and len(calls) == 1
            history = await handle.fetch_history()
            names = [
                event.activity_task_scheduled_event_attributes.activity_type.name
                for event in history.events
                if event.HasField("activity_task_scheduled_event_attributes")
            ]
            assert names == ["kdocs.document_stage"] * 5
            queues = [
                event.activity_task_scheduled_event_attributes.task_queue.name
                for event in history.events
                if event.HasField("activity_task_scheduled_event_attributes")
            ]
            assert queues == [
                queue + suffix for suffix in ["-native", "-native", "-model", "-graph", "-native"]
            ]
            assert "Authoritative Temporal processing" not in history.to_json()
            await Replayer(workflows=[DocumentWorkflow]).replay_workflow(history)


@pytest.mark.asyncio
async def test_real_temporal_release_phases_execute_reference_stores_and_replay(tmp_path):
    if not os.getenv("KDOCS_TEMPORAL_INTEGRATION") or not os.getenv("KDOCS_INTEGRATION"):
        pytest.skip("Requires reference stores and the official local Temporal server")
    import json

    import httpx
    from temporalio import activity
    from temporalio.testing import WorkflowEnvironment
    from temporalio.worker import Replayer, Worker

    from knowledge_docs.intelligence.openrouter import OpenRouter, OpenRouterConfig
    from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
    from knowledge_docs.runtime.extensions import RuntimeAdapters
    from knowledge_docs.runtime.security import Principal
    from knowledge_docs.runtime.temporal import (
        DocumentActivities,
        DocumentWorkflow,
        ReleaseWorkflow,
    )

    calls = []

    def answer(request):
        if request.url.path.endswith("/embeddings"):
            calls.append(("embedding", activity.info().task_queue))
            body = json.loads(request.content)
            return httpx.Response(
                200,
                json={
                    "model": body["model"],
                    "data": [
                        {"index": i, "embedding": [0.1, 0.2, 0.3]}
                        for i, _ in enumerate(body["input"])
                    ],
                    "usage": {"prompt_tokens": 1, "total_tokens": 1},
                },
            )
        calls.append(("model", activity.info().task_queue))
        block = json.loads(json.loads(request.content)["messages"][1]["content"])["blocks"][0]
        output = {
            "entities": [
                {
                    "mention_id": "a",
                    "label": "Acme",
                    "class_uri": "urn:temporal:Company",
                    "block_id": block["block_id"],
                    "start": 0,
                    "end": 4,
                    "quote": "Acme",
                }
            ],
            "assertions": [
                {
                    "subject_mention": "a",
                    "predicate_uri": "urn:temporal:produces",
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
    assert settings.database_url and settings.falkordb_url and settings.elasticsearch_url
    model = OpenRouter(
        OpenRouterConfig(api_key="fixture", model="fixture"), transport=httpx.MockTransport(answer)
    )
    runtime = DocumentRuntime(settings, adapters=RuntimeAdapters(model=model))
    actor = Principal(
        tenant_id="temporal_" + uuid.uuid4().hex,
        actor_id="operator",
        roles=["operator", "curator", "viewer"],
    )
    ontology = runtime.import_ontology(
        {
            "content": "@prefix ex:<urn:temporal:> . @prefix owl:<http://www.w3.org/2002/07/owl#> . ex:Company a owl:Class . ex:produces a owl:DatatypeProperty ."
        },
        actor,
    )
    model.config = model.config.model_copy(
        update={"embedding_model": "fixture-embedding", "dimensions": 3}
    )
    job = runtime.submit_files(
        [("source.txt", "text/plain", b"Acme produces components.")],
        actor,
        ontology_version_id=ontology["version_id"],
        allow_external_processing=True,
        strategy="semantic",
    )[0]
    for method, label in [
        ("integrate_candidates", "graph"),
        ("_validate_release", "validation"),
        ("_embed_release", "embed"),
        ("_project_release", "index"),
        ("_accept_release", "accept"),
    ]:
        original = getattr(runtime, method)

        def wrapper(*args, _original=original, _label=label, **kwargs):
            calls.append((_label, activity.info().task_queue))
            return _original(*args, **kwargs)

        setattr(runtime, method, wrapper)
    activities = DocumentActivities(
        runtime.ledger,
        runtime.artifacts,
        runtime=runtime,
        principal_resolver=lambda *a: actor,
        allowed_tenants={actor.tenant_id},
    )
    queue = "phases-" + uuid.uuid4().hex
    async with await WorkflowEnvironment.start_local() as env:
        async with (
            Worker(env.client, task_queue=queue, workflows=[DocumentWorkflow, ReleaseWorkflow]),
            Worker(
                env.client,
                task_queue=queue + "-native",
                activities=[activities.document_stage, activities.release_stage],
                max_concurrent_activities=2,
            ),
            Worker(
                env.client,
                task_queue=queue + "-model",
                activities=[activities.document_stage, activities.release_stage],
                max_concurrent_activities=1,
            ),
            Worker(
                env.client,
                task_queue=queue + "-graph",
                activities=[activities.document_stage, activities.release_stage],
                max_concurrent_activities=1,
            ),
            Worker(
                env.client,
                task_queue=queue + "-validation",
                activities=[activities.release_stage],
                max_concurrent_activities=1,
            ),
            Worker(
                env.client,
                task_queue=queue + "-index",
                activities=[activities.release_stage],
                max_concurrent_activities=1,
            ),
        ):
            await asyncio.wait_for(
                env.client.execute_workflow(
                    DocumentWorkflow.run,
                    {
                        "queue_prefix": queue,
                        "operation": {
                            "tenant_id": actor.tenant_id,
                            "actor_id": actor.actor_id,
                            "operation_id": job["id"],
                        },
                    },
                    id=queue + "-document",
                    task_queue=queue,
                ),
                90,
            )
            assert (
                runtime.document(job["document_id"], actor)["metadata"]["executed_chunk_strategy"]
                == "semantic"
            )
            from knowledge_docs.semantic import AssertionDecision, GraphMutation

            graph = runtime.graph_for(actor)
            assertions = graph.assertions(states=["candidate"], require_complete=True)
            assert assertions
            runtime.write_graph(
                GraphMutation(
                    operation_id="review_" + uuid.uuid4().hex,
                    expected_revision=graph.head()["revision"],
                    decisions=[
                        AssertionDecision(
                            id=item["id"],
                            state="human_verified",
                            rationale="Inspected synthetic fixture source",
                            actor_id=actor.actor_id,
                        )
                        for item in assertions
                    ],
                ),
                actor,
            )
            with runtime.ledger.corpus_guard(actor.tenant_id, "default", exclusive=True):
                release_id = runtime._prepare_release(
                    {"name": "Temporal staged release", "document_ids": [job["document_id"]]}, actor
                )
            release = {"id": release_id}
            operation = {
                "tenant_id": actor.tenant_id,
                "actor_id": actor.actor_id,
                "operation_id": release["id"],
                "stage": "release",
            }
            handle = await env.client.start_workflow(
                ReleaseWorkflow.run,
                {"queue_prefix": queue, "operation": operation},
                id=queue + "-release",
                task_queue=queue,
            )
            receipt = await asyncio.wait_for(handle.result(), 120)
            assert receipt["state"] == "ready"
            current = runtime._get("release", release["id"], actor)["payload"]
            assert current["state"] == "ready" and len(current["stage_receipts"]) == 5
            history = await handle.fetch_history()
            scheduled = [
                event.activity_task_scheduled_event_attributes
                for event in history.events
                if event.HasField("activity_task_scheduled_event_attributes")
            ]
            assert [event.task_queue.name for event in scheduled] == [
                queue + suffix
                for suffix in ["-graph", "-validation", "-model", "-index", "-native"]
            ]
            assert [event.activity_type.name for event in scheduled] == ["kdocs.release_stage"] * 5
            assert "Acme produces components" not in history.to_json()
            await Replayer(workflows=[ReleaseWorkflow]).replay_workflow(history)
            again = await asyncio.wait_for(
                env.client.execute_workflow(
                    ReleaseWorkflow.run,
                    {"queue_prefix": queue, "operation": operation},
                    id=queue + "-release-repeated",
                    task_queue=queue,
                ),
                60,
            )
            assert again == receipt
            assert calls.count(("model", queue + "-model")) == 1
            assert calls.count(("embedding", queue + "-model")) >= 1
            assert all(
                task_queue == queue + "-model" for kind, task_queue in calls if kind == "embedding"
            )
            assert ("embed", queue + "-model") in calls
            assert (
                ("graph", queue + "-graph") in calls
                and ("validation", queue + "-validation") in calls
                and ("index", queue + "-index") in calls
                and ("accept", queue + "-native") in calls
            )
    from knowledge_docs.adapters.elastic import ElasticSearch
    from knowledge_docs.adapters.falkor import FalkorGraph

    for graph in [current["graph"], current["next_graph"]]:
        FalkorGraph(settings.falkordb_url, graph).delete()
    ElasticSearch(settings.elasticsearch_url, current["index"]).delete()
