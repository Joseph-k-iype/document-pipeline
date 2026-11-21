"""Ontology files create immutable versions; authoring cannot rewrite them."""

import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from postgres_test_support import postgres_test_url

from knowledge_docs.errors import ConflictError, InputValidationError, SecurityPolicyError
from knowledge_docs.runtime.artifacts import ArtifactRef
from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
from knowledge_docs.runtime.security import Principal
from knowledge_docs.workbench.app import create_app

OLD = b"# Original bytes\r\n<urn:Old> a <http://www.w3.org/2002/07/owl#Class> .\r\n"
NEW = b"<urn:New> a <http://www.w3.org/2002/07/owl#Class> .\n"


def test_http_dependency_bundle_above_one_megabyte_reaches_sdk(runtime, monkeypatch):
    dependency = "#" + "x" * (1024 * 1024) + "\n" + NEW.decode()
    seen = []

    def upload(filename, payload, principal, **options):
        seen.append(options["dependencies"])
        return {"version_id": "uploaded"}

    monkeypatch.setattr(runtime, "upload_ontology", upload)
    with TestClient(
        create_app(runtime.settings, service=runtime),
        base_url="http://localhost",
        client=("127.0.0.1", 12345),
    ) as api:
        response = api.post(
            "/api/ontologies/upload",
            files={"file": ("root.ttl", OLD, "text/turtle")},
            data={"dependencies": json.dumps({"urn:dependency": dependency})},
        )
        assert response.status_code == 200, response.text
        assert seen == [{"urn:dependency": dependency}]
        rejected = api.post(
            "/api/ontologies/upload",
            files={"file": ("root.ttl", OLD, "text/turtle")},
            data={"dependencies": "x" * (8 * 1024 * 1024 + 1)},
        )
        assert rejected.status_code == 400
        assert len(seen) == 1


@pytest.fixture
def runtime(tmp_path):
    return DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime"))
    )


@pytest.fixture
def actor():
    return Principal(tenant_id="test", actor_id="operator", roles=["operator"])


def test_upload_append_retains_original_versions_and_rejects_stale_base(runtime, actor):
    first = runtime.upload_ontology("original.ttl", OLD, actor, name="Library")
    first_row = runtime._get("ontology_version", first["version_id"], actor)
    lineage = runtime.ledger.trace(first["version_id"], tenant=actor.tenant_id)
    assert all(edge["parent"] != edge["child"] for edge in lineage["edges"])
    second = runtime.upload_ontology(
        "next.ttl", NEW, actor, ontology_id=first["id"], base_version=first["version_id"]
    )
    assert second["id"] == first["id"]
    assert second["name"] == "Library"
    assert runtime._get("ontology_version", first["version_id"], actor) == first_row
    assert runtime.artifacts.get(ArtifactRef.model_validate(first["source"]["artifact"])) == OLD
    assert runtime.ontology_source(first["version_id"], actor) == OLD
    assert (
        runtime._get("ontology", first["id"], actor)["payload"]["version_id"]
        == second["version_id"]
    )
    with pytest.raises(ConflictError):
        runtime.upload_ontology(
            "stale.ttl",
            b"<urn:Stale> a <http://www.w3.org/2002/07/owl#Class> .",
            actor,
            ontology_id=first["id"],
            base_version=first["version_id"],
        )
    assert len(runtime.ledger.list("ontology_version", tenant=actor.tenant_id)) == 2
    assert {v["version_id"] for v in runtime.ontology_versions(first["id"], actor)["items"]} == {
        first["version_id"],
        second["version_id"],
    }
    diff = runtime.compare_ontology_versions(second["version_id"], first["version_id"], actor)
    assert any("urn:New" in line for line in diff["added"])
    assert any("urn:Old" in line for line in diff["removed"])


def test_import_compatibility_never_silently_overwrites_a_family(runtime, actor):
    first = runtime.import_ontology({"name": "Test", "content": OLD.decode()}, actor)
    with pytest.raises(ConflictError):
        runtime.import_ontology({"name": "Test", "content": NEW.decode()}, actor)
    assert runtime._get("ontology", first["id"], actor)["payload"]["content"] == OLD.decode()


