import pytest
from postgres_test_support import postgres_test_url


@pytest.mark.asyncio
async def test_temporal_activities_preserve_artifact_references_and_reuse_accepted_parse(tmp_path):
    from temporalio.testing import ActivityEnvironment

    from knowledge_docs.contracts import ProcessingContext
    from knowledge_docs.runtime.artifacts import LocalArtifactStore
    from knowledge_docs.runtime.ledger import Ledger
    from knowledge_docs.runtime.temporal import DocumentActivities

    artifacts = LocalArtifactStore(tmp_path / "objects")
    ledger = Ledger(postgres_test_url(f"{tmp_path}/ops.db"))
    source = artifacts.put(
        b"Temporal stores references, not source text.",
        tenant_id="t",
        kind="source",
        content_type="text/plain",
    )
    request = {
        "source": source.model_dump(),
        "document_id": "doc",
        "context": ProcessingContext(
            tenant_id="t", workspace_id="w", source_policy_ref="p"
        ).model_dump(),
    }
    activities = DocumentActivities(ledger, artifacts)
    env = ActivityEnvironment()
    profile = await env.run(activities.profile, request)
    assert profile["resource_class"] == "native"
    parsed = await env.run(activities.parse, request)
    assert "source text" not in str(parsed)
    assert await env.run(activities.parse, request) == parsed
    chunked = await env.run(activities.chunk, {**request, "parse": parsed})
    assert chunked["chunk_generation_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "engine,resource",
    [("mineru", "layout"), ("marker", "layout"), ("custom", "layout"), ("pypdf", "native")],
)
async def test_temporal_profile_uses_declared_parser_resource_class(tmp_path, engine, resource):
    from types import SimpleNamespace

    from temporalio.testing import ActivityEnvironment

    from knowledge_docs.contracts import ParserCapabilities, ProcessingContext
    from knowledge_docs.runtime.artifacts import LocalArtifactStore
    from knowledge_docs.runtime.ledger import Ledger
    from knowledge_docs.runtime.temporal import DocumentActivities

    class Client:
        def profile(self, *args, **kwargs):
            return SimpleNamespace(recommended_engine=engine)

        def inspect_capabilities(self):
            return [
                ParserCapabilities(
                    engine_id=engine,
                    version="test",
                    formats=["application/pdf"],
                    resource_class=resource,
                )
            ]

    artifacts = LocalArtifactStore(tmp_path / "objects")
    source = artifacts.put(b"opaque", tenant_id="t", kind="source", content_type="application/pdf")
    activities = DocumentActivities(
        Ledger(postgres_test_url(f"{tmp_path}/db")), artifacts, client=Client()
    )
    result = await ActivityEnvironment().run(
        activities.profile,
        {
            "source": source.model_dump(),
            "context": ProcessingContext(
                tenant_id="t", workspace_id="w", source_policy_ref="p"
            ).model_dump(),
        },
    )
    assert result["resource_class"] == resource


def test_stage_envelopes_reject_source_text_and_unbounded_batches():
    from pydantic import ValidationError

    from knowledge_docs.runtime.stages import StageRequest

    with pytest.raises(ValidationError):
        StageRequest(tenant_id="t", operation_id="job", stage="process", text="source text")
    with pytest.raises(ValidationError):
        StageRequest(tenant_id="t", operation_id="x" * 1000, stage="process")


@pytest.mark.asyncio
async def test_runtime_activity_reuses_completed_job_without_parsing(tmp_path):
    from temporalio.testing import ActivityEnvironment

    from knowledge_docs.runtime.security import Principal
    from knowledge_docs.runtime.temporal import DocumentActivities
    from knowledge_docs.workbench.service import Settings, WorkbenchService

    runtime = WorkbenchService(
        Settings(data_dir=tmp_path, database_url=postgres_test_url("runtime"))
    )
    principal = Principal(tenant_id="t", actor_id="op", roles=["operator"])
    job = runtime.submit_files([("doc.txt", "text/plain", b"Do not parse twice.")], principal)[0]
    runtime.run_pending()
    runtime.executor.process = lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("duplicate parse")
    )
    activities = DocumentActivities(
        runtime.ledger,
        runtime.artifacts,
        runtime=runtime,
        principal_resolver=lambda tenant, actor: principal,
        allowed_tenants={"t"},
    )
    request = {"tenant_id": "t", "operation_id": job["id"], "stage": "process", "actor_id": "op"}
    receipt = await ActivityEnvironment().run(activities.process, request)
    assert receipt["state"] == "complete" and receipt["artifact"]["sha256"]
    assert "Do not parse twice" not in str(receipt)


