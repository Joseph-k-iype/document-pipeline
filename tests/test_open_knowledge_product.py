"""Ontology is optional knowledge-product context, never a graph prerequisite."""

import pytest
from postgres_test_support import postgres_test_url
from test_disclosure import Executor, Model

from knowledge_docs.errors import SecurityPolicyError
from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
from knowledge_docs.runtime.extensions import RuntimeAdapters
from knowledge_docs.runtime.security import Principal


def prepared(tmp_path, *, consent):
    model = Model()
    model.calls = 0
    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime")),
        adapters=RuntimeAdapters(model=model, executor=Executor()),
    )
    actor = Principal(tenant_id="t", actor_id="operator", roles=["operator"])
    job = runtime.submit_files(
        [("facts.txt", "text/plain", b"Northwind supplies sensors.")],
        actor,
        allow_external_processing=consent,
    )[0]
    runtime.run_pending()
    return runtime, model, actor, job


def test_consented_document_extracts_without_an_ontology(tmp_path):
    runtime, model, actor, job = prepared(tmp_path, consent=True)
    assert runtime._get("job", job["id"], actor)["payload"]["state"] == "complete"
    assert model.calls == 1
    candidate = runtime.candidate_details(job["document_id"], actor)
    assert candidate.extraction_mode == "open"
    assert candidate.ontology_version_id == ""
    metadata = runtime.document(job["document_id"], actor)["metadata"]
    assert metadata["extraction_complete"] is True
    assert metadata["extraction_mode"] == "open"
    assert metadata["integration_state"] == "empty"


def test_local_preparation_reports_pending_graph_consent(tmp_path):
    runtime, model, actor, job = prepared(tmp_path, consent=False)
    assert model.calls == 0
    metadata = runtime.document(job["document_id"], actor)["metadata"]
    assert metadata["status"] == "complete"
    assert metadata["extraction_state"] == "pending_consent"
    assert metadata["extraction_complete"] is False


def test_open_reprocessing_preview_is_local_and_submit_requires_consent(tmp_path):
    runtime, model, actor, job = prepared(tmp_path, consent=False)
    original = runtime.document(job["document_id"], actor)
    request = dict(
        document_id=job["document_id"],
        base_processing_generation=original["metadata"]["processing_generation"],
        ontology_version_id=None,
    )
    preview = runtime.preview_reprocessing(request, actor)
    assert preview["extraction_mode"] == "open"
    assert model.calls == 0
    with pytest.raises(SecurityPolicyError, match="consent"):
        runtime.submit_reprocessing(preview["id"], actor)
    preview = runtime.preview_reprocessing({**request, "allow_external_processing": True}, actor)
    runtime.submit_reprocessing(preview["id"], actor)
    runtime.executor.process = lambda *a, **k: pytest.fail("Reprocessing parsed source again")
    runtime.run_pending()
    current = runtime.document(job["document_id"], actor)
    assert current["document"] == original["document"]
    assert current["metadata"]["extraction_complete"] is True
    assert model.calls == 1


@pytest.mark.parametrize("existing", [False, True])
def test_open_graph_mutations_reject_unregistered_endpoint_classes(tmp_path, existing):
    from knowledge_docs.errors import ValidationFailure
    from knowledge_docs.semantic import AssertionRecord, EntityRecord, GraphMutation

    runtime, model, actor, job = prepared(tmp_path, consent=False)
    source = runtime.document(job["document_id"], actor)["document"]

    class Graph:
        def entities_by_ids(self, ids):
            return [{"id": "northwind", "kind": "javascript:unsafe"}] if existing else []

    runtime.graph_for = lambda *args: Graph()
    operation = GraphMutation(
        operation_id="unsafe-kind",
        expected_revision=0,
        entities=[
            EntityRecord(
                id="northwind",
                label="Northwind",
                kind="urn:knowledge-docs:open:class:company" if existing else "javascript:unsafe",
            )
        ],
        assertions=[
            AssertionRecord(
                id="fact",
                subject_id="northwind",
                predicate_uri="urn:knowledge-docs:open:property:supplies",
                literal="sensors",
                document_ids=[job["document_id"]],
                evidence_refs=[source["evidence"][0]["evidence_id"]],
            )
        ],
    )
    with pytest.raises(ValidationFailure, match="class identifiers"):
        runtime.write_graph(operation, actor)


def test_switching_to_open_extraction_previews_removed_ontology_scope(tmp_path):
    from test_disclosure import runtime_fixture

    runtime, model, actor, job = runtime_fixture(tmp_path)
    runtime.run_pending()
    metadata = runtime.document(job["document_id"], actor)["metadata"]
    preview = runtime.preview_reprocessing(
        dict(
            document_id=job["document_id"],
            base_processing_generation=metadata["processing_generation"],
            ontology_version_id=None,
        ),
        actor,
    )
    assert preview["scope_diff"]["removed"] == ["https://ex/Company"]
    assert preview["scope_diff"]["from_mode"] == "ontology_guided"
    assert preview["scope_diff"]["to_mode"] == "open"
