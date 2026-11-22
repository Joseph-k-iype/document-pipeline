"""Opt-in official local Temporal server and deterministic history replay."""

import asyncio
import os
from contextlib import AsyncExitStack
from uuid import uuid4

import pytest

pytestmark = pytest.mark.integration


def require_temporal():
    if not os.getenv("KO_TEMPORAL_INTEGRATION"):
        pytest.skip(
            "Set KO_TEMPORAL_INTEGRATION=1 to start the official local Temporal test server"
        )
    pytest.importorskip("temporalio")


@pytest.mark.asyncio
async def test_reference_history_routes_resource_workers_and_replays():
    require_temporal()
    from knowledge_orchestrator.temporal import KnowledgeWorkflow
    from temporalio import activity
    from temporalio.testing import WorkflowEnvironment
    from temporalio.worker import Replayer, Worker

    calls = []
    resources = ["native", "layout", "model", "graph", "index", "validation"]
    queue = "ko-test-" + uuid4().hex

    @activity.defn(name="ko.advance")
    async def advance(request: dict) -> dict:
        calls.append((request, activity.info().task_queue))
        index = len(calls)
        return {
            "run_id": request["run_id"],
            "done": index == len(resources),
            "next_resource": resources[min(index, len(resources) - 1)],
        }

    async with await WorkflowEnvironment.start_local() as environment:
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(
                Worker(environment.client, task_queue=queue, workflows=[KnowledgeWorkflow])
            )
            for resource in resources:
                await stack.enter_async_context(
                    Worker(
                        environment.client, task_queue=queue + "-" + resource, activities=[advance]
                    )
                )
            handle = await environment.client.start_workflow(
                KnowledgeWorkflow.run,
                {
                    "run_id": "r",
                    "tenant_id": "t",
                    "resource_queues": {r: queue + "-" + r for r in resources},
                    "next_resource": "native",
                    "max_transitions": 10,
                },
                id=queue,
                task_queue=queue,
            )
            assert await asyncio.wait_for(handle.result(), 60) == {"run_id": "r", "done": True}
            assert [q for _, q in calls] == [queue + "-" + r for r in resources]
            assert all(request == {"run_id": "r", "tenant_id": "t"} for request, _ in calls)
            history = await handle.fetch_history()
            scheduled = [
                event.activity_task_scheduled_event_attributes
                for event in history.events
                if event.HasField("activity_task_scheduled_event_attributes")
            ]
            assert [event.activity_type.name for event in scheduled] == ["ko.advance"] * 6
            assert [event.task_queue.name for event in scheduled] == [
                queue + "-" + r for r in resources
            ]
            await Replayer(workflows=[KnowledgeWorkflow]).replay_workflow(history)


@pytest.mark.asyncio
async def test_durable_core_temporal_result_stays_outside_history_and_replays(
    tmp_path, postgres_engine
):
    require_temporal()
    from knowledge_orchestrator import (
        CapturePolicy,
        Orchestrator,
        OrchestratorConfig,
        PluginRegistry,
        ProductSpec,
        StepPlugin,
        StepSpec,
        WorkflowDefinition,
    )
    from knowledge_orchestrator.capture import FileArtifactStore
    from knowledge_orchestrator.stores import PostgresRunStore
    from knowledge_orchestrator.temporal import KnowledgeWorkflow, TemporalExecutor, build_workers
    from temporalio.testing import WorkflowEnvironment
    from temporalio.worker import Replayer

    calls = []

    async def parse(inputs, context, config):
        calls.append("native")
        return {"text": inputs["source"].decode()}

    async def model(inputs, context, config):
        calls.append("model")
        return {"result": inputs["text"] + " private response"}

    registry = (
        PluginRegistry()
        .register(
            StepPlugin(
                id="parse",
                revision="1",
                execute=parse,
                inputs={"source": "bytes"},
                outputs={"text": "text"},
            )
        )
        .register(
            StepPlugin(
                id="model",
                revision="1",
                execute=model,
                inputs={"text": "text"},
                outputs={"result": "text"},
                resource="model",
            )
        )
    )
    config = OrchestratorConfig(
        workflow=WorkflowDefinition(
            id="f",
            steps=(
                StepSpec(
                    id="parse",
                    plugin="parse",
                    inputs={"source": "$source"},
                    outputs={"text": "text"},
                ),
                StepSpec(
                    id="model",
                    plugin="model",
                    inputs={"text": "parse.text"},
                    outputs={"result": "text"},
                ),
            ),
        ),
        product=ProductSpec(id="p"),
        capture=CapturePolicy(retention_seconds=3600),
    )
    store = PostgresRunStore(postgres_engine)
    store.initialize()
    artifacts = FileArtifactStore(tmp_path / "artifacts")

    def factory(tenant_id):
        return Orchestrator(config, registry=registry, run_store=store, artifact_store=artifacts)

    queue = "ko-durable-" + uuid4().hex
    async with await WorkflowEnvironment.start_local() as environment:
        async with AsyncExitStack() as stack:
            for worker in build_workers(
                environment.client,
                factory,
                authorize=lambda **kw: kw["tenant_id"] == "tenant",
                task_queue=queue,
            ):
                await stack.enter_async_context(worker)
            executor = TemporalExecutor(environment.client, factory("tenant"), task_queue=queue)
            handle = await executor.submit(
                b"private original source", tenant_id="tenant", run_id="r"
            )
            report = await asyncio.wait_for(handle.result(), 60)
            assert report.run_id == "r" and report.durability == "durable"
            assert calls == ["native", "model"]
            repeated = await executor.submit(
                b"private original source", tenant_id="tenant", run_id="r"
            )
            assert repeated.workflow_id == handle.workflow_id
            assert await repeated.result() == report
            history = await environment.client.get_workflow_handle(
                handle.workflow_id
            ).fetch_history()
            assert "private original source" not in history.to_json()
            assert "private response" not in history.to_json()
            await Replayer(workflows=[KnowledgeWorkflow]).replay_workflow(history)
