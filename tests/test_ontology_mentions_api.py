from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from test_open_knowledge_product import prepared

from knowledge_docs.errors import InputValidationError, SecurityPolicyError, ValidationFailure
from knowledge_docs.runtime.security import Principal
from knowledge_docs.workbench.app import create_app


def fixture(tmp_path):
    runtime, model, actor, job = prepared(tmp_path, consent=False)
    bundle = runtime.import_ontology(
        {
            "name": "Companies",
            "content": """@prefix ex: <https://example.org/> .
                @prefix owl: <http://www.w3.org/2002/07/owl#> .
                @prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
                ex:Company a owl:Class; rdfs:label "Company" .
                ex:Northwind a ex:Company; rdfs:label "Northwind" .""",
        },
        actor,
    )
    original = runtime.document(job["document_id"], actor)
    request = {
        "ontology_version_id": bundle["version_id"],
        "expected_document_generation_id": original["document"]["generation_id"],
        "scope": {"class_uris": None},
    }
    return runtime, model, actor, job["document_id"], original, request


def test_mention_preview_is_readonly_exact_pinned_and_local(tmp_path):
    runtime, model, actor, document_id, original, request = fixture(tmp_path)

    class Identity:
        async def authenticate(self, request):
            return actor

    app = create_app(runtime.settings, service=runtime, identity_provider=Identity())
    path = f"/api/documents/{document_id}/mentions/preview"
    with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 12345)) as api:
        response = api.post(path, json=request)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["complete"] is True
        assert result["ontology_version_id"] == request["ontology_version_id"]
        assert result["document_generation_id"] == request["expected_document_generation_id"]
        mention = result["mentions"][0]
        assert mention["quote"] == "Northwind"
        assert mention["candidates"][0]["kind"] == "instance"
        assert mention["resolution"] == "unresolved"
        assert runtime.document(document_id, actor) == original
        assert model.calls == 0
        assert not runtime.ledger.list("candidates", tenant=actor.tenant_id)
        assert (
            api.post(path, json={**request, "expected_document_generation_id": "stale"}).status_code
            == 409
        )
        assert (
            api.post(
                path, json={**request, "scope": {"class_uris": ["https://wrong/Class"]}}
            ).status_code
            == 422
        )
        runtime.authorization.set_acl(document_id, tenant=actor.tenant_id, readers=[])
        assert api.post(path, json=request).status_code == 403


def test_mention_preview_rechecks_authorization_and_injected_output(tmp_path):
    from knowledge_docs.ontology.mentions import OntologyMentionDetector

    runtime, model, actor, document_id, _, request = fixture(tmp_path)

    class Incorrect:
        def detect(self, *args, **kwargs):
            result = OntologyMentionDetector().detect(*args, **kwargs)
            return result.model_copy(update={"document_generation_id": "stale"})

    runtime.adapters = replace(runtime.adapters, ontology_mention_detector=Incorrect())
    with pytest.raises(ValidationFailure):
        runtime.preview_ontology_mentions(document_id, request, actor)

    class Revoking:
        def detect(self, *args, **kwargs):
            result = OntologyMentionDetector().detect(*args, **kwargs)
            runtime.authorization.set_acl(document_id, tenant=actor.tenant_id, readers=[])
            return result

    runtime.adapters = replace(runtime.adapters, ontology_mention_detector=Revoking())
    with pytest.raises(SecurityPolicyError):
        runtime.preview_ontology_mentions(document_id, request, actor)
    assert model.calls == 0


def test_mention_preview_requires_curator_and_current_tenant_ontology(tmp_path):
    runtime, _, actor, document_id, _, request = fixture(tmp_path)
    viewer = Principal(tenant_id=actor.tenant_id, actor_id="reader", roles=["viewer"])
    with pytest.raises(SecurityPolicyError):
        runtime.preview_ontology_mentions(document_id, request, viewer)
    # The same digest in another tenant is not an authorized local bundle.
    actor_other = Principal(tenant_id="other", actor_id="operator", roles=["operator"])
    other_job = runtime.submit_files(
        [("other.txt", "text/plain", b"Northwind supplies sensors.")], actor_other
    )[0]
    runtime.run_pending()
    other_document = runtime.document(other_job["document_id"], actor_other)
    with pytest.raises(InputValidationError, match="not found"):
        runtime.preview_ontology_mentions(
            other_job["document_id"],
            {
                **request,
                "expected_document_generation_id": other_document["document"]["generation_id"],
            },
            actor_other,
        )