@pytest.mark.asyncio
async def test_runtime_activity_cancellation_fences_late_worker(tmp_path):
    import asyncio
    import threading
    from types import SimpleNamespace

    from temporalio.testing import ActivityEnvironment

    from knowledge_docs.errors import ConflictError
    from knowledge_docs.runtime.artifacts import LocalArtifactStore
    from knowledge_docs.runtime.ledger import Ledger
    from knowledge_docs.runtime.security import Principal
    from knowledge_docs.runtime.temporal import DocumentActivities

    ledger = Ledger(postgres_test_url(f"{tmp_path}/cancel.db"))
    ledger.put(
        "job",
        "j",
        {
            "state": "queued",
            "document_id": "d",
            "principal": {"tenant_id": "t", "actor_id": "op", "roles": ["operator"]},
        },
        tenant="t",
    )
    ledger.enqueue("j", "t", "documents", {"job_id": "j"})
    started, finish = threading.Event(), threading.Event()

    def execute(claim, owner, *, principal=None):
        started.set()
        assert finish.wait(5)
        with pytest.raises(ConflictError):
            ledger.commit_claim(claim, records=[{"kind": "document", "id": "late", "payload": {}}])

    principal = Principal(tenant_id="t", actor_id="op", roles=["operator"])
    runtime = SimpleNamespace(
        settings=SimpleNamespace(mode="local"),
        ledger=ledger,
        queue_kind="documents",
        _run_job=execute,
        authorization=SimpleNamespace(require_document=lambda *a: None),
    )
    activities = DocumentActivities(
        ledger,
        LocalArtifactStore(tmp_path / "objects"),
        runtime=runtime,
        principal_resolver=lambda tenant, actor: principal,
    )
    env = ActivityEnvironment()
    task = asyncio.create_task(
        env.run(activities.process, {"tenant_id": "t", "operation_id": "j", "actor_id": "op"})
    )
    assert await asyncio.to_thread(started.wait, 5)
    env.cancel()
    # The activity must invalidate SQL acceptance before the external worker finishes.
    for _ in range(50):
        if ledger.get("job", "j", tenant="t")["payload"]["state"] == "cancelled":
            break
        await asyncio.sleep(0.01)
    assert ledger.get("job", "j", tenant="t")["payload"]["state"] == "cancelled"
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert ledger.get("document", "late", tenant="t") is None


@pytest.mark.asyncio
async def test_temporal_auto_fallback_is_admitted_to_heavy_resource_queue(tmp_path):
    from types import SimpleNamespace

    from temporalio.testing import ActivityEnvironment

    from knowledge_docs.contracts import ParserCapabilities, ProcessingContext
    from knowledge_docs.runtime.artifacts import LocalArtifactStore
    from knowledge_docs.runtime.ledger import Ledger
    from knowledge_docs.runtime.temporal import DocumentActivities

    class Client:
        def profile(self, *args, **kwargs):
            return SimpleNamespace(recommended_engine="light")

        def inspect_capabilities(self):
            return [
                ParserCapabilities(
                    engine_id=id, version="1", formats=["application/pdf"], resource_class=resource
                )
                for id, resource in [("light", "native"), ("mineru", "layout")]
            ]

    artifacts = LocalArtifactStore(tmp_path / "objects")
    source = artifacts.put(b"opaque", tenant_id="t", kind="source", content_type="application/pdf")
    activities = DocumentActivities(
        Ledger(postgres_test_url(f"{tmp_path}/db")), artifacts, client=Client()
    )
    result = await ActivityEnvironment().run(
        activities.profile,
        {
            "source": source.model_dump(),
            "context": ProcessingContext(
                tenant_id="t", workspace_id="w", source_policy_ref="p"
            ).model_dump(),
        },
    )
    assert result["resource_class"] == "layout"


