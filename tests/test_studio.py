from fastapi.testclient import TestClient
from postgres_test_support import postgres_test_url

from knowledge_docs.runtime.client import RuntimeSettings
from knowledge_docs.workbench.app import create_app


def test_backend_catalog_drives_studio_and_previews_preserve_parse_and_detect_stale_drafts(
    tmp_path,
):
    app = create_app(
        RuntimeSettings(
            data_dir=tmp_path,
            parser_configuration={"bridges": [], "native_layout": False},
            database_url=postgres_test_url("runtime"),
        )
    )
    with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 12345)) as client:
        caps = client.get("/api/capabilities").json()
        assert {"docling", "mineru", "unstructured", "marker"}.issubset(
            {p["engine_id"] for p in caps["parsers"]}
        )
        assert all(
            not p["available"]
            for p in caps["parsers"]
            if p["engine_id"] in ["docling", "mineru", "unstructured", "marker"]
        )
        assert len(caps["chunk_strategies"]) >= 11
        response = client.post(
            "/api/documents",
            files=[
                (
                    "files",
                    (
                        "policy.md",
                        b"# Payments\n\nPay within 30 days. Retain receipts.\n\n# Exception\n\nA disputed invoice is reviewed.",
                        "text/markdown",
                    ),
                )
            ],
        )
        import time

        for _ in range(100):
            app.state.service.run_pending()
            job = client.get("/api/jobs/" + response.json()["jobs"][0]["job_id"]).json()
            if job["state"] in ["complete", "failed"]:
                break
            time.sleep(0.02)
        assert job["state"] == "complete", job
        path = "/api/documents/" + job["document_id"]
        original = client.get(path).json()
        preview = client.post(
            path + "/chunks/preview",
            json={"options": {"strategy": "sentence", "contextual_prefix": False}},
        )
        assert preview.status_code == 200, preview.text
        data = preview.json()
        assert data["chunks"]["document_generation_id"] == original["document"]["generation_id"]
        assert data["stats"]["chunks"] >= 3
        assert (
            client.get(path).json()["chunks"]["generation_id"]
            == original["chunks"]["generation_id"]
        )
        assert client.post(path + "/chunks/" + data["id"] + "/activate", json={}).status_code == 200
        assert client.get(path).json()["document"] == original["document"]
        assert client.post(path + "/chunks/" + data["id"] + "/activate", json={}).status_code == 409
        assert (
            client.post(
                path + "/chunks/preview", json={"options": {"strategy": "semantic"}}
            ).status_code
            == 403
        )
        assert (
            client.post(
                path + "/chunks/preview", json={"options": {"strategy": "by_page"}}
            ).status_code
            == 503
        )
        assert client.post(path + "/recommend", json={}).json()["strategy"] == "by_title"
        unknown = client.post(
            "/api/documents",
            files=[("files", ("x.txt", b"x", "text/plain"))],
            data={"strategy": "invented"},
        )
        assert unknown.status_code == 503
