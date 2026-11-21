from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from postgres_test_support import postgres_test_url

from knowledge_docs.errors import ConflictError
from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
from knowledge_docs.runtime.security import Principal


def test_two_resumers_have_one_active_projection(tmp_path, monkeypatch):
    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime"))
    )
    actor = Principal(tenant_id="t", actor_id="operator", roles=["operator"])
    runtime._save(
        "release",
        "r",
        {"id": "r", "state": "building", "corpus_id": "default", "graph": "g", "index": "i"},
        actor,
    )
    entered, release = Event(), Event()
    calls = []
    monkeypatch.setattr(runtime, "_seal_release", lambda *args: None)
    monkeypatch.setattr(runtime, "_validate_release", lambda *args: None)
    monkeypatch.setattr(runtime, "_embed_release", lambda *args: None)
    monkeypatch.setattr(runtime, "_graph", lambda *args: object())

    def project(record, graph, principal):
        calls.append(record["id"])
        entered.set()
        if len(calls) == 1:
            assert release.wait(5)
        record = {**record, "state": "ready"}
        runtime._save("release", "r", record, actor)
        return record

    monkeypatch.setattr(runtime, "_project_release", project)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(runtime.resume_release, "r", actor)
        assert entered.wait(5)
        try:
            with pytest.raises(ConflictError):
                runtime.resume_release("r", actor)
        finally:
            release.set()
        assert first.result(timeout=5)["state"] == "ready"
    assert calls == ["r"]
    assert runtime.resume_release("r", actor)["state"] == "ready"


def test_release_builder_rejects_stale_checkpoint(tmp_path):
    from knowledge_docs.runtime.releases import ReleaseBuilder

    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime"))
    )
    actor = Principal(tenant_id="t", actor_id="operator", roles=["operator"])
    runtime._save("release", "r", {"id": "r", "state": "building"}, actor)
    builder = ReleaseBuilder(runtime)
    old = runtime._get("release", "r", actor)
    runtime._save("release", "r", {"id": "r", "state": "ready"}, actor)
    with pytest.raises(ConflictError):
        builder.checkpoint(old, {"state": "building"}, actor)
