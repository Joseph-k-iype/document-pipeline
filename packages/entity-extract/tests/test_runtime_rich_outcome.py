"""Accepted SDK outcomes retain evidence through runtime artifact reloads."""

from entity_extract import ExtractionClient
from entity_extract.models import EvidenceSpan
from test_client import Provider


def test_candidate_projection_preserves_mention_support_and_assessments():
    result = ExtractionClient({"strategy": "llm_staged"}, provider=Provider()).extract(
        "Alice works at Acme. Alice."
    )
    mention = result.mentions[0]
    repeated = EvidenceSpan(
        block_id=mention.evidence[0].block_id,
        start=20,
        end=25,
        quote="Alice",
        evidence_refs=mention.evidence[0].evidence_refs,
    )
    result = result.model_copy(
        update={
            "mentions": (
                mention.model_copy(update={"evidence": (*mention.evidence, repeated)}),
                *result.mentions[1:],
            ),
            "ontology_contexts": ({"scope_digest": "pinned-scope"},),
        }
    )
    candidate = result.as_candidate_set()
    projected = candidate.mentions[0]
    assert projected.entity_id == mention.entity_id
    assert [(s.start, s.end) for s in projected.supporting_spans] == [(0, 5), (20, 25)]
    assert candidate.relation_assessments[0].entailment == "supported"
    assert candidate.ontology_contexts == [{"scope_digest": "pinned-scope"}]
    assert [(w.window_id, w.state) for w in candidate.window_manifest] == [
        (result.coverage[0].window_id, "accepted")
    ]


def test_runtime_retains_rich_result_and_reloads_accepted_artifacts(tmp_path):
    from postgres_test_support import postgres_test_url
    from test_disclosure import Executor

    from knowledge_docs.runtime.artifacts import ArtifactRef
    from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
    from knowledge_docs.runtime.extensions import RuntimeAdapters
    from knowledge_docs.runtime.security import Principal

    provider = Provider()
    runtime = DocumentRuntime(
        RuntimeSettings(
            data_dir=tmp_path,
            database_url=postgres_test_url("rich-runtime"),
            extraction_configuration={"strategy": "llm_staged"},
        ),
        adapters=RuntimeAdapters(model=provider, executor=Executor()),
    )
    actor = Principal(tenant_id="t", actor_id="operator", roles=["operator"])
    job = runtime.submit_files(
        [("a.txt", "text/plain", b"Alice works at Acme.")],
        actor,
        allow_external_processing=True,
    )[0]
    runtime.run_pending()
    state = runtime.ledger.get("job", job["id"], tenant="t")["payload"]
    assert state["state"] == "complete", state.get("error")
    metadata = runtime._get("document", job["document_id"], actor)["payload"]
    candidate = runtime._get("candidates", metadata["candidate_id"], actor)["payload"]
    from entity_extract.models import ExtractionResult

    rich = ExtractionResult.model_validate_json(
        runtime.artifacts.get(ArtifactRef.model_validate(candidate["sdk_result_artifact"]))
    )
    assert rich.id == metadata["candidate_id"]
    assert rich.assessments[0].verdict == "supported"
    assert candidate["metadata_ids"] == [record.id for record in rich.metadata.records]
    assert metadata["sdk_result_artifact"] == candidate["sdk_result_artifact"]
    from knowledge_docs.runtime.extraction import load_accepted_extraction

    accepted = runtime.ledger.list("extraction", tenant="t")[0]["payload"]
    projected, reloaded = load_accepted_extraction(
        runtime,
        accepted,
        lambda: runtime.authorization.require_document(actor, job["document_id"]),
    )
    assert reloaded == rich
    assert projected.id == rich.id
    from knowledge_docs.runtime.document_stages import DocumentStageRunner
    from knowledge_docs.runtime.stages import StageRequest

    provider.stages.clear()
    DocumentStageRunner(runtime).run(
        StageRequest(
            tenant_id="t",
            actor_id="operator",
            operation_id=job["id"],
            stage="extract",
            resource_class="model",
        ),
        actor,
    )
    assert provider.stages == []
    assert runtime.ledger.list("extraction", tenant="t")[0]["payload"] == accepted


