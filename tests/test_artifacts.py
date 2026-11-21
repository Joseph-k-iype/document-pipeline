def test_gcs_flat_object_profile_uses_explicit_http_sdk_without_experimental_hns():
    import pytest

    pytest.importorskip("gcsfs")
    from knowledge_docs.runtime.artifacts import FsspecArtifactStore

    store = FsspecArtifactStore(
        "gs://test-bucket/artifacts",
        storage_options={
            "token": "anon",
            "endpoint_url": "http://127.0.0.1:14443",
            "project": "test",
        },
    )
    assert type(store.fs).__module__ == "gcsfs.core"
    assert store.base == "test-bucket/artifacts"
