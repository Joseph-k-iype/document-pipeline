import os
import uuid

import pytest

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("backend", ["s3", "gcs"])
def test_cloud_artifact_adapter_conformance_against_http_emulators(backend):
    if not os.getenv("KDOCS_OBJECT_INTEGRATION"):
        pytest.skip("docker compose --profile objects up -d")
    from knowledge_docs.runtime.artifacts import FsspecArtifactStore

    if backend == "s3":
        from knowledge_docs.configuration import read_env

        env = read_env()
        store = FsspecArtifactStore(
            "s3://knowledge-docs/artifacts",
            storage_options={
                "key": env.get("MINIO_ACCESS_KEY", "kdocs-local"),
                "secret": env.get("MINIO_SECRET_KEY", "local-minio-development-only"),
                "client_kwargs": {
                    "endpoint_url": env.get("MINIO_ENDPOINT_URL", "http://127.0.0.1:19000"),
                    "region_name": "us-east-1",
                },
                "config_kwargs": {
                    "retries": {"max_attempts": 2},
                    "connect_timeout": 5,
                    "read_timeout": 15,
                },
            },
        )
    else:
        import httpx

        response = httpx.post(
            "http://127.0.0.1:14443/storage/v1/b", json={"name": "knowledge-docs"}
        )
        assert response.status_code in [200, 409]
        store = FsspecArtifactStore(
            "gs://knowledge-docs/artifacts",
            storage_options={
                "token": "anon",
                "endpoint_url": "http://127.0.0.1:14443",
                "project": "test",
            },
        )
    payload = ("Immutable RDF evidence " + uuid.uuid4().hex + " café").encode()
    ref = store.put(payload, tenant_id="conformance", kind="source")
    assert store.get(ref) == payload
    # Adapter receipts contain immutable attempt keys and exact content checksums.
    again = store.put(payload, tenant_id="conformance", kind="source")
    assert again.sha256 == ref.sha256 and again.key != ref.key
    from knowledge_docs.errors import EvidenceIntegrityError, SecurityPolicyError

    with pytest.raises(EvidenceIntegrityError):
        store.get(ref.model_copy(update={"sha256": "0" * 64}))
    with pytest.raises(SecurityPolicyError):
        store.put(payload, tenant_id="../escape", kind="source")
    store.fs.rm(store._path(ref.key))
    store.fs.rm(store._path(again.key))