def test_shared_temporal_worker_requires_live_server_principal_resolver(tmp_path):
    from types import SimpleNamespace

    from knowledge_docs.runtime.temporal import DocumentActivities

    with pytest.raises(ValueError, match="principal resolver"):
        DocumentActivities(
            None, None, runtime=SimpleNamespace(settings=SimpleNamespace(mode="shared"))
        )


@pytest.mark.asyncio
async def test_release_activity_delegates_to_runtime_builder_and_returns_only_refs(tmp_path):
    import threading
    from types import SimpleNamespace

    from temporalio.testing import ActivityEnvironment

    from knowledge_docs.runtime.artifacts import LocalArtifactStore
    from knowledge_docs.runtime.ledger import Ledger
    from knowledge_docs.runtime.security import Principal
    from knowledge_docs.runtime.temporal import DocumentActivities

    ledger = Ledger(postgres_test_url(f"{tmp_path}/db"))
    artifacts = LocalArtifactStore(tmp_path / "objects")
    manifest = artifacts.put(
        b'{"private": "release body"}',
        tenant_id="t",
        kind="manifest",
        content_type="application/json",
    )
    principal = Principal(tenant_id="t", actor_id="op", roles=["operator"])
    calls = []

    def resume(id, who):
        calls.append((id, who.actor_id))
        return {"state": "ready", "manifest": manifest.model_dump(), "graph": "g", "index": "i"}

    runtime = SimpleNamespace(
        settings=SimpleNamespace(mode="local"), _execution=threading.local(), resume_release=resume
    )
    activities = DocumentActivities(
        ledger, artifacts, runtime=runtime, principal_resolver=lambda tenant, actor: principal
    )
    result = await ActivityEnvironment().run(
        activities.release,
        {"tenant_id": "t", "actor_id": "op", "operation_id": "r", "stage": "release"},
    )
    assert calls == [("r", "op")] and result["state"] == "ready"
    assert "release body" not in str(result)


