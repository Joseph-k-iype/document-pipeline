import pytest
from postgres_test_support import postgres_test_url

from knowledge_docs.errors import ConflictError
from knowledge_docs.runtime.artifacts import ArtifactRef
from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
from knowledge_docs.runtime.releases import ReleaseBuilder
from knowledge_docs.runtime.security import Principal


def test_release_stages_do_distinct_work_and_replay_artifact_receipts(tmp_path, monkeypatch):
    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime"))
    )
    actor = Principal(tenant_id="t", actor_id="operator", roles=["operator"])
    runtime._save(
        "release",
        "r",
        dict(
            id="r",
            state="constructing",
            corpus_id="default",
            graph="g",
            graph_revision=0,
            index="i",
            documents=[],
            document_ids=[],
        ),
        actor,
    )
    calls = []
    monkeypatch.setattr(runtime, "_graph", lambda name: object())

    def phase(name, changes):
        def run(release, *args):
            calls.append(name)
            runtime._save("release", "r", {**release, **changes}, actor)
            return {**release, **changes}

        return run

    monkeypatch.setattr(runtime, "_seal_release", phase("seal", {"graph_backup": {"test": True}}))
    monkeypatch.setattr(
        runtime,
        "_validate_release",
        phase("validate", {"validation_receipt": {"conforms": True}}),
        raising=False,
    )
    monkeypatch.setattr(runtime, "_embed_release", phase("embed", {"embedding_batches": []}))
    monkeypatch.setattr(
        runtime,
        "_project_release",
        phase("project", {"state": "projected", "projection_receipt": {"proof": True}}),
    )
    monkeypatch.setattr(
        runtime, "_accept_release", phase("accept", {"state": "ready"}), raising=False
    )
    builder = ReleaseBuilder(runtime)
    with pytest.raises(ConflictError, match="order"):
        builder.run_stage("r", actor, "release_project")
    first = builder.run_stage("r", actor, "release_seal")
    assert (
        first["next_stage"] == "release_validate" and first["next_resource_class"] == "validation"
    )
    assert builder.run_stage("r", actor, "release_seal") == first
    assert calls == ["seal"]
    builder.run_stage("r", actor, "release_validate")
    assert calls == ["seal", "validate"]
    builder.run_stage("r", actor, "release_embed")
    projected = builder.run_stage("r", actor, "release_project")
    assert projected["state"] == "complete" and projected["next_stage"] == "release_accept"
    assert runtime._get("release", "r", actor)["payload"]["state"] == "projected"
    final = builder.run_stage("r", actor, "release_accept")
    assert final["state"] == "ready" and final["next_stage"] is None
    assert calls == ["seal", "validate", "embed", "project", "accept"]
    runtime.artifacts.get(ArtifactRef.model_validate(final["artifact"]))


def test_replayed_release_receipt_rechecks_access_after_artifact_read(tmp_path, monkeypatch):
    from knowledge_docs.errors import SecurityPolicyError

    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime"))
    )
    actor = Principal(tenant_id="t", actor_id="operator", roles=["operator"])
    runtime.authorization.set_acl("doc", tenant="t", readers=["operator"])
    runtime._save(
        "release",
        "r",
        dict(
            id="r",
            state="constructing",
            corpus_id="default",
            graph="g",
            graph_revision=0,
            index="i",
            documents=[],
            document_ids=["doc"],
        ),
        actor,
    )
    monkeypatch.setattr(runtime, "_graph", lambda name: object())
    monkeypatch.setattr(runtime, "_seal_release", lambda *args: None)
    builder = ReleaseBuilder(runtime)
    builder.run_stage("r", actor, "release_seal")
    original_get = runtime.artifacts.get

    def revoke_after_read(ref):
        value = original_get(ref)
        runtime.authorization.set_acl("doc", tenant="t", readers=[])
        return value

    monkeypatch.setattr(runtime.artifacts, "get", revoke_after_read)
    with pytest.raises(SecurityPolicyError):
        builder.run_stage("r", actor, "release_seal")
