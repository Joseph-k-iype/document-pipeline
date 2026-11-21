import pytest
from postgres_test_support import postgres_test_url

from knowledge_docs.errors import ConflictError
from knowledge_docs.runtime.security import Principal
from knowledge_docs.workbench.service import Settings, WorkbenchService


@pytest.fixture
def operator():
    return Principal(
        tenant_id="local", actor_id="operator", roles=["viewer", "curator", "operator"]
    )


def test_atomic_capture_interruption_leaves_no_accepted_job(tmp_path, operator, monkeypatch):
    from sqlalchemy import select

    from knowledge_docs.runtime.ledger import acls, outbox

    service = WorkbenchService(
        Settings(data_dir=tmp_path, database_url=postgres_test_url("runtime"))
    )
    enqueue = service.ledger._enqueue_record

    def interrupt(*args, **kwargs):
        enqueue(*args, **kwargs)
        raise ConnectionError("capture transaction interrupted after dispatch staging")

    monkeypatch.setattr(service.ledger, "_enqueue_record", interrupt)
    with pytest.raises(ConnectionError):
        service.submit_files([("a.txt", "text/plain", b"Durable source.")], operator)
    assert service.ledger.list("job", tenant=operator.tenant_id) == []
    with service.ledger.engine.connect() as conn:
        assert conn.execute(select(acls)).first() is None
        assert conn.execute(select(outbox)).first() is None


def test_legacy_capture_missing_acl_and_outbox_is_repaired(tmp_path, operator):
    from sqlalchemy import delete

    from knowledge_docs.runtime.ledger import acls, outbox, records

    service = WorkbenchService(
        Settings(data_dir=tmp_path, database_url=postgres_test_url("runtime"))
    )
    job = service.submit_files([("a.txt", "text/plain", b"Durable legacy source.")], operator)[0]
    # Preserve old torn-capture recovery: a queued legacy job can predate both
    # its initial authorization record and outbox intent.
    with service.ledger.engine.begin() as conn:
        conn.execute(delete(outbox).where(outbox.c.id == job["id"]))
        conn.execute(delete(acls).where(acls.c.document_id == job["document_id"]))
        conn.execute(delete(records).where(records.c.kind == "operation_capture"))
    service.run_pending()
    assert len(service.documents(operator)) == 1


def test_revocation_during_source_materialization_fails_closed(tmp_path, operator, monkeypatch):
    service = WorkbenchService(
        Settings(data_dir=tmp_path, database_url=postgres_test_url("runtime"))
    )
    service.submit_files([("a.txt", "text/plain", b"Sensitive source.")], operator)
    service.run_pending()
    document_id = service.documents(operator)[0]["id"]
    read = service.artifacts.get

    def revoke(ref):
        data = read(ref)
        service.authorization.set_acl(document_id, tenant=operator.tenant_id, readers=[])
        return data

    monkeypatch.setattr(service.artifacts, "get", revoke)
    with pytest.raises(ConflictError):
        service.source(document_id, operator)


