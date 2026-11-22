import os

import pytest
from knowledge_sources import (
    FileArtifactStore,
    MemorySyncStore,
    SourceRegistration,
    SyncClient,
    SyncContext,
    SyncLimits,
)

CONTEXT = SyncContext(tenant_id="tenant", actor_id="operator")


def client(tmp_path, **kwargs):
    root = tmp_path / "input"
    root.mkdir(exist_ok=True)
    instance = SyncClient(
        store=kwargs.pop("store", MemorySyncStore()),
        artifact_store=FileArtifactStore(tmp_path / "artifacts"),
        **kwargs,
    )
    instance.register(
        SourceRegistration(id="files", kind="filesystem", location=str(root)), context=CONTEXT
    )
    return instance, root


def finish(instance, *, limit=2):
    events = []
    for _ in range(100):
        report = instance.sync_once("files", context=CONTEXT, limits=SyncLimits(max_entries=limit))
        events.extend(report.events)
        if not report.continuation:
            return events, report
    raise AssertionError("scan did not finish")


def test_add_edit_no_change_delete_and_recreate(tmp_path):
    instance, root = client(tmp_path)
    path = root / "a.txt"
    path.write_text("first")
    added, report = finish(instance)
    assert report.inventory_complete
    assert len(added) == 1 and added[0].action == "added"
    assert added[0].source_record().logical_record_id == added[0].document_id
    assert finish(instance)[0] == []
    path.write_text("edited")
    edited, _ = finish(instance)
    assert edited[0].document_id == added[0].document_id
    assert edited[0].version > added[0].version
    path.unlink()
    deleted, _ = finish(instance)
    assert deleted[0].action == "deleted"
    path.write_text("first")
    recreated, _ = finish(instance)
    assert recreated[0].document_id != added[0].document_id
    assert recreated[0].lifecycle_id != added[0].lifecycle_id


def test_small_pages_resume_nested_inventory_without_false_deletes(tmp_path):
    instance, root = client(tmp_path)
    for i in range(5):
        folder = root / f"dir{i}"
        folder.mkdir()
        (folder / "x.md").write_text(f"# Source {i}")
    first = instance.sync_once("files", context=CONTEXT, limits=SyncLimits(max_entries=1))
    assert first.continuation and not first.inventory_complete
    fresh = SyncClient(store=instance.store, artifact_store=instance.artifact_store)
    remaining, report = finish(fresh, limit=1)
    assert len(first.events) + len(remaining) == 5
    assert report.state == "complete"
    assert finish(fresh, limit=1)[0] == []


def test_hashes_detect_same_size_same_mtime_change(tmp_path):
    instance, root = client(tmp_path)
    path = root / "a.txt"
    path.write_text("hello")
    before = path.stat()
    finish(instance)
    path.write_text("world")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    events, _ = finish(instance)
    assert len(events) == 1 and events[0].content_changed


def test_symlinks_are_not_captured_or_followed(tmp_path):
    instance, root = client(tmp_path)
    secret = tmp_path / "outside.txt"
    secret.write_text("secret")
    (root / "link.txt").symlink_to(secret)
    (root / "directory").symlink_to(tmp_path, target_is_directory=True)
    assert finish(instance)[0] == []


def test_replacing_registered_root_ancestor_cannot_escape(tmp_path):
    parent = tmp_path / "parent"
    parent.mkdir()
    instance, root = client(parent)
    outside = tmp_path / "outside"
    (outside / "input").mkdir(parents=True)
    (outside / "input" / "secret.txt").write_text("outside secret")
    parent.rename(tmp_path / "original")
    parent.symlink_to(outside, target_is_directory=True)
    report = instance.sync_once("files", context=CONTEXT)
    assert not report.events
    assert report.failures and not report.inventory_complete


def test_registration_cannot_retarget_or_cross_workspace(tmp_path):
    instance, _ = client(tmp_path)
    with pytest.raises(ValueError, match="scope"):
        instance.register(
            SourceRegistration(id="files", kind="filesystem", location=str(tmp_path)),
            context=CONTEXT,
        )
    with pytest.raises(PermissionError):
        instance.sync_once("files", context=CONTEXT.model_copy(update={"workspace_id": "other"}))


def test_authorizer_rechecked_and_source_failures_preserve_inventory(tmp_path):
    allowed = [True]
    instance, root = client(tmp_path, authorizer=lambda **_: allowed[0])
    (root / "a.txt").write_text("hello")
    finish(instance)
    allowed[0] = False
    with pytest.raises(PermissionError):
        instance.sync_once("files", context=CONTEXT)
    allowed[0] = True
    root.rename(tmp_path / "moved")
    report = instance.sync_once("files", context=CONTEXT)
    assert not report.inventory_complete
    assert report.failures and not report.events


