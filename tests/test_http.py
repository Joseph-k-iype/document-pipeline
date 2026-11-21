from fastapi.testclient import TestClient
from postgres_test_support import postgres_test_url


def test_local_service_upload_and_security_boundary(tmp_path):
    from knowledge_docs.workbench.app import create_app
    from knowledge_docs.workbench.service import Settings

    app = create_app(Settings(data_dir=tmp_path, database_url=postgres_test_url("runtime")))
    with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 12345)) as client:
        assert client.get("/api/status").status_code == 200
        assert (
            client.get("/api/status", headers={"Origin": "https://hostile.example"}).status_code
            == 403
        )
        response = client.post(
            "/api/documents",
            files=[("files", ("test.txt", b"An evidence-backed document.", "text/plain"))],
        )
        assert response.status_code == 202
        service = app.state.service
        # Execute the durable worker explicitly; the lifespan pump may already
        # have claimed it, so poll the concrete job rather than assume timing.
        import time

        for _ in range(100):
            service.run_pending()
            job = client.get("/api/jobs/" + response.json()["jobs"][0]["job_id"]).json()
            if job["state"] in ["complete", "failed"]:
                break
            time.sleep(0.02)
        assert job["state"] == "complete", job
        assert client.get("/api/documents/" + job["document_id"]).json()["chunks"]["chunks"]


def test_shared_service_fails_closed_without_identity(tmp_path):
    import pytest

    from knowledge_docs.errors import SecurityPolicyError
    from knowledge_docs.workbench.app import create_app
    from knowledge_docs.workbench.service import Settings

    with pytest.raises(SecurityPolicyError):
        create_app(
            Settings(data_dir=tmp_path, mode="shared", database_url=postgres_test_url("runtime"))
        )


def test_chunked_request_cannot_bypass_body_limit(tmp_path):
    from knowledge_docs.workbench.app import create_app
    from knowledge_docs.workbench.service import Settings

    app = create_app(
        Settings(
            data_dir=tmp_path, max_request_bytes=1000, database_url=postgres_test_url("runtime")
        )
    )
    with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 12345)) as client:
        response = client.post(
            "/api/ontologies",
            content=iter([b'{"content":"', b"a" * 2000, b'"}']),
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code == 413, response.text