@pytest.mark.asyncio
async def test_release_activity_cancellation_never_cancels_successor_claim(tmp_path):
    import asyncio
    import threading
    from types import SimpleNamespace

    from temporalio.testing import ActivityEnvironment

    from knowledge_docs.runtime.artifacts import LocalArtifactStore
    from knowledge_docs.runtime.ledger import Ledger
    from knowledge_docs.runtime.security import Principal
    from knowledge_docs.runtime.temporal import DocumentActivities

    current = [100.0]
    ledger = Ledger(postgres_test_url(f"{tmp_path}/db"), clock=lambda: current[0])
    ledger.put("release", "r", {"state": "building"}, tenant="t")
    principal = Principal(tenant_id="t", actor_id="op", roles=["operator"])
    started, finish = threading.Event(), threading.Event()
    runtime = SimpleNamespace(settings=SimpleNamespace(mode="local"), _execution=threading.local())
    replacement = []

    def resume(id, who):
        claim = ledger.acquire_claim(
            "release-build:r", tenant="t", kind="release.build", owner="old", lease_seconds=5
        )
        runtime._execution.on_claim(claim)
        current[0] = 106
        replacement.append(
            ledger.acquire_claim("release-build:r", tenant="t", kind="release.build", owner="new")
        )
        ledger.put("release", "r", {"state": "building", "owner": "new"}, tenant="t")
        started.set()
        assert finish.wait(5)
        return {"state": "ready"}

    runtime.resume_release = resume
    activities = DocumentActivities(
        ledger,
        LocalArtifactStore(tmp_path / "objects"),
        runtime=runtime,
        principal_resolver=lambda tenant, actor: principal,
    )
    env = ActivityEnvironment()
    task = asyncio.create_task(
        env.run(
            activities.release,
            {"tenant_id": "t", "actor_id": "op", "operation_id": "r", "stage": "release"},
        )
    )
    assert await asyncio.to_thread(started.wait, 5)
    env.cancel()
    await asyncio.sleep(0.05)
    ledger.assert_claim(replacement[0])
    assert ledger.get("release", "r", tenant="t")["payload"]["owner"] == "new"
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_temporal_current_viewer_cannot_execute_captured_curator_job(tmp_path):
    from temporalio.exceptions import ApplicationError
    from temporalio.testing import ActivityEnvironment

    from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
    from knowledge_docs.runtime.extensions import RuntimeAdapters
    from knowledge_docs.runtime.security import Principal
    from knowledge_docs.runtime.temporal import DocumentActivities

    class Executor:
        calls = 0

        def process(self, *args, **kwargs):
            self.calls += 1
            pytest.fail("Revoked authoring role reached the executor")

    executor = Executor()
    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime")),
        adapters=RuntimeAdapters(executor=executor),
    )
    captured = Principal(tenant_id="t", actor_id="author", roles=["curator"])
    job = runtime.submit_files(
        [("source.txt", "text/plain", b"Private captured document.")], captured
    )[0]
    current = captured.model_copy(update={"roles": ["viewer"]})
    resolved = []

    def resolve(tenant, actor):
        resolved.append((tenant, actor))
        return current

    activities = DocumentActivities(
        runtime.ledger,
        runtime.artifacts,
        runtime=runtime,
        principal_resolver=resolve,
        allowed_tenants={"t"},
    )
    with pytest.raises(ApplicationError) as error:
        await ActivityEnvironment().run(
            activities.process,
            {"tenant_id": "t", "operation_id": job["id"], "actor_id": "author", "stage": "process"},
        )
    assert error.value.non_retryable
    assert resolved == [("t", "author")] and executor.calls == 0
    failed = runtime._get("job", job["id"], captured)["payload"]
    assert failed["state"] == "failed" and failed["error"]["code"] == "policy_denied"
    assert runtime.ledger.get("document", job["document_id"], tenant="t") is None
    assert runtime.ledger.list("artifact", tenant="t") == []


@pytest.mark.asyncio
async def test_runtime_workflow_executes_actual_stage_chain_on_separate_resource_queues(
    monkeypatch,
):
    from knowledge_docs.runtime.temporal import DocumentWorkflow, workflow

    calls = []
    chain = {
        "route": ("prepare", "layout"),
        "prepare": ("extract", "model"),
        "extract": ("integrate", "graph"),
        "integrate": ("activate", "native"),
        "activate": (None, None),
    }

    async def execute(name, request, **options):
        calls.append((name, request["stage"], options["task_queue"]))
        next_stage, resource = chain[request["stage"]]
        return {
            "stage": request["stage"],
            "state": "complete",
            "next_stage": next_stage,
            "next_resource_class": resource,
            "artifact": {"key": "t/opaque"},
        }

    monkeypatch.setattr(workflow, "execute_activity", execute)
    receipt = await DocumentWorkflow().run(
        {
            "queue_prefix": "q",
            "operation": {
                "tenant_id": "t",
                "operation_id": "j",
                "actor_id": "a",
                "stage": "process",
            },
        }
    )
    assert receipt["stage"] == "activate"
    assert calls == [
        ("kdocs.document_stage", "route", "q-native"),
        ("kdocs.document_stage", "prepare", "q-layout"),
        ("kdocs.document_stage", "extract", "q-model"),
        ("kdocs.document_stage", "integrate", "q-graph"),
        ("kdocs.document_stage", "activate", "q-native"),
    ]