def test_unavailable_registered_root_can_be_disabled(tmp_path):
    instance, root = client(tmp_path)
    registration = instance.registration("files", context=CONTEXT)
    root.rmdir()
    instance.register(
        registration.model_copy(update={"enabled": False, "revision": "2"}), context=CONTEXT
    )
    assert instance.sync_once("files", context=CONTEXT).state == "disabled"


def test_pending_events_replay_and_acknowledgement_are_idempotent(tmp_path):
    instance, root = client(tmp_path)
    (root / "a.txt").write_text("first")
    added, _ = finish(instance)
    assert instance.pending("files", context=CONTEXT) == tuple(added)
    instance.acknowledge(added[0], context=CONTEXT, receipt={"run_id": "run"})
    instance.acknowledge(added[0], context=CONTEXT, receipt={"run_id": "run"})
    assert instance.pending("files", context=CONTEXT) == ()


def test_capture_failure_is_retryable_without_losing_other_records(tmp_path):
    instance, root = client(tmp_path)
    (root / "huge.txt").write_text("x" * 40)
    (root / "small.txt").write_text("small")
    report = instance.sync_once("files", context=CONTEXT, limits=SyncLimits(max_source_bytes=10))
    assert report.failures
    events, _ = finish(instance)
    all_events = report.events + tuple(events)
    assert {e.key for e in all_events} == {"huge.txt", "small.txt"}


def test_capture_retries_obey_stream_deadline(tmp_path, monkeypatch):
    from knowledge_sources import FilesystemConnector

    instance, root = client(tmp_path)
    (root / "a.txt").write_text("source")
    instance.sync_once("files", context=CONTEXT, limits=SyncLimits(max_source_bytes=1))
    with instance.store.transaction("tenant", "files") as tx:
        checkpoint = tx.get("checkpoint", "state")
        tx.put("checkpoint", "state", {**checkpoint, "phase": "reconcile"})
    clock = [0.0]

    class Slow(FilesystemConnector):
        def capture(self, entry):
            for chunk in super().capture(entry):
                clock[0] = 1.0
                yield chunk

    instance.connectors["files"] = Slow(instance.registration("files", context=CONTEXT))
    monkeypatch.setattr("knowledge_sources.client.time.monotonic", lambda: clock[0])
    report = instance.sync_once("files", context=CONTEXT, limits=SyncLimits(max_seconds=0.1))
    assert report.failures and not report.events


def test_acknowledged_history_does_not_hide_pending_events(tmp_path):
    instance, root = client(tmp_path)
    for i in range(4):
        (root / f"{i}.txt").write_text(str(i))
    events, _ = finish(instance)
    for event in events[:2]:
        instance.acknowledge(event, context=CONTEXT, receipt={"run_id": event.id})
    assert len(instance.pending("files", context=CONTEXT, limit=2)) == 2


def test_root_disappearing_after_listing_does_not_delete_inventory(tmp_path):
    from knowledge_sources import FilesystemConnector

    instance, root = client(tmp_path)
    (root / "a.txt").write_text("hello")
    finish(instance)
    (root / "a.txt").unlink()
    registration = instance.registration("files", context=CONTEXT)

    class LostRoot(FilesystemConnector):
        def list_page(self, *args, **kwargs):
            page = super().list_page(*args, **kwargs)
            root.rename(tmp_path / "lost-root")
            return page

    instance.connectors["files"] = LostRoot(registration)
    report = instance.sync_once("files", context=CONTEXT)
    assert not report.events and report.failures


def test_failed_capture_removed_before_retry_does_not_stall_forever(tmp_path):
    instance, root = client(tmp_path)
    path = root / "huge.txt"
    path.write_text("x" * 40)
    instance.sync_once("files", context=CONTEXT, limits=SyncLimits(max_source_bytes=10))
    path.unlink()
    assert finish(instance)[1].state == "complete"


def test_explicit_revocation_is_durable_and_does_not_start_a_new_lifecycle(tmp_path):
    instance, root = client(tmp_path)
    (root / "a.txt").write_text("source")
    added = finish(instance)[0][0]
    revoked = instance.revoke("files", "a.txt", context=CONTEXT)
    assert revoked.action == "revoked" and revoked.document_id == added.document_id
    assert instance.revoke("files", "a.txt", context=CONTEXT) == revoked
    assert finish(instance)[0] == []
    assert instance.checkpoint("files", context=CONTEXT).phase == "complete"