def test_failed_job_retry_has_new_lineage_and_reuses_immutable_source(tmp_path, operator):
    from knowledge_docs import DocumentClient
    from knowledge_docs.errors import ParserError
    from knowledge_docs.runtime.extensions import RuntimeAdapters

    class Executor:
        calls = 0

        def process(self, payload, *, timeout_seconds, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise ParserError("Synthetic first-attempt failure")
            return DocumentClient().process(payload, **kwargs)

    runtime = WorkbenchService(
        Settings(data_dir=tmp_path, database_url=postgres_test_url("runtime")),
        adapters=RuntimeAdapters(executor=Executor()),
    )
    first = runtime.submit_files([("x.txt", "text/plain", b"Retry evidence.")], operator)[0]
    runtime.run_pending()
    old = runtime._get("job", first["id"], operator)["payload"]
    assert old["state"] == "failed"
    retry = runtime.retry_job(first["id"], operator)
    new = runtime._get("job", retry["id"], operator)["payload"]
    assert new["source"] == old["source"] and new["document_id"] == old["document_id"]
    runtime.run_pending()
    assert runtime._get("job", retry["id"], operator)["payload"]["state"] == "complete"
    assert runtime._get("job", first["id"], operator)["payload"]["state"] == "failed"
    with pytest.raises(ConflictError):
        runtime.retry_job(first["id"], operator)


def test_unsealed_stale_release_restores_authoring_without_reopening_snapshot(tmp_path, operator):
    from knowledge_docs.runtime.extensions import RuntimeAdapters

    class Graph:
        name = "draft"
        revision = 0
        changed = False

        def initialize(self):
            return self

        def head(self):
            return {"revision": self.revision, "state": "draft"}

        def assertions(self, **kwargs):
            # Simulate an unsupported external writer during manifest capture.
            if not self.changed:
                self.revision += 1
                self.changed = True
            return []

    graph = Graph()

    def graph_factory(name):
        graph.name = name
        return graph

    service = WorkbenchService(
        Settings(data_dir=tmp_path, database_url=postgres_test_url("runtime")),
        adapters=RuntimeAdapters(graph_factory=graph_factory, search_factory=lambda *a: None),
    )
    service._save(
        "document",
        "doc",
        {
            "id": "doc",
            "status": "complete",
            "quality": {"status": "complete"},
            "generation_id": "g",
            "extraction_complete": True,
        },
        operator,
    )
    service.authorization.set_acl("doc", tenant=operator.tenant_id, readers=[operator.actor_id])
    with pytest.raises(ConflictError):
        service.create_release({"document_ids": ["doc"]}, operator)
    assert service.graph_for(operator).head()["revision"] == 1
    failed = service.ledger.list("release", tenant=operator.tenant_id)[0]["payload"]
    assert failed["state"] == "aborted"
    with pytest.raises(ConflictError):
        service.resume_release(failed["id"], operator)


@pytest.mark.parametrize("method", ["run_pending", "run_release_pending"])
def test_temporal_mode_rejects_local_worker_pumps_before_any_claim(tmp_path, operator, method):
    from sqlalchemy import select

    from knowledge_docs.errors import CapabilityUnavailableError
    from knowledge_docs.runtime.ledger import outbox
    from knowledge_docs.runtime.scheduling import TemporalScheduler

    service = WorkbenchService(
        Settings(data_dir=tmp_path, database_url=postgres_test_url("runtime"))
    )
    service.submit_files([("source.txt", "text/plain", b"Queued source.")], operator)
    service.settings = service.settings.model_copy(update={"orchestrator": "temporal"})
    service.scheduler = TemporalScheduler()
    with pytest.raises(CapabilityUnavailableError):
        getattr(service, method)()
    with service.ledger.engine.connect() as conn:
        assert conn.execute(select(outbox.c.attempts)).scalar_one() == 0


@pytest.mark.parametrize("orchestrator", ["local", "temporal"])
def test_failed_job_retry_is_atomically_captured_with_selected_scheduler(
    tmp_path, operator, orchestrator, monkeypatch
):
    from sqlalchemy import select

    from knowledge_docs.runtime.ledger import outbox
    from knowledge_docs.runtime.scheduling import TemporalScheduler

    runtime = WorkbenchService(
        Settings(data_dir=tmp_path, database_url=postgres_test_url("runtime"))
    )
    initial = runtime.submit_files([("source.txt", "text/plain", b"Queued source.")], operator)[0]
    original = runtime.ledger.get("job", initial["id"], tenant=operator.tenant_id)
    runtime.ledger.put(
        "job", initial["id"], {**original["payload"], "state": "failed"}, tenant=operator.tenant_id
    )
    if orchestrator == "temporal":
        runtime.settings = runtime.settings.model_copy(update={"orchestrator": "temporal"})
        runtime.scheduler = TemporalScheduler()
    acl = runtime.authorization.acl(operator.tenant_id, initial["document_id"])
    retried = runtime.retry_job(initial["id"], operator)
    with runtime.ledger.engine.connect() as conn:
        dispatched = (
            conn.execute(select(outbox).where(outbox.c.id == retried["id"])).mappings().one()
        )
    assert dispatched["kind"] == runtime.scheduler.queue_kind
    assert dispatched["payload"] == runtime.scheduler.dispatch_payload(
        retried["id"], operator.tenant_id, operator.actor_id
    )
    assert runtime.authorization.acl(operator.tenant_id, initial["document_id"]) == acl

    enqueue = runtime.ledger._enqueue_record

    def interrupt(*args, **kwargs):
        enqueue(*args, **kwargs)
        raise ConnectionError("retry capture unavailable")

    monkeypatch.setattr(runtime.ledger, "_enqueue_record", interrupt)
    with pytest.raises(ConnectionError):
        runtime.retry_job(initial["id"], operator)
    assert len(runtime.ledger.list("job", tenant=operator.tenant_id)) == 2
