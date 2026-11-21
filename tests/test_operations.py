import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from postgres_test_support import postgres_test_url

from knowledge_docs.errors import ConflictError
from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
from knowledge_docs.runtime.security import Principal


@pytest.fixture
def operation_runtime(tmp_path, monkeypatch):
    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime"))
    )
    principal = Principal(tenant_id="t", actor_id="op", roles=["operator"])

    def prepare(request, actor):
        id = "release_" + uuid.uuid4().hex
        runtime._save(
            "release",
            id,
            {"id": id, "state": "building", "corpus_id": "default", "graph": "g", "index": "i"},
            actor,
        )
        return id

    def project(record, graph, actor):
        ready = {**record, "state": "ready"}
        runtime._save("release", record["id"], ready, actor)
        return ready

    monkeypatch.setattr(runtime, "_prepare_release", prepare)
    monkeypatch.setattr(runtime, "_seal_release", lambda *args: None)
    monkeypatch.setattr(runtime, "_validate_release", lambda *args: None)
    monkeypatch.setattr(runtime, "_embed_release", lambda *args: None)
    monkeypatch.setattr(runtime, "_graph", lambda *args: object())
    monkeypatch.setattr(runtime, "_project_release", project)
    return runtime, principal


def test_submit_release_is_durable_and_does_not_build_on_request(operation_runtime, monkeypatch):
    from knowledge_docs.runtime.operations import ReleaseOperations

    runtime, principal = operation_runtime
    service = ReleaseOperations(runtime)
    calls = []
    original = runtime.resume_release
    monkeypatch.setattr(runtime, "resume_release", lambda *a: (calls.append(True), original(*a))[1])
    submitted = service.submit_release({}, principal)
    assert submitted["state"] == "queued" and calls == []
    assert "principal" not in service.status(submitted["id"], principal)
    service.run_pending()
    assert calls == [True]
    assert service.status(submitted["id"], principal)["state"] == "complete"
    assert (
        runtime._get("release", submitted["release_id"], principal)["payload"]["state"] == "ready"
    )


def test_cancel_queued_operation_never_enters_builder(operation_runtime, monkeypatch):
    from knowledge_docs.runtime.operations import ReleaseOperations

    runtime, principal = operation_runtime
    service = ReleaseOperations(runtime)
    operation = service.submit_release({}, principal)
    monkeypatch.setattr(
        runtime,
        "resume_release",
        lambda *a: (_ for _ in ()).throw(AssertionError("cancelled build")),
    )
    assert service.cancel(operation["id"], principal)["state"] == "cancelled"
    service.run_pending()
    assert service.status(operation["id"], principal)["state"] == "cancelled"


def test_cancel_running_operation_fences_its_builder_acceptance(operation_runtime, monkeypatch):
    from knowledge_docs.runtime.operations import ReleaseOperations

    runtime, principal = operation_runtime
    service = ReleaseOperations(runtime)
    operation = service.submit_release({}, principal)
    entered, finish = Event(), Event()

    def project(record, graph, actor):
        entered.set()
        assert finish.wait(5)
        runtime._save("release", record["id"], {**record, "state": "ready"}, actor)

    monkeypatch.setattr(runtime, "_project_release", project)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(service.run_pending)
        assert entered.wait(5)
        try:
            assert service.cancel(operation["id"], principal)["state"] == "cancelled"
        finally:
            finish.set()
        pending.result(timeout=5)
    assert service.status(operation["id"], principal)["state"] == "cancelled"
    assert (
        runtime._get("release", operation["release_id"], principal)["payload"]["state"] != "ready"
    )


def test_failed_resume_creates_new_operation_and_preserves_history(operation_runtime, monkeypatch):
    from knowledge_docs.runtime.operations import ReleaseOperations

    runtime, principal = operation_runtime
    service = ReleaseOperations(runtime)
    original = runtime._project_release
    monkeypatch.setattr(
        runtime, "_project_release", lambda *a: (_ for _ in ()).throw(RuntimeError("failure"))
    )
    operation = service.submit_release({}, principal)
    service.run_pending()
    failed = service.status(operation["id"], principal)
    assert failed["state"] == "failed"
    with pytest.raises(ConflictError):
        service.resume(operation["id"], principal, expected_revision=failed["revision"] - 1)
    retried = service.resume(operation["id"], principal, expected_revision=failed["revision"])
    assert retried["id"] != operation["id"] and retried["release_id"] == operation["release_id"]
    monkeypatch.setattr(runtime, "_project_release", original)
    service.run_pending()
    assert service.status(retried["id"], principal)["state"] == "complete"
    assert service.status(operation["id"], principal)["state"] == "failed"