@pytest.mark.asyncio
async def test_runtime_document_stage_activity_cannot_run_whole_job(tmp_path):

    from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
    from knowledge_docs.runtime.security import Principal
    from knowledge_docs.runtime.temporal import DocumentActivities

    runtime = DocumentRuntime(
        RuntimeSettings(
            data_dir=tmp_path,
            parser_configuration={"bridges": [], "native_layout": False},
            database_url=postgres_test_url("runtime"),
        )
    )
    principal = Principal(tenant_id="t", actor_id="a", roles=["curator"])
    job = runtime.submit_files([("source.txt", "text/plain", b"Stage-owned source.")], principal)[0]
    runtime._run_job = lambda *a, **k: pytest.fail("monolithic pipeline reached")
    activities = DocumentActivities(
        runtime.ledger, runtime.artifacts, runtime=runtime, principal_resolver=lambda *a: principal
    )
    assert hasattr(activities, "document_stage"), "Actual stage activity is absent"
    receipt = await stage_environment("native").run(
        activities.document_stage,
        {
            "tenant_id": "t",
            "operation_id": job["id"],
            "actor_id": "a",
            "stage": "route",
            "resource_class": "native",
        },
    )
    assert receipt["next_stage"] == "prepare"
    assert runtime.ledger.get("document", job["document_id"], tenant="t") is None


@pytest.mark.asyncio
async def test_actual_stage_revoked_author_fails_captured_job_before_work(tmp_path):
    from temporalio.exceptions import ApplicationError

    from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
    from knowledge_docs.runtime.security import Principal
    from knowledge_docs.runtime.temporal import DocumentActivities

    runtime = DocumentRuntime(
        RuntimeSettings(
            data_dir=tmp_path,
            parser_configuration={"bridges": [], "native_layout": False},
            database_url=postgres_test_url("runtime"),
        )
    )
    captured = Principal(tenant_id="t", actor_id="a", roles=["curator"])
    job = runtime.submit_files(
        [("source.txt", "text/plain", b"Current author required.")], captured
    )[0]
    runtime.executor.process = lambda *a, **k: pytest.fail("revoked actor reached parser")
    current = captured.model_copy(update={"roles": ["viewer"]})
    activities = DocumentActivities(
        runtime.ledger, runtime.artifacts, runtime=runtime, principal_resolver=lambda *a: current
    )
    with pytest.raises(ApplicationError) as error:
        await stage_environment("native").run(
            activities.document_stage,
            {"tenant_id": "t", "actor_id": "a", "operation_id": job["id"], "stage": "route"},
        )
    assert error.value.non_retryable
    failed = runtime.ledger.get("job", job["id"], tenant="t")["payload"]
    assert failed["state"] == "failed" and failed["error"]["code"] == "policy_denied"


@pytest.mark.asyncio
async def test_actual_stage_rejects_a_resource_queue_mismatching_the_declared_class(tmp_path):
    from dataclasses import replace

    from temporalio.exceptions import ApplicationError
    from temporalio.testing import ActivityEnvironment

    from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
    from knowledge_docs.runtime.security import Principal
    from knowledge_docs.runtime.temporal import DocumentActivities

    runtime = DocumentRuntime(
        RuntimeSettings(
            data_dir=tmp_path,
            parser_configuration={"bridges": [], "native_layout": False},
            database_url=postgres_test_url("runtime"),
        )
    )
    actor = Principal(tenant_id="t", actor_id="a", roles=["curator"])
    job = runtime.submit_files(
        [("source.txt", "text/plain", b"Wrong physical worker queue.")], actor
    )[0]
    activities = DocumentActivities(
        runtime.ledger, runtime.artifacts, runtime=runtime, principal_resolver=lambda *a: actor
    )
    env = ActivityEnvironment()
    env.info = replace(env.info, task_queue="q-layout")
    with pytest.raises(ApplicationError, match="resource queue"):
        await env.run(
            activities.document_stage,
            {
                "tenant_id": "t",
                "actor_id": "a",
                "operation_id": job["id"],
                "stage": "route",
                "resource_class": "native",
            },
        )
    assert runtime.ledger.list("document_stage", tenant="t") == []


def stage_environment(resource):
    from dataclasses import replace

    from temporalio.testing import ActivityEnvironment

    env = ActivityEnvironment()
    env.info = replace(env.info, task_queue="test-" + resource)
    return env


