import pytest
from postgres_test_support import postgres_test_url

from knowledge_docs.errors import InputValidationError, SecurityPolicyError
from knowledge_docs.ontology.models import OntologyBundle, OntologyTerm
from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
from knowledge_docs.runtime.security import Principal


@pytest.mark.asyncio
async def test_authoring_context_can_use_pinned_ontology_before_first_release(tmp_path):
    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime"))
    )
    actor = Principal(tenant_id="t", actor_id="curator", roles=["curator"])
    bundle = OntologyBundle(
        ontology_id="urn:fibo",
        version_id="v1",
        name="Vocabulary",
        syntax="turtle",
        content="",
        nquads="",
        blank_node_scope="s",
        terms=[OntologyTerm(uri="urn:Bank", label="bank", kind="class")],
    )
    runtime._save("ontology_version", "v1", bundle.model_dump(), actor)
    request = {
        "query": "bank",
        "task": "extraction",
        "ontology_version_id": "v1",
        "class_uris": ["urn:Bank"],
    }
    context = await runtime.assemble_context(request, actor)
    assert context.release_id is None and context.graph_name is None and context.index is None
    assert [(item.kind, item.id) for item in context.items] == [("definition", "urn:Bank")]
    assert context.retrieval_mode == "ontology_only"
    assert "no_published_source_context" in context.omissions
    assert not context.complete
    with pytest.raises(SecurityPolicyError):
        await runtime.assemble_context(request, actor.model_copy(update={"roles": ["viewer"]}))
    with pytest.raises(InputValidationError):
        await runtime.assemble_context({**request, "task": "retrieval"}, actor)
    with pytest.raises(InputValidationError):
        await runtime.assemble_context({**request, "release_id": "missing"}, actor)
    with pytest.raises(InputValidationError):
        await runtime.assemble_context({**request, "ontology_version_id": ""}, actor)
