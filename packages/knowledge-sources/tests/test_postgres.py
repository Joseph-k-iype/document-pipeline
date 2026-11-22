from concurrent.futures import ThreadPoolExecutor

import pytest
from knowledge_sources.postgres import PostgresSyncStore


def test_explicit_initialization_real_persistence_and_rollback(postgres_engine):
    from sqlalchemy import inspect

    store = PostgresSyncStore(postgres_engine)
    assert not inspect(postgres_engine).get_table_names()
    store.initialize()
    with store.transaction("tenant", "source") as tx:
        tx.put("checkpoint", "state", {"position": 1})
        tx.put("pending", "1", {"event": "event"})
    with pytest.raises(RuntimeError):
        with store.transaction("tenant", "source") as tx:
            tx.put("checkpoint", "state", {"position": 2})
            raise RuntimeError("rollback")
    fresh = PostgresSyncStore(postgres_engine)
    with fresh.transaction("tenant", "source") as tx:
        assert tx.get("checkpoint", "state") == {"position": 1}
        assert len(tx.page("pending", limit=1)) == 1
    with fresh.transaction("other", "source") as tx:
        assert tx.page("pending", limit=1) == []


def test_concurrent_source_transactions_are_serialized(postgres_engine):
    store = PostgresSyncStore(postgres_engine)
    store.initialize()

    def increment(_):
        other = PostgresSyncStore(postgres_engine)
        with other.transaction("tenant", "source") as tx:
            value = tx.get("counter", "value") or {"count": 0}
            tx.put("counter", "value", {"count": value["count"] + 1})

    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(increment, range(20)))
    with store.transaction("tenant", "source") as tx:
        assert tx.get("counter", "value")["count"] == 20


def test_restart_mid_scan_preserves_capture_events(tmp_path, postgres_engine):
    from knowledge_sources import (
        FileArtifactStore,
        SourceRegistration,
        SyncClient,
        SyncContext,
        SyncLimits,
    )

    root = tmp_path / "sources"
    root.mkdir()
    for i in range(3):
        (root / f"{i}.txt").write_text(str(i))
    store = PostgresSyncStore(postgres_engine)
    store.initialize()
    context = SyncContext(tenant_id="tenant", actor_id="operator")
    artifacts = FileArtifactStore(tmp_path / "artifacts")
    client = SyncClient(store=store, artifact_store=artifacts)
    client.register(
        SourceRegistration(id="files", kind="filesystem", location=str(root)), context=context
    )
    first = client.sync_once("files", context=context, limits=SyncLimits(max_entries=1))
    assert first.continuation
    fresh = SyncClient(store=PostgresSyncStore(postgres_engine), artifact_store=artifacts)
    for _ in range(15):
        report = fresh.sync_once("files", context=context, limits=SyncLimits(max_entries=1))
        if not report.continuation:
            break
    assert report.inventory_complete
    assert len(fresh.pending("files", context=context)) == 3
