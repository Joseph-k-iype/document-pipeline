"""Actual configured adapters survive HTTP admission and spawned execution."""

import time
from importlib import metadata

import pytest
from fastapi.testclient import TestClient
from postgres_test_support import postgres_test_url

from knowledge_docs.conformance import validate_chunk_set
from knowledge_docs.contracts import ChunkOptions, ChunkSet, DocumentArtifact
from knowledge_docs.runtime.client import RuntimeSettings
from knowledge_docs.workbench.app import create_app


@pytest.mark.integration
@pytest.mark.parametrize(
    "strategy,distribution",
    [("langchain_recursive", "langchain-text-splitters"), ("chonkie_fast", "chonkie")],
)
def test_selected_library_survives_http_and_spawned_worker(tmp_path, strategy, distribution):
    try:
        metadata.version(distribution)
    except metadata.PackageNotFoundError:
        pytest.skip("Install the selected optional chunking extra")
    app = create_app(
        RuntimeSettings(
            data_dir=tmp_path,
            parser_configuration={"bridges": [], "native_layout": False},
            chunker_adapters=[strategy],
            database_url=postgres_test_url("runtime"),
        )
    )
    source = "# Native evidence\n\n" + ("😀 Alpha supplies 汉字 sensors.  " * 300)
    with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 12345)) as api:
        caps = api.get("/api/capabilities").json()
        assert strategy in {s["id"] for s in caps["chunk_strategies"] if s["available"]}
        upload = api.post(
            "/api/documents",
            data={"strategy": strategy, "parser": "native_text"},
            files=[("files", ("native.md", source.encode(), "text/markdown"))],
        )
        assert upload.status_code == 202, upload.text
        app.state.service.run_pending()
        admitted = upload.json()["jobs"][0]
        deadline = time.monotonic() + 30
        while True:
            job = api.get("/api/jobs/" + admitted["job_id"]).json()
            if job["state"] in {"complete", "failed"} or time.monotonic() >= deadline:
                break
            app.state.service.run_pending()
            time.sleep(0.02)
        assert job["state"] == "complete", job
        path = "/api/documents/" + job["document_id"]
        result = api.get(path).json()
        chunks = ChunkSet.model_validate(result["chunks"])
        document = DocumentArtifact.model_validate(result["document"])
        assert chunks.options.strategy == strategy
        assert chunks.chunks[0].annotations["range_planner"]["provider"] == strategy
        validate_chunk_set(document, chunks, options=chunks.options).raise_for_errors()
        assert result["metadata"]["extraction_state"] == "pending_consent"
        preview = api.post(
            path + "/chunks/preview",
            json={
                "options": ChunkOptions(
                    strategy=strategy, target_chars=100, max_chars=160, max_bytes=300
                ).model_dump()
            },
        )
        assert preview.status_code == 200, preview.text
        assert api.get(path).json()["chunks"] == result["chunks"]
        activated = api.post(path + "/chunks/" + preview.json()["id"] + "/activate", json={})
        assert activated.status_code == 200, activated.text
        assert api.get(path).json()["document"] == result["document"]