@pytest.mark.parametrize("method", ["create", "preview", "validate", "apply", "propose"])
def test_ontology_changesets_and_llm_rewrite_are_rejected_before_work(runtime, actor, method):
    legacy = {
        "id": "legacy",
        "target_type": "ontology",
        "state": "validated",
        "validation": {"conforms": True},
        "operations": [{"type": "replace_ontology"}],
        "rationale": "Legacy request",
        "ontology_id": "unknown",
        "base_version": "old",
    }
    runtime._save("changeset", "legacy", legacy, actor)
    # Any provider access is a regression: reject before capability/consent/RDF work.
    runtime.provider = object()
    with pytest.raises(InputValidationError) as error:
        if method == "create":
            runtime.create_changeset(legacy, actor)
        elif method == "propose":
            asyncio.run(
                runtime.propose(
                    {"ontology_id": "unknown", "allow_external_processing": True}, actor
                )
            )
        else:
            getattr(runtime, method + "_changeset")("legacy", actor)
    assert error.value.code == "ontology_upload_required"
    assert runtime._get("changeset", "legacy", actor)["payload"]["state"] == "validated"
    assert runtime.ledger.list("ontology", tenant=actor.tenant_id) == []


def test_upload_enforces_authoring_and_tenant_boundaries(runtime, actor):
    first = runtime.upload_ontology("a.ttl", OLD, actor)
    viewer = actor.model_copy(update={"roles": ["viewer"]})
    with pytest.raises(SecurityPolicyError):
        runtime.upload_ontology("b.ttl", NEW, viewer)
    with pytest.raises(SecurityPolicyError):
        runtime.ontology_source(first["version_id"], viewer)
    other = actor.model_copy(update={"tenant_id": "other"})
    with pytest.raises(InputValidationError):
        runtime.upload_ontology(
            "b.ttl", NEW, other, ontology_id=first["id"], base_version=first["version_id"]
        )
    with pytest.raises(InputValidationError):
        runtime.ontology_source(first["version_id"], other)