def test_operation_dispatch_interruption_rolls_back_accepted_operation(
    operation_runtime, monkeypatch
):
    from knowledge_docs.runtime.operations import ReleaseOperations

    runtime, principal = operation_runtime
    service = ReleaseOperations(runtime)
    enqueue = runtime.ledger._enqueue_record

    def interrupt(*args, **kwargs):
        enqueue(*args, **kwargs)
        raise ConnectionError("operation capture interrupted after dispatch staging")

    monkeypatch.setattr(runtime.ledger, "_enqueue_record", interrupt)
    with pytest.raises(ConnectionError):
        service.submit_release({}, principal)
    assert runtime.ledger.list("release_operation", tenant="t") == []
    prepared = runtime.ledger.list("release", tenant="t")
    assert len(prepared) == 1 and prepared[0]["payload"]["state"] == "building"


def test_legacy_operation_missing_dispatch_is_repaired_after_restart(operation_runtime):
    from sqlalchemy import delete

    from knowledge_docs.runtime.ledger import outbox
    from knowledge_docs.runtime.operations import ReleaseOperations

    runtime, principal = operation_runtime
    service = ReleaseOperations(runtime)
    operation = service.submit_release({}, principal)
    # Reproduce a pre-atomic legacy capture: durable operation, absent dispatch.
    with runtime.ledger.engine.begin() as conn:
        conn.execute(delete(outbox).where(outbox.c.id == operation["id"]))
    ReleaseOperations(runtime).run_pending()
    assert service.status(operation["id"], principal)["state"] == "complete"


def test_exhausted_outer_claim_becomes_visible_failed_operation(operation_runtime):
    from knowledge_docs.runtime.claims import WorkClaim
    from knowledge_docs.runtime.operations import ReleaseOperations

    runtime, principal = operation_runtime
    runtime.ledger.clock = lambda: 100
    service = ReleaseOperations(runtime)
    submitted = service.submit_release({}, principal)
    claimed = runtime.ledger.claim(
        "crashed", kind=service.queue_kind, max_attempts=1, lease_seconds=5
    )[0]
    service._commit_operation(WorkClaim.from_row(claimed), "running")
    runtime.ledger.clock = lambda: 106
    service.run_pending()
    assert service.status(submitted["id"], principal)["state"] == "failed"


def test_cancel_operation_never_cancels_replacement_builder(operation_runtime):
    from knowledge_docs.runtime.claims import WorkClaim
    from knowledge_docs.runtime.operations import ReleaseOperations

    runtime, principal = operation_runtime
    current = [100.0]
    runtime.ledger.clock = lambda: current[0]
    service = ReleaseOperations(runtime)
    submitted = service.submit_release({}, principal)
    outer = WorkClaim.from_row(
        runtime.ledger.claim("outer", kind=service.queue_kind, lease_seconds=900)[0]
    )
    service._commit_operation(outer, "running")
    id = "release-build:" + submitted["release_id"]
    payload = {"release_id": submitted["release_id"]}
    original = runtime.ledger.acquire_claim(
        id, tenant="t", kind="release.build", owner="original", payload=payload, lease_seconds=5
    )
    service._commit_operation(outer, "running", binding=original)
    current[0] = 106
    replacement = runtime.ledger.acquire_claim(
        id, tenant="t", kind="release.build", owner="replacement", payload=payload
    )
    assert service.cancel(submitted["id"], principal)["state"] == "cancelled"
    runtime.ledger.assert_claim(replacement)


