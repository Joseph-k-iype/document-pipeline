"""Reference-only Temporal boundaries; no server required."""

import asyncio
from types import SimpleNamespace

import pytest

pytest.importorskip("temporalio")
from knowledge_orchestrator.contracts import OrchestratorConfig, ProductSpec, WorkflowDefinition
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import ApplicationError, WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode
from temporalio.testing import ActivityEnvironment


class Host:
    def __init__(self):
        self.run_store = SimpleNamespace(durable=True)
        self.artifact_store = SimpleNamespace(durable=True)
        self.config = OrchestratorConfig(
            workflow=WorkflowDefinition(id="empty"), product=ProductSpec(id="p")
        )
        self.events = []
        self.report = object()

    def start(self, source, *, run_id=None, tenant_id="local"):
        self.events.append(("start", source, tenant_id))
        return run_id or "captured-run"

    def next_resource(self, run_id, *, tenant_id):
        return "model"

    async def aadvance(self, run_id, *, tenant_id):
        self.events.append(("advance", run_id, tenant_id))
        return {"run_id": run_id, "done": True, "next_resource": "native"}

    def get_report(self, run_id, *, tenant_id):
        self.events.append(("report", run_id, tenant_id))
        return self.report

    def cancel(self, run_id, *, tenant_id):
        self.events.append(("fence", run_id, tenant_id))


class Description:
    workflow_type = "ko.run"
    task_queue = "ko"
    status = SimpleNamespace(name="RUNNING")

    async def memo(self):
        return {"ko_run_id": "r", "ko_tenant_id": "tenant", "ko_contract": "1"}


class Client:
    def __init__(self, host, *, error=None, description=None):
        self.host, self.error = host, error
        self.description = description or Description()
        self.starts = []
        self.describes = 0

    async def start_workflow(self, workflow, request, **options):
        self.starts.append((request, options))
        if self.error:
            raise self.error
        return self

    def get_workflow_handle(self, workflow_id):
        return self

    async def describe(self):
        self.describes += 1
        return self.description

    async def result(self):
        return {"run_id": "r", "done": True}

    async def cancel(self):
        self.host.events.append(("temporal_cancel",))


@pytest.mark.asyncio
async def test_submit_preserves_source_outside_history_and_loads_result_from_store():
    from knowledge_orchestrator.temporal import TemporalExecutor

    host = Host()
    client = Client(host)
    executor = TemporalExecutor(client, host)
    handle = await executor.submit(b"private source", tenant_id="tenant", run_id="r")
    request, options = client.starts[0]
    assert set(request) == {
        "run_id",
        "tenant_id",
        "resource_queues",
        "next_resource",
        "max_transitions",
    }
    assert request["next_resource"] == "model"
    assert b"private source" not in str(request).encode()
    assert options["id_reuse_policy"] == WorkflowIDReusePolicy.REJECT_DUPLICATE
    assert options["id_conflict_policy"] == WorkflowIDConflictPolicy.FAIL
    assert await handle.status() == "RUNNING"
    assert await handle.result() is host.report
    assert not any(e[0] == "advance" for e in host.events)


@pytest.mark.asyncio
async def test_submit_context_is_forwarded_to_host_capture_outside_workflow_history(tmp_path):
    from knowledge_orchestrator.capture import FileArtifactStore, decode, encode
    from knowledge_orchestrator.contracts import RunContext
    from knowledge_orchestrator.temporal import TemporalExecutor

    class CapturingHost(Host):
        def start(self, source, *, run_id=None, tenant_id="local", context=None):
            self.context_ref = self.artifact_store.put(
                encode(context), tenant_id=tenant_id, kind="run_context"
            )
            return super().start(source, run_id=run_id, tenant_id=tenant_id)

    host = CapturingHost()
    host.artifact_store = FileArtifactStore(tmp_path / "protected")
    context = RunContext(
        actor_id="private-actor",
        workspace_id="private-workspace",
        annotations={"instruction": "private-context-marker"},
    )
    client = Client(host)
    await TemporalExecutor(client, host).submit(
        b"source", tenant_id="tenant", run_id="r", context=context
    )
    assert decode(
        host.artifact_store.get(host.context_ref, tenant_id="tenant")
    ) == context.model_dump(mode="json")
    request, options = client.starts[0]
    assert "context" not in request
    assert "private-actor" not in str((request, options))
    assert "private-workspace" not in str((request, options))
    assert "private-context-marker" not in str((request, options))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        WorkflowAlreadyStartedError("existing", "ko.run"),
        RPCError("uncertain", RPCStatusCode.UNAVAILABLE, b""),
    ],
)
async def test_duplicates_and_uncertain_starts_resolve_same_deterministic_handle(error):
    from knowledge_orchestrator.temporal import TemporalExecutor

    host = Host()
    client = Client(host, error=error)
    first = await TemporalExecutor(client, host).submit(b"secret", run_id="r", tenant_id="tenant")
    second = await TemporalExecutor(client, host).submit(b"secret", run_id="r", tenant_id="tenant")
    assert first.workflow_id == second.workflow_id
    assert len({s[1]["id"] for s in client.starts}) == 1
    assert client.describes == 2


