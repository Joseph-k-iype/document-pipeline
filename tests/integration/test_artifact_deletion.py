"""Deletion conformance on isolated emulator/object-store namespaces."""

import os
import uuid

import pytest

from knowledge_docs.runtime.artifacts import FsspecArtifactStore


@pytest.mark.integration
@pytest.mark.parametrize("backend", ["gcs", "minio"])
def test_reference_object_store_deletion_is_verified_and_idempotent(backend):
    if not os.getenv("KDOCS_INTEGRATION"):
        pytest.skip("Requires isolated reference object stores")
    tenant = "delete-test-" + uuid.uuid4().hex
    if backend == "gcs":
        store = FsspecArtifactStore(
            "gs://knowledge-docs/artifacts",
            storage_options={
                "token": "anon",
                "project": "test",
                "endpoint_url": "http://127.0.0.1:14443",
            },
        )
    else:
        access_key = os.getenv("KDOCS_TEST_MINIO_ACCESS_KEY")
        secret_key = os.getenv("KDOCS_TEST_MINIO_SECRET_KEY")
        if not access_key or not secret_key:
            pytest.skip("Requires explicit reference MinIO credentials in test environment")
        store = FsspecArtifactStore(
            "s3://knowledge-docs/artifacts",
            storage_options={
                "key": access_key,
                "secret": secret_key,
                "client_kwargs": {"endpoint_url": "http://127.0.0.1:19000"},
                "skip_instance_cache": True,
            },
        )
    ref = store.put(b"Synthetic deletion qualification.", tenant_id=tenant, kind="memories")
    try:
        assert store.get(ref) == b"Synthetic deletion qualification."
        store.delete(ref)
        with pytest.raises(FileNotFoundError):
            store.get(ref)
        store.delete(ref)
    finally:
        # The only target is this test's immutable, randomly named reference.
        store.delete(ref)