def test_http_requires_file_upload_and_serves_immutable_versions(tmp_path):
    with TestClient(
        create_app(RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime"))),
        base_url="http://localhost",
        client=("127.0.0.1", 12345),
    ) as api:
        rejected = api.post("/api/ontologies", json={"content": OLD.decode()})
        assert rejected.status_code == 422
        assert rejected.json()["error"]["code"] == "ontology_upload_required"
        first = api.post(
            "/api/ontologies/upload",
            files={"file": ("original.ttl", OLD, "text/turtle")},
            data={"name": "Library"},
        )
        assert first.status_code == 200, first.text
        first = first.json()
        second = api.post(
            "/api/ontologies/upload",
            files={"file": ("next.ttl", NEW)},
            data={"ontology_id": first["id"], "base_version": first["version_id"]},
        )
        assert second.status_code == 200, second.text
        assert api.get(f"/api/ontology-versions/{first['version_id']}/source").content == OLD
        assert (
            api.get(f"/api/ontology-versions/{first['version_id']}").json()["content"]
            == OLD.decode()
        )
        versions = api.get(f"/api/ontologies/{first['id']}/versions")
        assert len(versions.json()["items"]) == 2
        assert (
            api.get(
                f"/api/ontology-versions/{second.json()['version_id']}/compare",
                params={"base_version": first["version_id"]},
            ).status_code
            == 200
        )
        stale = api.post(
            "/api/ontologies/upload",
            files={"file": ("stale.ttl", OLD)},
            data={"ontology_id": first["id"], "base_version": first["version_id"]},
        )
        assert stale.status_code == 409


def test_uploaded_non_turtle_and_locally_supplied_dependencies(runtime, actor):
    payload = b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns:owl="http://www.w3.org/2002/07/owl#"><owl:Class rdf:about="urn:XmlClass"/></rdf:RDF>'
    imported = runtime.upload_ontology("ontology.rdf", payload, actor)
    assert imported["syntax"] == "rdf/xml"
    assert imported["terms"][0]["uri"] == "urn:XmlClass"
    root = b"<urn:root> a <http://www.w3.org/2002/07/owl#Ontology>; <http://www.w3.org/2002/07/owl#imports> <urn:dep> ."
    dep = '<urn:dep> <http://www.w3.org/2002/07/owl#versionInfo> "1" . <urn:DependencyClass> a <http://www.w3.org/2002/07/owl#Class> .'
    imported = runtime.upload_ontology("root.ttl", root, actor, dependencies={"urn:dep": dep})
    assert "urn:dep" in imported["imports"]
    assert "urn:DependencyClass" in {term["uri"] for term in imported["terms"]}


def test_concurrent_uploads_commit_only_one_append(runtime, actor, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    first = runtime.upload_ontology("first.ttl", OLD, actor)
    rendezvous = Barrier(2)
    original_import = runtime.ontology_service.import_bundle

    def import_before_concurrent_commit(request, principal):
        bundle = original_import(request, principal)
        rendezvous.wait(timeout=15)
        return bundle

    monkeypatch.setattr(runtime.ontology_service, "import_bundle", import_before_concurrent_commit)

    def append(payload):
        try:
            return runtime.upload_ontology(
                "next.ttl",
                payload,
                actor,
                ontology_id=first["id"],
                base_version=first["version_id"],
            )
        except ConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(
            workers.map(append, [NEW, b"<urn:Other> a <http://www.w3.org/2002/07/owl#Class> ."])
        )
    accepted = [value for value in results if value is not None]
    assert len(accepted) == 1
    assert len(runtime.ledger.list("ontology_version", tenant=actor.tenant_id)) == 2
    assert len(runtime.ledger.list("ontology_upload", tenant=actor.tenant_id)) == 2
    assert (
        runtime._get("ontology", first["id"], actor)["payload"]["version_id"]
        == accepted[0]["version_id"]
    )


def test_upload_rejects_host_policy_denial_before_writing(runtime, actor):
    class DenyAuthoring:
        def require_authoring(self, principal, corpus):
            raise SecurityPolicyError("Authoring denied by host")

    runtime.host_policy = DenyAuthoring()
    with pytest.raises(SecurityPolicyError):
        runtime.upload_ontology("a.ttl", OLD, actor)
    assert runtime.ledger.list("ontology_version", tenant=actor.tenant_id) == []
    assert list(runtime.artifacts.root.rglob("ontology-originals")) == []


@pytest.mark.parametrize("options", [{"ontology_id": "missing"}, {"base_version": "missing"}])
def test_append_requires_family_and_base_version_together(runtime, actor, options):
    with pytest.raises(InputValidationError):
        runtime.upload_ontology("a.ttl", OLD, actor, **options)
    assert runtime.ledger.list("ontology_version", tenant=actor.tenant_id) == []


def test_http_version_catalog_accepts_ontology_iri_family_ids(tmp_path):
    from urllib.parse import quote

    with TestClient(
        create_app(RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime"))),
        base_url="http://localhost",
        client=("127.0.0.1", 12345),
    ) as api:
        uploaded = api.post(
            "/api/ontologies/upload",
            files={
                "file": (
                    "iri.ttl",
                    b"<https://example.test/ontology/main> a <http://www.w3.org/2002/07/owl#Ontology> .",
                )
            },
        ).json()
        family = quote(uploaded["id"], safe="")
        versions = api.get(f"/api/ontologies/{family}/versions")
        assert versions.status_code == 200, versions.text
        assert versions.json()["items"][0]["version_id"] == uploaded["version_id"]
        detail = api.get(f"/api/ontologies/{family}")
        assert detail.status_code == 200, detail.text
        assert detail.json()["ontology_id"] == "https://example.test/ontology/main"
