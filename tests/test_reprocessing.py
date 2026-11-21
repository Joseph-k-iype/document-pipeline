import pytest
from test_disclosure import runtime_fixture

from knowledge_docs.errors import ConflictError, SecurityPolicyError


def request_for(runtime, actor, job, classes=None):
    metadata = runtime._get("document", job["document_id"], actor)["payload"]
    return dict(
        document_id=job["document_id"],
        base_processing_generation=metadata.get("processing_generation", metadata["generation_id"]),
        ontology_version_id=metadata["ontology_version_id"],
        extraction_scope={"class_uris": classes},
        allow_external_processing=True,
    )


def test_scoped_reprocessing_reuses_parse_and_document_identity(tmp_path):
    runtime, model, actor, job = runtime_fixture(tmp_path)
    runtime.run_pending()
    original = runtime.document(job["document_id"], actor)
    request = request_for(runtime, actor, job, ["https://ex/Company"])
    plan = runtime.preview_reprocessing(request, actor)
    assert plan["estimates"]["max_model_calls"] >= 1
    submitted = runtime.submit_reprocessing(plan["id"], actor)
    assert runtime.submit_reprocessing(plan["id"], actor) == submitted
    # Reauthoring must reuse the immutable neutral parse, without another parser call.
    runtime.executor.process = lambda *a, **k: pytest.fail("Reprocessing parsed source again")
    runtime.run_pending()
    assert runtime._get("job", submitted["id"], actor)["payload"]["state"] == "complete"
    result = runtime.document(job["document_id"], actor)
    assert result["document"] == original["document"]
    assert result["metadata"]["processing_generation"] != request["base_processing_generation"]
    assert result["metadata"]["extraction_scope"] == {"class_uris": ["https://ex/Company"]}
    assert len(runtime.documents(actor)) == 1
    assert runtime._get("processing_generation", result["metadata"]["processing_generation"], actor)


def test_stale_preview_and_revoked_access_fail_before_submit(tmp_path):
    runtime, model, actor, job = runtime_fixture(tmp_path)
    runtime.run_pending()
    plan = runtime.preview_reprocessing(request_for(runtime, actor, job), actor)
    row = runtime._get("document", job["document_id"], actor)
    runtime._save("document", row["id"], {**row["payload"], "name": "edited"}, actor)
    with pytest.raises(ConflictError):
        runtime.submit_reprocessing(plan["id"], actor)
    plan = runtime.preview_reprocessing(request_for(runtime, actor, job), actor)
    runtime.authorization.set_acl(job["document_id"], tenant="t", readers=[])
    with pytest.raises(SecurityPolicyError):
        runtime.submit_reprocessing(plan["id"], actor)


def test_saved_profiles_are_pinned_and_scope_validated(tmp_path):
    runtime, model, actor, job = runtime_fixture(tmp_path)
    version = runtime._get("job", job["id"], actor)["payload"]["ontology_version_id"]
    profile = runtime.save_extraction_profile(
        dict(
            name="Companies",
            ontology_version_id=version,
            extraction_scope={"class_uris": ["https://ex/Company"]},
        ),
        actor,
    )
    assert runtime.extraction_profiles(version, actor)[0] == profile


def test_reprocessing_preview_pages_all_supporting_approved_curation(tmp_path):
    runtime, model, actor, job = runtime_fixture(tmp_path)
    runtime.run_pending()
    document = runtime.document(job["document_id"], actor)["document"]
    evidence_id = document["evidence"][0]["evidence_id"]
    approved = [
        dict(
            id=f"approved-{index:04d}",
            subject_id="company",
            object_id=None,
            predicate_uri="urn:registered-name",
            literal=f"Value {index}",
            state="human_verified" if index % 2 else "policy_approved",
            document_ids=[job["document_id"]],
            evidence_refs=[evidence_id],
        )
        for index in range(401)
    ]

    class Graph:
        name = "fixture"

        def __init__(self):
            self.pages = []

        def initialize(self):
            return self

        def head(self):
            return {"revision": 1, "state": "draft"}

        def supporting_assertions(self, *, document_ids, authorized_scope, states, cursor, limit):
            assert document_ids == [job["document_id"]]
            assert job["document_id"] in authorized_scope
            assert set(states) == {"policy_approved", "human_verified"}
            assert limit == 200
            self.pages.append(cursor)
            start = int(cursor or 0)
            end = start + limit
            return {
                "items": approved[start:end],
                "complete": end >= len(approved),
                "next_cursor": str(end) if end < len(approved) else None,
                "consistency": "revision",
                "snapshot_id": "approved-fixture",
            }

        def entities_by_ids(self, ids):
            assert ids == ["company"]
            return [dict(id="company", label="Company", kind="https://ex/Company")]

    graph = Graph()

    def factory(name):
        graph.name = name
        return graph

    from dataclasses import replace

    runtime.adapters = replace(runtime.adapters, graph_factory=factory)
    model_calls = model.calls
    plan = runtime.preview_reprocessing(
        request_for(runtime, actor, job, ["https://ex/Company"]), actor
    )
    assert graph.pages == [None, "200", "400"]
    assert len(plan["conflicts"]) == 401
    assert {conflict["assertion_id"] for conflict in plan["conflicts"]} == {
        row["id"] for row in approved
    }
    assert all(conflict["action"] == "preserve" for conflict in plan["conflicts"])
    assert model.calls == model_calls


