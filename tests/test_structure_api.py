from fastapi.testclient import TestClient
from postgres_test_support import postgres_test_url
from test_disclosure import Executor

from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
from knowledge_docs.runtime.extensions import RuntimeAdapters
from knowledge_docs.runtime.security import Principal
from knowledge_docs.workbench.app import create_app


def test_structure_endpoint_is_local_source_authorized_and_does_not_change_parse(tmp_path):
    settings = RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime"))
    runtime = DocumentRuntime(settings, adapters=RuntimeAdapters(executor=Executor()))
    actor = Principal(tenant_id="structure", actor_id="curator", roles=["operator", "viewer"])
    job = runtime.submit_files(
        [
            (
                "paper.md",
                "text/markdown",
                b"# Findings\n\nSee [1].\n\n# References\n\n[1] A. Author. 2020. Paper.",
            )
        ],
        actor,
    )[0]
    runtime.run_pending()
    original = runtime.document(job["document_id"], actor)

    class Identity:
        async def authenticate(self, request):
            return actor

    app = create_app(settings, service=runtime, identity_provider=Identity())
    with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 12345)) as api:
        inspected = api.get(f"/api/documents/{job['document_id']}/structure")
        assert inspected.status_code == 200, inspected.text
        assert inspected.json()["generation_id"] == original["document"]["generation_id"]
        assert inspected.json()["blocks"][1]["citations"][0]["status"] == "matched"
        assert runtime.document(job["document_id"], actor) == original
        runtime.authorization.set_acl(job["document_id"], tenant=actor.tenant_id, readers=[])
        denied = api.get(f"/api/documents/{job['document_id']}/structure")
        assert denied.status_code == 403


def test_injected_inspectors_cannot_publish_unanchored_text_or_outdated_access(tmp_path):
    from dataclasses import replace

    import pytest
    from test_open_knowledge_product import prepared

    from knowledge_docs.errors import SecurityPolicyError, ValidationFailure
    from knowledge_docs.structure import CitationAnnotation, inspect_structure

    runtime, model, actor, job = prepared(tmp_path, consent=False)

    def unanchored(document):
        result = inspect_structure(document)
        block = result.blocks[0].model_copy(
            update={
                "citations": [
                    CitationAnnotation(
                        id="unanchored",
                        kind="numeric",
                        start=0,
                        end=9,
                        text="Different",
                    )
                ]
            }
        )
        return result.model_copy(update={"blocks": [block]})

    runtime.adapters = replace(runtime.adapters, structure_inspector=unanchored)
    with pytest.raises(ValidationFailure, match="exact retained source"):
        runtime.inspect_structure(job["document_id"], actor)

    def revoke(document):
        result = inspect_structure(document)
        runtime.authorization.set_acl(job["document_id"], tenant=actor.tenant_id, readers=[])
        return result

    runtime.adapters = replace(runtime.adapters, structure_inspector=revoke)
    with pytest.raises(SecurityPolicyError):
        runtime.inspect_structure(job["document_id"], actor)
    assert model.calls == 0
