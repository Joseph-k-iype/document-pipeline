import io

import pytest
from knowledge_sources import (
    FileArtifactStore,
    MemoryArtifactStore,
    MemorySyncStore,
    SourceRegistration,
    SyncContext,
    SyncLimits,
)
from knowledge_sources.stores import FenceLost, LeaseBusy


def test_registration_scope_and_strict_limits(tmp_path):
    registration = SourceRegistration(id="files", kind="filesystem", location=str(tmp_path))
    assert registration.scope_fingerprint == registration.scope_fingerprint
    with pytest.raises(ValueError):
        SyncLimits(max_entries=0)
    with pytest.raises(ValueError):
        SyncContext(tenant_id="", actor_id="operator")


def test_atomic_rollback_pagination_and_tenant_isolation():
    store = MemorySyncStore()
    with store.transaction("a", "source") as tx:
        for key in ("a", "b", "c"):
            tx.put("inventory", key, {"value": key})
    with pytest.raises(RuntimeError):
        with store.transaction("a", "source") as tx:
            tx.put("inventory", "d", {"value": "d"})
            raise RuntimeError("rollback")
    with store.transaction("a", "source") as tx:
        assert [key for key, _ in tx.page("inventory", limit=2)] == ["a", "b"]
        assert [key for key, _ in tx.page("inventory", after="b", limit=2)] == ["c"]
    with store.transaction("b", "source") as tx:
        assert tx.get("inventory", "a") is None
    assert not store.durable


def test_lease_fencing_expiry_and_stale_release():
    clock = [100.0]
    store = MemorySyncStore(clock=lambda: clock[0])
    first = store.claim("tenant", "source", "a", seconds=10)
    with pytest.raises(LeaseBusy):
        store.claim("tenant", "source", "b", seconds=10)
    clock[0] = 111
    second = store.claim("tenant", "source", "b", seconds=10)
    assert second > first
    with pytest.raises(FenceLost):
        with store.fenced("tenant", "source", "a", first):
            pass
    store.release("tenant", "source", "a", first)
    with store.fenced("tenant", "source", "b", second) as tx:
        tx.put("checkpoint", "scan", {"position": 1})


@pytest.mark.parametrize("persistent", [False, True])
def test_streaming_artifacts_integrity_bounds_and_isolation(tmp_path, persistent):
    store = FileArtifactStore(tmp_path) if persistent else MemoryArtifactStore()
    ref = store.put_stream(iter([b"hello", b" world"]), tenant_id="tenant", max_bytes=20)
    assert ref.size_bytes == 11
    assert store.read(ref, tenant_id="tenant") == b"hello world"
    with pytest.raises((PermissionError, FileNotFoundError, KeyError)):
        store.read(ref, tenant_id="other")
    with pytest.raises(ValueError, match="byte"):
        store.put_stream(iter([b"too large"]), tenant_id="tenant", max_bytes=2)
    if persistent:
        fresh = FileArtifactStore(tmp_path)
        assert fresh.read(ref, tenant_id="tenant") == b"hello world"
    assert io.BytesIO(store.read(ref, tenant_id="tenant")).read() == b"hello world"