@pytest.mark.parametrize("orchestrator", ["local", "temporal"])
def test_reprocessing_submission_atomically_commits_its_dispatch_and_plan(
    tmp_path, orchestrator, monkeypatch
):
    from sqlalchemy import select

    from knowledge_docs.runtime.ledger import outbox
    from knowledge_docs.runtime.scheduling import TemporalScheduler

    runtime, model, actor, job = runtime_fixture(tmp_path)
    runtime.run_pending()
    plan = runtime.preview_reprocessing(request_for(runtime, actor, job), actor)
    if orchestrator == "temporal":
        runtime.settings = runtime.settings.model_copy(update={"orchestrator": "temporal"})
        runtime.scheduler = TemporalScheduler()
    submitted = runtime.submit_reprocessing(plan["id"], actor)
    with runtime.ledger.engine.connect() as conn:
        dispatched = (
            conn.execute(select(outbox).where(outbox.c.id == submitted["id"])).mappings().one()
        )
    assert dispatched["kind"] == runtime.scheduler.queue_kind
    assert dispatched["payload"] == runtime.scheduler.dispatch_payload(
        submitted["id"], "t", actor.actor_id
    )


def test_reprocessing_dispatch_failure_rolls_back_plan_job_and_submission_acceptance(
    tmp_path, monkeypatch
):
    runtime, model, actor, job = runtime_fixture(tmp_path)
    current = [100.0]
    runtime.ledger.clock = lambda: current[0]
    runtime.run_pending()
    plan = runtime.preview_reprocessing(request_for(runtime, actor, job), actor)
    before = runtime.ledger.get("reprocessing_plan", plan["id"], tenant="t")
    enqueue = runtime.ledger._enqueue_record

    def interrupt(*args, **kwargs):
        enqueue(*args, **kwargs)
        raise ConnectionError("dispatch capture unavailable")

    monkeypatch.setattr(runtime.ledger, "_enqueue_record", interrupt)
    with pytest.raises(ConnectionError):
        runtime.submit_reprocessing(plan["id"], actor)
    assert runtime.ledger.get("reprocessing_plan", plan["id"], tenant="t") == before
    assert len(runtime.ledger.list("job", tenant="t")) == 1
    monkeypatch.setattr(runtime.ledger, "_enqueue_record", enqueue)
    current[0] = 131
    resumed = runtime.submit_reprocessing(plan["id"], actor)
    assert runtime.submit_reprocessing(plan["id"], actor) == resumed


def test_sdk_reprocessing_captures_and_executes_dependency_plan(tmp_path):
    from dataclasses import replace

    from entity_extract import ExtractionClient
    from entity_extract.incremental import IncrementalResult

    from knowledge_docs.runtime.artifacts import ArtifactRef

    runtime, model, actor, job = runtime_fixture(tmp_path)
    runtime.adapters = replace(
        runtime.adapters, extraction=ExtractionClient({"strategy": "llm_joint"}, provider=model)
    )
    runtime.run_pending()
    original = runtime._get("document", job["document_id"], actor)["payload"]
    assert original.get("sdk_result_artifact")
    calls = model.calls
    preview = runtime.preview_reprocessing(request_for(runtime, actor, job), actor)
    assert preview["incremental_summary"]["reuse_windows"] == 1
    assert "incremental_plan_artifact" not in preview
    submitted = runtime.submit_reprocessing(preview["id"], actor)
    runtime.run_pending()
    operation = runtime._get("job", submitted["id"], actor)["payload"]
    assert operation["state"] == "complete", operation.get("error")
    current = runtime._get("document", job["document_id"], actor)["payload"]
    outcome = IncrementalResult.model_validate_json(
        runtime.artifacts.get(ArtifactRef.model_validate(current["incremental_result_artifact"]))
    )
    assert outcome.plan.id == preview["incremental_summary"]["id"]
    assert outcome.result.document.generation_id == preview["processing_generation"]
    assert model.calls == calls
    assert current["result"] == original["result"]


def test_sdk_incremental_preview_does_not_authorize_revoked_execution(tmp_path):
    from dataclasses import replace

    from entity_extract import ExtractionClient

    runtime, model, actor, job = runtime_fixture(tmp_path)
    runtime.adapters = replace(
        runtime.adapters, extraction=ExtractionClient({"strategy": "llm_joint"}, provider=model)
    )
    runtime.run_pending()
    preview = runtime.preview_reprocessing(request_for(runtime, actor, job), actor)
    calls = model.calls
    runtime.authorization.set_acl(job["document_id"], tenant="t", readers=[])
    with pytest.raises(SecurityPolicyError):
        runtime.submit_reprocessing(preview["id"], actor)
    assert model.calls == calls