def test_outer_lease_loss_requeues_own_builder_for_recovery(operation_runtime):
    from knowledge_docs.runtime.claims import WorkClaim
    from knowledge_docs.runtime.operations import ReleaseOperations

    runtime, principal = operation_runtime
    current = [100.0]
    runtime.ledger.clock = lambda: current[0]
    service = ReleaseOperations(runtime)
    submitted = service.submit_release({}, principal)
    outer = WorkClaim.from_row(
        runtime.ledger.claim("outer", kind=service.queue_kind, lease_seconds=5)[0]
    )
    service._commit_operation(outer, "running")
    id = "release-build:" + submitted["release_id"]
    payload = {"release_id": submitted["release_id"]}
    builder = runtime.ledger.acquire_claim(
        id, tenant="t", kind="release.build", owner="original", payload=payload, lease_seconds=900
    )
    current[0] = 106
    with pytest.raises(ConflictError):
        service._check_attempt(submitted["id"], outer, [builder])
    replacement = runtime.ledger.acquire_claim(
        id, tenant="t", kind="release.build", owner="replacement", payload=payload
    )
    assert replacement is not None and replacement.fence > builder.fence


def test_cancelled_build_can_resume_new_operation_while_old_worker_returns(
    operation_runtime, monkeypatch
):
    from knowledge_docs.runtime.operations import ReleaseOperations

    runtime, principal = operation_runtime
    service = ReleaseOperations(runtime)
    submitted = service.submit_release({}, principal)
    original = runtime._project_release
    entered, finish = Event(), Event()
    calls = []

    def project(record, graph, actor):
        calls.append(record["build_fence"])
        if len(calls) == 1:
            entered.set()
            assert finish.wait(5)
        return original(record, graph, actor)

    monkeypatch.setattr(runtime, "_project_release", project)
    with ThreadPoolExecutor(max_workers=1) as pool:
        old = pool.submit(service.run_pending)
        assert entered.wait(5)
        try:
            cancelled = service.cancel(submitted["id"], principal)
            resumed = service.resume(
                submitted["id"], principal, expected_revision=cancelled["revision"]
            )
            assert resumed["id"] != submitted["id"]
            service.run_pending()
            assert service.status(resumed["id"], principal)["state"] == "complete"
            assert len(calls) == 2 and calls[1] > calls[0]
        finally:
            finish.set()
        old.result(timeout=5)
    assert service.status(submitted["id"], principal)["state"] == "cancelled"
    release = runtime._get("release", submitted["release_id"], principal)["payload"]
    assert release["state"] == "ready" and release["build_fence"] == calls[1]


@pytest.mark.parametrize("orchestrator", ["local", "temporal"])
def test_release_operation_capture_and_resume_dispatch_follow_explicit_scheduler_atomically(
    operation_runtime,
    orchestrator,
):
    from sqlalchemy import select

    from knowledge_docs.runtime.ledger import outbox
    from knowledge_docs.runtime.operations import ReleaseOperations
    from knowledge_docs.runtime.scheduling import TemporalScheduler

    runtime, principal = operation_runtime
    runtime.settings = runtime.settings.model_copy(update={"orchestrator": orchestrator})
    if orchestrator == "temporal":
        runtime.scheduler = TemporalScheduler(queue_prefix="release-test")
    service = ReleaseOperations(runtime)
    operation = service.submit_release({}, principal)
    with runtime.ledger.engine.connect() as conn:
        dispatched = (
            conn.execute(select(outbox).where(outbox.c.id == operation["id"])).mappings().one()
        )
    if orchestrator == "temporal":
        expected = runtime.scheduler.dispatch_payload(
            operation["id"], "t", "op", workflow_kind="release"
        )
        assert dispatched["kind"] == "workflow.dispatch" and dispatched["payload"] == expected
    else:
        assert dispatched["kind"] == service.queue_kind
        assert dispatched["payload"] == {"operation_id": operation["id"]}
    service.cancel(operation["id"], principal)
    resumed = service.resume(operation["id"], principal)
    with runtime.ledger.engine.connect() as conn:
        next_dispatch = (
            conn.execute(select(outbox).where(outbox.c.id == resumed["id"])).mappings().one()
        )
    assert next_dispatch["kind"] == dispatched["kind"]
    if orchestrator == "temporal":
        assert next_dispatch["payload"]["workflow_id"] != dispatched["payload"]["workflow_id"]


