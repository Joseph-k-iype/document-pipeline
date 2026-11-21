import pytest
from postgres_test_support import install_outbox_failure
from sqlalchemy.exc import IntegrityError
from test_knowledge_runtime import request, runtime


def test_live_memory_purge_removes_versions_but_does_not_claim_backups_purged(tmp_path):
    from knowledge_docs.runtime.memory_purge import MemoryPurge

    service, graphs, actor = runtime(tmp_path)
    saved = service.save_memory(request(), actor)
    artifact = next(service._iter_records("memory_request", actor))["payload"]["artifact"]
    service.delete_memory(saved.id, actor)
    result = MemoryPurge(service).purge(saved.id, actor)
    assert result["live_stores"] == "complete"
    assert result["purge_state"] == "pending"
    assert result["backups"] == "unverified"
    assert all(saved.record_id not in graph.values for graph in graphs.values())
    from knowledge_docs.runtime.artifacts import ArtifactRef

    with pytest.raises(FileNotFoundError):
        service.artifacts.get(ArtifactRef.model_validate(artifact))
    assert MemoryPurge(service).purge(saved.id, actor) == result
    assert service.search_memory({}, actor)["items"] == []


def test_delete_handoff_is_atomic_with_tombstone(tmp_path):

    service, _, actor = runtime(tmp_path)
    saved = service.save_memory(request(), actor)
    install_outbox_failure(service.ledger.engine, memory_only=True)
    with pytest.raises(IntegrityError):
        service.delete_memory(saved.id, actor)
    assert service.ledger.get("memory_tombstone", saved.id, tenant="t") is None
    assert len(service.search_memory({}, actor)["items"]) == 1


def test_legacy_purge_retry_does_not_reread_an_already_erased_capture(tmp_path):
    from knowledge_docs.runtime.memory_purge import MemoryPurge

    service, _, actor = runtime(tmp_path)
    saved = service.save_memory(request(), actor)
    row = next(service._iter_records("memory_request", actor))
    service.ledger.put(
        "memory_request",
        row["id"],
        {k: v for k, v in row["payload"].items() if k != "record_id"},
        tenant="t",
        expected_revision=row["revision"],
    )
    service.delete_memory(saved.id, actor)
    original = service.artifacts.delete

    def interrupted(ref):
        original(ref)
        raise OSError("injected crash after physical erasure")

    service.artifacts.delete = interrupted
    with pytest.raises(OSError):
        MemoryPurge(service).purge(saved.id, actor)
    service.artifacts.delete = original
    assert MemoryPurge(service).purge(saved.id, actor)["live_stores"] == "complete"


@pytest.mark.parametrize("missing_head", [False, True])
def test_legacy_incomplete_memory_locators_do_not_leave_graph_bodies_after_purge(
    tmp_path, missing_head
):
    from sqlalchemy import delete

    from knowledge_docs.runtime.ledger import records
    from knowledge_docs.runtime.memory_purge import MemoryPurge

    service, graphs, actor = runtime(tmp_path)
    saved = service.save_memory(request(), actor)
    capture = next(service._iter_records("memory_request", actor))["payload"]
    assert capture["memory_id"] == saved.id
    assert any(saved.record_id in graph.values for graph in graphs.values())
    # A legacy crash may persist the semantic effect/request receipt before
    # its operational head/version locators. A known-owner durable deletion
    # control must still cover those accepted effects.
    if missing_head:
        service.ledger.put(
            "memory_tombstone",
            saved.id,
            {
                "id": saved.id,
                "owner_id": actor.actor_id,
                "workspace_id": saved.workspace_id,
                "state": "deleted",
                "purge_state": "pending",
                "retention": "until_deleted",
            },
            tenant=actor.tenant_id,
        )
    with service.ledger.engine.begin() as connection:
        connection.execute(
            delete(records).where(
                records.c.tenant == actor.tenant_id,
                records.c.kind == "memory_version",
                records.c.id == saved.record_id,
            )
        )
        if missing_head:
            connection.execute(
                delete(records).where(
                    records.c.tenant == actor.tenant_id,
                    records.c.kind == "memory_head",
                    records.c.id == saved.id,
                )
            )
    if not missing_head:
        service.delete_memory(saved.id, actor)
    result = MemoryPurge(service).purge(saved.id, actor)
    assert result["live_stores"] == "complete"
    assert all(saved.record_id not in graph.values for graph in graphs.values())
    assert service.search_memory({}, actor)["items"] == []
