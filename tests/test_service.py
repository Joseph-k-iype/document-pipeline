import pytest
from postgres_test_support import postgres_test_url


def test_multiple_uploads_are_durable_and_source_access_is_live(tmp_path):
    from knowledge_docs.errors import SecurityPolicyError
    from knowledge_docs.runtime.security import Principal
    from knowledge_docs.workbench.service import Settings, WorkbenchService

    service = WorkbenchService(
        Settings(data_dir=tmp_path, database_url=postgres_test_url("runtime"))
    )
    principal = Principal(
        tenant_id="local", actor_id="operator", roles=["viewer", "curator", "operator"]
    )
    jobs = service.submit_files(
        [("a.txt", "text/plain", b"First document."), ("b.txt", "text/plain", b"Second document.")],
        principal,
    )
    assert len(jobs) == 2
    service.run_pending()
    documents = service.documents(principal)
    assert len(documents) == 2
    first = documents[0]["id"]
    assert service.document(first, principal)["chunks"]["chunks"]
    assert service.source(first, principal)
    service.authorization.set_acl(first, tenant="local", readers=[])
    with pytest.raises(SecurityPolicyError):
        service.document(first, principal)
    # Operational state survives a fresh service instance.
    other = WorkbenchService(Settings(data_dir=tmp_path, database_url=postgres_test_url("runtime")))
    assert len(other.documents(principal)) == 1


def test_ontology_changes_require_upload_and_existing_versions_stay_pinned(tmp_path):
    from knowledge_docs.errors import ConflictError, OntologyUploadRequiredError
    from knowledge_docs.runtime.security import Principal
    from knowledge_docs.workbench.service import Settings, WorkbenchService

    service = WorkbenchService(
        Settings(data_dir=tmp_path, database_url=postgres_test_url("runtime"))
    )
    principal = Principal(tenant_id="local", actor_id="operator", roles=["curator", "operator"])
    old = service.import_ontology(
        {"name": "Test", "content": "<urn:Old> a <http://www.w3.org/2002/07/owl#Class> ."},
        principal,
    )
    with pytest.raises(OntologyUploadRequiredError):
        service.create_changeset(
            {
                "target_type": "ontology",
                "ontology_id": old["id"],
                "base_version": old["version_id"],
                "rationale": "Documented change",
                "operations": [{"type": "replace_ontology", "content": ""}],
            },
            principal,
        )
    uploaded = service.upload_ontology(
        "next.ttl",
        b"<urn:New> a <http://www.w3.org/2002/07/owl#Class> .",
        principal,
        ontology_id=old["id"],
        base_version=old["version_id"],
    )
    assert service.ontology_version(old["version_id"], principal)["content"] == old["content"]
    assert (
        service._get("ontology", old["id"], principal)["payload"]["version_id"]
        == uploaded["version_id"]
    )
    with pytest.raises(ConflictError):
        service.upload_ontology(
            "stale.ttl",
            b"<urn:Stale> a <http://www.w3.org/2002/07/owl#Class> .",
            principal,
            ontology_id=old["id"],
            base_version=old["version_id"],
        )