def test_rich_artifact_reload_rechecks_current_permission(tmp_path):
    from types import SimpleNamespace

    import pytest

    from knowledge_docs.errors import SecurityPolicyError
    from knowledge_docs.runtime.artifacts import LocalArtifactStore
    from knowledge_docs.runtime.extraction import load_accepted_extraction

    rich = ExtractionClient({"strategy": "llm_joint"}, provider=Provider()).extract(
        "Alice works at Acme."
    )
    artifacts = LocalArtifactStore(tmp_path)
    candidate_ref = artifacts.put(
        rich.as_candidate_set().model_dump_json().encode(), tenant_id="t", kind="candidates"
    )
    rich_ref = artifacts.put(
        rich.model_dump_json().encode(), tenant_id="t", kind="extraction-results"
    )
    payload = {
        "artifact": candidate_ref.model_dump(),
        "sdk_result_artifact": rich_ref.model_dump(),
        "metadata_ids": [r.id for r in rich.metadata.records],
    }
    permitted = True
    original = artifacts.get

    def read_and_revoke(ref):
        nonlocal permitted
        value = original(ref)
        if ref == rich_ref:
            permitted = False
        return value

    def admission():
        if not permitted:
            raise SecurityPolicyError("Source access revoked")

    artifacts.get = read_and_revoke
    with pytest.raises(SecurityPolicyError, match="revoked"):
        load_accepted_extraction(SimpleNamespace(artifacts=artifacts), payload, admission)


def test_concurrent_acceptance_reloads_one_candidate_and_rich_artifact_pair(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from postgres_test_support import postgres_test_url

    from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
    from knowledge_docs.runtime.extraction import accept_extraction_output, load_accepted_extraction
    from knowledge_docs.runtime.security import Principal

    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("rich-race"))
    )
    actor = Principal(tenant_id="t", actor_id="operator", roles=["operator"])
    payloads = []
    for _ in range(2):
        rich = ExtractionClient({"strategy": "llm_joint"}, provider=Provider()).extract(
            "Alice works at Acme."
        )
        candidate = runtime.artifacts.put(
            rich.as_candidate_set().model_dump_json().encode(), tenant_id="t", kind="candidates"
        )
        full = runtime.artifacts.put(
            rich.model_dump_json().encode(), tenant_id="t", kind="extraction-results"
        )
        payloads.append(
            {
                "artifact": candidate.model_dump(),
                "sdk_result_artifact": full.model_dump(),
                "metadata_ids": [r.id for r in rich.metadata.records],
                "model": rich.model,
                "ontology_version": "",
            }
        )
    assert payloads[0]["sdk_result_artifact"] != payloads[1]["sdk_result_artifact"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        accepted = list(
            pool.map(
                lambda payload: accept_extraction_output(
                    runtime,
                    "same-input-producer",
                    payload,
                    actor,
                    admission=lambda: None,
                    parents=[],
                ),
                payloads,
            )
        )
    assert accepted[0] == accepted[1]
    assert accepted[0] in payloads
    candidate, rich = load_accepted_extraction(runtime, accepted[0], lambda: None)
    assert candidate == rich.as_candidate_set()


def test_duplicate_submission_retains_distinct_source_record_identity(tmp_path):
    from postgres_test_support import postgres_test_url
    from test_disclosure import Executor

    from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
    from knowledge_docs.runtime.extensions import RuntimeAdapters
    from knowledge_docs.runtime.security import Principal

    runtime = DocumentRuntime(
        RuntimeSettings(
            data_dir=tmp_path,
            database_url=postgres_test_url("duplicate-source"),
            extraction_configuration={"strategy": "llm_joint"},
        ),
        adapters=RuntimeAdapters(model=Provider(), executor=Executor()),
    )
    actor = Principal(tenant_id="t", actor_id="operator", roles=["operator"])
    for _ in range(2):
        job = runtime.submit_files(
            [("a.txt", "text/plain", b"Alice works at Acme.")],
            actor,
            allow_external_processing=True,
        )[0]
        runtime.run_pending()
        state = runtime._get("job", job["id"], actor)["payload"]
        assert state["state"] == "complete", state.get("error")


def test_legacy_mentions_keep_their_original_serialized_shape():
    from entity_extract.intelligence.extraction import Mention

    original = {
        "mention_id": "m",
        "label": "Alice",
        "class_uri": "urn:Person",
        "block_id": "b",
        "start": 0,
        "end": 5,
        "quote": "Alice",
    }
    assert Mention.model_validate(original).model_dump() == original


def test_legacy_provider_mention_schema_does_not_request_host_entity_links():
    from entity_extract.intelligence.extraction import ModelExtraction

    properties = ModelExtraction.model_json_schema()["$defs"]["Mention"]["properties"]
    assert "entity_id" not in properties
    assert "supporting_spans" not in properties