def test_release_resume_dispatch_failure_rolls_back_successor_and_predecessor_link(
    operation_runtime,
    monkeypatch,
):
    from knowledge_docs.runtime.operations import ReleaseOperations

    runtime, principal = operation_runtime
    service = ReleaseOperations(runtime)
    submitted = service.submit_release({}, principal)
    service.cancel(submitted["id"], principal)
    prior = runtime.ledger.get(service.kind, submitted["id"], tenant="t")
    monkeypatch.setattr(
        runtime.ledger,
        "_enqueue_record",
        lambda *args, **kwargs: (_ for _ in ()).throw(ConnectionError("dispatch unavailable")),
    )
    with pytest.raises(ConnectionError):
        service.resume(submitted["id"], principal)
    assert runtime.ledger.get(service.kind, submitted["id"], tenant="t") == prior
    assert len(runtime.ledger.list(service.kind, tenant="t")) == 1


def test_release_stage_resolves_manifest_from_captured_operation_and_completes_lifecycle(
    operation_runtime,
    monkeypatch,
):
    from knowledge_docs.runtime.operations import ReleaseOperations

    runtime, principal = operation_runtime
    service = ReleaseOperations(runtime)
    operation = service.submit_release({}, principal)
    calls = []

    def run(request, actor):
        calls.append(request.operation_id)
        runtime._check_execution()
        return dict(
            tenant_id="t",
            operation_id=request.operation_id,
            stage=request.stage,
            resource_class=request.resource_class,
            state="ready",
        )

    monkeypatch.setattr(runtime, "run_release_stage", run)
    receipt = service.run_stage(
        dict(
            tenant_id="t",
            operation_id=operation["id"],
            actor_id="op",
            stage="release_accept",
            resource_class="native",
        ),
        principal,
    )
    assert calls == [operation["release_id"]]
    assert receipt["operation_id"] == operation["id"]
    assert service.status(operation["id"], principal)["state"] == "complete"


def test_cancelled_release_operation_cannot_execute_a_temporal_stage(
    operation_runtime, monkeypatch
):
    from knowledge_docs.runtime.operations import ReleaseOperations

    runtime, principal = operation_runtime
    service = ReleaseOperations(runtime)
    operation = service.submit_release({}, principal)
    service.cancel(operation["id"], principal)
    monkeypatch.setattr(
        runtime,
        "run_release_stage",
        lambda *args: pytest.fail("Cancelled operation entered builder"),
    )
    with pytest.raises(ConflictError):
        service.run_stage(
            dict(
                tenant_id="t",
                operation_id=operation["id"],
                actor_id="op",
                stage="release_seal",
                resource_class="graph",
            ),
            principal,
        )


def test_temporal_release_operation_cancellation_is_rechecked_before_effect_acceptance(
    operation_runtime,
    monkeypatch,
):
    from knowledge_docs.runtime.operations import ReleaseOperations

    runtime, principal = operation_runtime
    service = ReleaseOperations(runtime)
    operation = service.submit_release({}, principal)

    def run(request, actor):
        service.cancel(operation["id"], principal)
        runtime._check_execution()
        pytest.fail("Cancelled builder accepted its result")

    monkeypatch.setattr(runtime, "run_release_stage", run)
    with pytest.raises(ConflictError):
        service.run_stage(
            dict(
                tenant_id="t",
                operation_id=operation["id"],
                actor_id="op",
                stage="release_seal",
                resource_class="graph",
            ),
            principal,
        )
    assert service.status(operation["id"], principal)["state"] == "cancelled"


def test_direct_release_pump_cannot_bypass_temporal_scheduler(operation_runtime):
    from knowledge_docs.errors import CapabilityUnavailableError
    from knowledge_docs.runtime.operations import ReleaseOperations
    from knowledge_docs.runtime.scheduling import TemporalScheduler

    runtime, principal = operation_runtime
    runtime.settings = runtime.settings.model_copy(update={"orchestrator": "temporal"})
    runtime.scheduler = TemporalScheduler()
    service = ReleaseOperations(runtime)
    operation = service.submit_release({}, principal)
    with pytest.raises(CapabilityUnavailableError):
        service.run_pending()
    assert service.status(operation["id"], principal)["state"] == "queued"
