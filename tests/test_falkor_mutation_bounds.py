import pytest

from knowledge_docs.adapters.falkor import FalkorGraph
from knowledge_docs.errors import ResourceLimitError
from knowledge_docs.semantic import AssertionRecord, GraphMutation


@pytest.mark.parametrize("kind", ["decisions", "purge_record_ids"])
def test_other_deep_update_scopes_use_the_same_prequery_bound(kind):
    from knowledge_docs.semantic import AssertionDecision

    graph = object.__new__(FalkorGraph)
    graph.marker = lambda operation_id: None
    graph._rows = lambda *args: pytest.fail("Unsafe deep updates reached the graph")
    values = (
        [
            AssertionDecision(id=f"a{i}", state="needs_review", rationale="Review", actor_id="a")
            for i in range(200)
        ]
        if kind == "decisions"
        else [f"r{i}" for i in range(200)]
    )
    with pytest.raises(ResourceLimitError):
        graph.apply(
            GraphMutation(operation_id="large-update", expected_revision=0, **{kind: values})
        )


def test_deep_generated_assertion_queries_fail_before_reaching_database():
    graph = object.__new__(FalkorGraph)
    graph.marker = lambda operation_id: None

    def forbidden(*args):
        pytest.fail("Unsafe deep mutation must not reach the graph query planner")

    graph._rows = forbidden
    operation = GraphMutation(
        operation_id="large",
        expected_revision=0,
        assertions=[
            AssertionRecord(
                id=f"a{i}",
                subject_id="s",
                object_id="o",
                predicate_uri="urn:p",
                document_ids=["d"],
                evidence_refs=["e"],
            )
            for i in range(200)
        ],
    )
    with pytest.raises(ResourceLimitError, match="assertion"):
        graph.apply(operation)
