import pytest
from test_disclosure import runtime_fixture

from knowledge_docs.errors import SecurityPolicyError
from knowledge_docs.identity import digest
from knowledge_docs.semantic import AssertionDecision, GraphMutation


def test_recovering_unapplied_intent_requires_current_source_access(tmp_path):
    runtime, model, actor, job = runtime_fixture(tmp_path)
    runtime.run_pending()

    class Graph:
        name = "authoring"

        def marker(self, operation_id):
            return None

        def assertions_by_ids(self, ids):
            return [{"id": "fact", "document_ids": [job["document_id"]]}]

        def apply(self, *args, **kwargs):
            pytest.fail("Revoked source reached graph mutation")

    graph = Graph()
    runtime._graph = lambda name: graph
    operation = GraphMutation(
        operation_id="change",
        expected_revision=0,
        decisions=[
            AssertionDecision(
                id="fact",
                state="human_verified",
                rationale="Source inspected",
                actor_id=actor.actor_id,
            )
        ],
    )
    artifact = runtime.artifacts.put(
        operation.model_dump_json().encode(), tenant_id=actor.tenant_id, kind="graph-operations"
    )
    runtime._save(
        "changeset",
        "change",
        dict(
            id="change",
            target_type="graph",
            state="validated",
            validation={"conforms": True},
            operations=[{}],
        ),
        actor,
    )
    runtime._save(
        "graph_intent",
        "change",
        dict(graph=graph.name, operation=artifact.model_dump(), checksum=digest(operation)),
        actor,
    )
    runtime.authorization.set_acl(job["document_id"], tenant=actor.tenant_id, readers=[])
    with pytest.raises(SecurityPolicyError):
        runtime.apply_changeset("change", actor)
    assert runtime.ledger.get("graph_receipt", "change", tenant=actor.tenant_id) is None