@pytest.mark.asyncio
async def test_duplicate_rejects_unrelated_existing_workflow():
    from knowledge_orchestrator.temporal import TemporalExecutor

    host = Host()
    desc = Description()
    desc.workflow_type = "someone-else"
    client = Client(host, error=WorkflowAlreadyStartedError("existing", "other"), description=desc)
    with pytest.raises(ValueError, match="identity"):
        await TemporalExecutor(client, host).submit(b"x", run_id="r", tenant_id="tenant")


@pytest.mark.asyncio
async def test_cancel_fences_before_contacting_temporal():
    from knowledge_orchestrator.temporal import TemporalExecutor

    host = Host()
    handle = await TemporalExecutor(Client(host), host).submit(b"x", run_id="r", tenant_id="tenant")
    await handle.cancel()
    assert host.events[-2:] == [("fence", "r", "tenant"), ("temporal_cancel",)]


def test_temporal_requires_acknowledged_durable_stores_and_host_authority():
    from knowledge_orchestrator.temporal import TemporalActivities, TemporalExecutor

    host = Host()
    host.artifact_store.durable = False
    with pytest.raises(ValueError, match="durable"):
        TemporalExecutor(Client(host), host)
    with pytest.raises(ValueError, match="authorization"):
        TemporalActivities(lambda tenant_id: host)


def test_capability_manifest_requires_explicit_queue_for_custom_resources():
    from knowledge_orchestrator.temporal import TemporalExecutor

    host = Host()
    host.inspect_capabilities = lambda: {
        "plugins": [{"id": "p", "resource": "gpu"}],
        "executors": ["local"],
    }
    with pytest.raises(ValueError, match="resource"):
        TemporalExecutor(Client(host), host)
    executor = TemporalExecutor(Client(host), host, resource_queues={"gpu": "trusted-gpu"})
    assert executor.resource_queues["gpu"] == "trusted-gpu"


@pytest.mark.asyncio
async def test_activity_rejects_untrusted_payloads_and_authorization_before_factory():
    from knowledge_orchestrator.temporal import TemporalActivities

    made = []
    activities = TemporalActivities(
        lambda tenant_id: made.append(tenant_id), authorize=lambda **kw: False
    )
    with pytest.raises(ApplicationError) as denied:
        await ActivityEnvironment().run(activities.advance, {"run_id": "r", "tenant_id": "tenant"})
    assert denied.value.non_retryable and made == []
    with pytest.raises(ApplicationError):
        await ActivityEnvironment().run(
            activities.advance, {"run_id": "r", "tenant_id": "tenant", "principal": {"admin": True}}
        )
    assert made == []


@pytest.mark.asyncio
async def test_authorization_requires_explicit_true():
    from knowledge_orchestrator.temporal import TemporalActivities

    host = Host()
    activities = TemporalActivities(lambda tenant_id: host, authorize=lambda **kw: "yes")
    with pytest.raises(ApplicationError) as raised:
        await ActivityEnvironment().run(activities.advance, {"run_id": "r", "tenant_id": "tenant"})
    assert raised.value.type == "ko.policy"
    assert host.events == []


@pytest.mark.asyncio
async def test_failed_cancellation_fence_is_not_acknowledged_or_leaked_to_history():
    from knowledge_orchestrator.temporal import TemporalActivities

    host = Host()
    entered = asyncio.Event()

    async def waiting(run_id, *, tenant_id):
        entered.set()
        await asyncio.Event().wait()

    def failed_fence(*args, **kwargs):
        raise RuntimeError("private source in fence failure")

    host.aadvance, host.cancel = waiting, failed_fence
    activities = TemporalActivities(lambda tenant_id: host, authorize=lambda **kw: True)
    task = asyncio.create_task(
        ActivityEnvironment().run(activities.advance, {"run_id": "r", "tenant_id": "tenant"})
    )
    await entered.wait()
    task.cancel()
    with pytest.raises(ApplicationError) as raised:
        await task
    assert "private" not in str(raised.value)
    assert raised.value.non_retryable