@pytest.mark.asyncio
async def test_release_activity_resolves_captured_operation_manifest_and_updates_lifecycle(
    tmp_path,
):
    from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
    from knowledge_docs.runtime.security import Principal
    from knowledge_docs.runtime.temporal import DocumentActivities

    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime"))
    )
    principal = Principal(tenant_id="t", actor_id="op", roles=["operator"])
    runtime._prepare_release = lambda *args: "release-manifest"
    operation = runtime.release_operations.submit_release({}, principal)
    seen = []

    def stage(request, actor):
        seen.append(request.operation_id)
        return dict(
            tenant_id="t",
            operation_id=request.operation_id,
            stage=request.stage,
            resource_class=request.resource_class,
            state="ready",
        )

    runtime.run_release_stage = stage
    activities = DocumentActivities(
        runtime.ledger,
        runtime.artifacts,
        runtime=runtime,
        principal_resolver=lambda *args: principal,
    )
    result = await stage_environment("native").run(
        activities.release_stage,
        dict(
            tenant_id="t",
            actor_id="op",
            operation_id=operation["id"],
            stage="release_accept",
            resource_class="native",
        ),
    )
    assert seen == ["release-manifest"]
    assert result["operation_id"] == operation["id"]
    assert runtime.release_operations.status(operation["id"], principal)["state"] == "complete"


@pytest.mark.asyncio
async def test_release_operation_activity_cancellation_is_durable_before_late_worker_returns(
    tmp_path,
):
    import asyncio
    import threading

    from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
    from knowledge_docs.runtime.security import Principal
    from knowledge_docs.runtime.temporal import DocumentActivities

    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime"))
    )
    principal = Principal(tenant_id="t", actor_id="op", roles=["operator"])
    runtime._prepare_release = lambda *args: "release-manifest"
    operation = runtime.release_operations.submit_release({}, principal)
    entered, finish = threading.Event(), threading.Event()

    def stage(request, actor):
        entered.set()
        assert finish.wait(5)
        runtime._check_execution()
        return dict(
            tenant_id="t",
            operation_id=request.operation_id,
            stage=request.stage,
            resource_class=request.resource_class,
            state="complete",
        )

    runtime.run_release_stage = stage
    activities = DocumentActivities(
        runtime.ledger,
        runtime.artifacts,
        runtime=runtime,
        principal_resolver=lambda *args: principal,
    )
    environment = stage_environment("graph")
    task = asyncio.create_task(
        environment.run(
            activities.release_stage,
            dict(
                tenant_id="t",
                actor_id="op",
                operation_id=operation["id"],
                stage="release_seal",
                resource_class="graph",
            ),
        )
    )
    assert await asyncio.to_thread(entered.wait, 5)
    environment.cancel()
    await asyncio.sleep(0.05)
    state = runtime.release_operations.status(operation["id"], principal)["state"]
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert state == "cancelled"
    assert runtime.release_operations.status(operation["id"], principal)["state"] == "cancelled"


@pytest.mark.asyncio
async def test_release_operation_activity_failure_retains_failed_state_instead_of_cancellation(
    tmp_path,
):
    from temporalio.exceptions import ApplicationError

    from knowledge_docs.errors import ValidationFailure
    from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
    from knowledge_docs.runtime.security import Principal
    from knowledge_docs.runtime.temporal import DocumentActivities

    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime"))
    )
    principal = Principal(tenant_id="t", actor_id="op", roles=["operator"])
    runtime._prepare_release = lambda *args: "release-manifest"
    operation = runtime.release_operations.submit_release({}, principal)

    def stage(*args):
        raise ValidationFailure("Synthetic invalid release phase")

    runtime.run_release_stage = stage
    activities = DocumentActivities(
        runtime.ledger,
        runtime.artifacts,
        runtime=runtime,
        principal_resolver=lambda *args: principal,
    )
    with pytest.raises(ApplicationError):
        await stage_environment("graph").run(
            activities.release_stage,
            dict(
                tenant_id="t",
                actor_id="op",
                operation_id=operation["id"],
                stage="release_seal",
                resource_class="graph",
            ),
        )
    assert runtime.release_operations.status(operation["id"], principal)["state"] == "failed"
