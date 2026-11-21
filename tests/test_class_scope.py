import pytest
from postgres_test_support import postgres_test_url

from knowledge_docs import DocumentClient
from knowledge_docs.errors import InputValidationError
from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
from knowledge_docs.runtime.extensions import RuntimeAdapters
from knowledge_docs.runtime.security import Principal


@pytest.fixture
def scoped_runtime(tmp_path):
    class Executor:
        def process(self, payload, *, timeout_seconds, **kwargs):
            return DocumentClient().process(payload, **kwargs)

    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime")),
        adapters=RuntimeAdapters(executor=Executor()),
    )
    actor = Principal(tenant_id="t", actor_id="operator", roles=["operator"])
    ontology = runtime.import_ontology(
        {
            "name": "Scope fixture",
            "content": """
        @prefix owl: <http://www.w3.org/2002/07/owl#> .
        @prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
        <urn:Company> a owl:Class ; rdfs:label "Company" .
        <urn:Product> a owl:Class ; rdfs:label "Product" .
        <urn:supplies> a owl:ObjectProperty .
        """,
        },
        actor,
    )
    return runtime, actor, ontology


def test_class_scope_is_pinned_and_persisted_without_changing_parse(scoped_runtime):
    runtime, actor, ontology = scoped_runtime
    file = [("same.txt", "text/plain", b"Acme supplies sensors.")]
    all_job = runtime.submit_files(file, actor, ontology_version_id=ontology["version_id"])[0]
    selected = runtime.submit_files(
        file,
        actor,
        ontology_version_id=ontology["version_id"],
        extraction_scope={"class_uris": ["urn:Company", "urn:Company"]},
    )[0]
    runtime.run_pending()
    all_record = runtime._get("job", all_job["id"], actor)["payload"]
    selected_record = runtime._get("job", selected["id"], actor)["payload"]
    assert all_record["extraction_scope"] == {"class_uris": None}
    assert selected_record["extraction_scope"] == {"class_uris": ["urn:Company"]}
    detail = runtime.document(selected["document_id"], actor)
    assert detail["metadata"]["extraction_scope"] == {"class_uris": ["urn:Company"]}
    assert all_record["parse_options"] == selected_record["parse_options"]
    catalog = runtime.ontology_classes(ontology["version_id"], actor, query="prod", limit=1)
    assert catalog["total"] == 1 and catalog["total_classes"] == 2
    assert catalog["items"][0]["uri"] == "urn:Product"


def test_unknown_class_and_scope_without_ontology_fail_before_capture(scoped_runtime):
    runtime, actor, ontology = scoped_runtime
    file = [("x.txt", "text/plain", b"Acme supplies sensors.")]
    for kwargs in [
        {"extraction_scope": {"class_uris": ["urn:Company"]}},
        {
            "ontology_version_id": ontology["version_id"],
            "extraction_scope": {"class_uris": ["urn:Missing"]},
        },
        {"ontology_version_id": ontology["version_id"], "extraction_scope": {"class_uris": []}},
    ]:
        with pytest.raises((InputValidationError, ValueError)):
            runtime.submit_files(file, actor, **kwargs)
    assert runtime.ledger.list("job", tenant=actor.tenant_id) == []


def test_http_class_catalog_and_multipart_scope_are_backend_driven(tmp_path):
    from fastapi.testclient import TestClient

    from knowledge_docs.workbench.app import create_app

    with TestClient(
        create_app(RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime"))),
        base_url="http://localhost",
        client=("127.0.0.1", 12345),
    ) as api:
        ontology = api.post(
            "/api/ontologies/upload",
            files={
                "file": ("classes.ttl", b"<urn:Company> a <http://www.w3.org/2002/07/owl#Class> .")
            },
            data={"name": "HTTP classes"},
        ).json()
        catalog = api.get(f"/api/ontology-versions/{ontology['version_id']}/classes")
        assert catalog.status_code == 200
        assert catalog.json()["items"][0]["uri"] == "urn:Company"
        response = api.post(
            "/api/documents",
            files=[("files", ("x.txt", b"Acme.", "text/plain"))],
            data={
                "ontology_version_id": ontology["version_id"],
                "class_uris": "urn:Company",
            },
        )
        assert response.status_code == 202, response.text
        job = api.get("/api/jobs/" + response.json()["jobs"][0]["id"]).json()
        assert job["extraction_scope"] == {"class_uris": ["urn:Company"]}