@pytest.mark.asyncio
async def test_activity_heartbeats_while_core_is_awaiting_and_returns_only_receipt():
    from knowledge_orchestrator.temporal import TemporalActivities

    host = Host()

    async def waiting(run_id, *, tenant_id):
        await asyncio.sleep(0.04)
        return {"run_id": run_id, "done": True, "next_resource": "native"}

    host.aadvance = waiting
    activities = TemporalActivities(
        lambda tenant_id: host, authorize=lambda **kw: True, heartbeat_interval=0.01
    )
    env = ActivityEnvironment()
    beats = []
    env.on_heartbeat = lambda *details: beats.append(details)
    result = await env.run(activities.advance, {"run_id": "r", "tenant_id": "tenant"})
    assert result == {"run_id": "r", "done": True, "next_resource": "native"}
    assert len(beats) >= 2
    assert all(details == ({"run_id": "r"},) for details in beats)


@pytest.mark.asyncio
async def test_worker_cancellation_fences_before_acknowledging_cancellation():
    from knowledge_orchestrator.temporal import TemporalActivities

    host = Host()
    entered = asyncio.Event()

    async def waiting(run_id, *, tenant_id):
        entered.set()
        await asyncio.Event().wait()

    host.aadvance = waiting
    activities = TemporalActivities(lambda tenant_id: host, authorize=lambda **kw: True)
    task = asyncio.create_task(
        ActivityEnvironment().run(activities.advance, {"run_id": "r", "tenant_id": "tenant"})
    )
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert ("fence", "r", "tenant") in host.events


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure,retryable",
    [
        (ValueError("private document"), False),
        (TimeoutError("private prompt"), True),
        (RuntimeError("private response"), False),
    ],
)
async def test_activity_only_retries_transient_errors_without_leaking_payload(failure, retryable):
    from knowledge_orchestrator.temporal import TemporalActivities

    host = Host()

    async def failing(*args, **kwargs):
        raise failure

    host.aadvance = failing
    activities = TemporalActivities(lambda tenant_id: host, authorize=lambda **kw: True)
    with pytest.raises(ApplicationError) as raised:
        await ActivityEnvironment().run(activities.advance, {"run_id": "r", "tenant_id": "tenant"})
    assert raised.value.non_retryable is not retryable
    assert "private" not in str(raised.value)


@pytest.mark.asyncio
async def test_invalid_activity_receipt_is_blocked_before_payload_enters_history():
    from knowledge_orchestrator.temporal import TemporalActivities

    host = Host()

    async def bad(*args, **kwargs):
        return {"run_id": "r", "done": True, "next_resource": "native", "report": "private"}

    host.aadvance = bad
    activities = TemporalActivities(lambda tenant_id: host, authorize=lambda **kw: True)
    with pytest.raises(ApplicationError) as raised:
        await ActivityEnvironment().run(activities.advance, {"run_id": "r", "tenant_id": "tenant"})
    assert raised.value.non_retryable


@pytest.mark.asyncio
async def test_lost_response_retry_reroutes_without_executing_on_old_resource_queue():
    from dataclasses import replace

    from knowledge_orchestrator.temporal import TemporalActivities

    host = Host()
    activities = TemporalActivities(lambda tenant_id: host, authorize=lambda **kw: True)
    env = ActivityEnvironment()
    env.info = replace(env.info, task_queue="ko-native")
    receipt = await env.run(activities.advance, {"run_id": "r", "tenant_id": "tenant"})
    assert receipt == {"run_id": "r", "done": False, "next_resource": "model"}
    assert not any(e[0] == "advance" for e in host.events)


@pytest.mark.asyncio
async def test_workflow_routes_dynamic_resources_and_stops_at_finite_bound(monkeypatch):
    from knowledge_orchestrator.temporal import KnowledgeWorkflow

    queues = []

    async def execute(name, request, **options):
        queues.append(options["task_queue"])
        return {"run_id": "r", "done": False, "next_resource": "model"}

    monkeypatch.setattr("knowledge_orchestrator.temporal.workflow.execute_activity", execute)
    with pytest.raises(ApplicationError) as raised:
        await KnowledgeWorkflow().run(
            {
                "run_id": "r",
                "tenant_id": "t",
                "resource_queues": {"native": "n", "model": "m"},
                "next_resource": "native",
                "max_transitions": 3,
            }
        )
    assert queues == ["n", "m", "m"]
    assert raised.value.type == "ko.budget" and raised.value.non_retryable
