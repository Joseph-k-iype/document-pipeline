"""Deletion is an explicit, bounded operation on a verified store-owned reference."""

from pathlib import Path

import pytest

from knowledge_docs.errors import EvidenceIntegrityError, SecurityPolicyError
from knowledge_docs.runtime.artifacts import FsspecArtifactStore, LocalArtifactStore


@pytest.fixture(params=["local", "remote"])
def store(request, tmp_path):
    if request.param == "local":
        return LocalArtifactStore(tmp_path / "artifacts")
    return FsspecArtifactStore((tmp_path / "remote").as_uri())


def test_delete_removes_verified_object_and_repeating_it_is_safe(store):
    ref = store.put(b"Private memory body.", tenant_id="tenant", kind="memories")
    assert store.get(ref) == b"Private memory body."
    assert store.delete(ref) is None
    with pytest.raises(FileNotFoundError):
        store.get(ref)
    assert store.delete(ref) is None


@pytest.mark.parametrize(
    "change",
    [
        {"key": "../outside"},
        {"key": "/absolute"},
        {"key": "tenant/../elsewhere"},
        {"uri": "file:///unrelated-root/secret"},
        {"uri": "s3://other-bucket/secret"},
        {"sha256": "0" * 64},
        {"version": "unqualified-version"},
    ],
)
def test_delete_rejects_forged_or_unconfined_reference_without_removing_real_object(store, change):
    ref = store.put(b"Keep this object.", tenant_id="tenant", kind="memories")
    with pytest.raises((SecurityPolicyError, EvidenceIntegrityError)):
        store.delete(ref.model_copy(update=change))
    assert store.get(ref) == b"Keep this object."


def test_local_delete_cannot_follow_symlink_into_another_tenant(tmp_path):
    store = LocalArtifactStore(tmp_path / "artifacts")
    ref = store.put(b"Another tenant's memory.", tenant_id="other", kind="memories")
    (store.root / "attacker").symlink_to(store.root / "other", target_is_directory=True)
    forged = ref.model_copy(update={"key": ref.key.replace("other/", "attacker/", 1)})
    with pytest.raises(SecurityPolicyError):
        store.delete(forged)
    assert store.get(ref) == b"Another tenant's memory."


def test_remote_local_filesystem_delete_rejects_cross_tenant_symlink(tmp_path):
    store = FsspecArtifactStore((tmp_path / "artifacts").as_uri())
    ref = store.put(b"Other namespace memory.", tenant_id="other", kind="memories")
    root = Path(store.base)
    (root / "attacker").symlink_to(root / "other", target_is_directory=True)
    forged = ref.model_copy(
        update={
            "key": ref.key.replace("other/", "attacker/", 1),
            "uri": ref.uri.replace("other/", "attacker/", 1),
        }
    )
    with pytest.raises(SecurityPolicyError):
        store.delete(forged)
    assert store.get(ref) == b"Other namespace memory."
