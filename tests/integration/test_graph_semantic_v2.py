"""Authoritative semantic records and qualifiers survive actual FalkorDB roundtrips."""

import uuid

import pytest

from knowledge_docs import semantic
from knowledge_docs.adapters.falkor import FalkorGraph
from knowledge_docs.errors import ConflictError, ValidationFailure
from knowledge_docs.semantic import (
    AssertionQualifiers,
    AssertionRecord,
    EntityRecord,
    GraphMutation,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def graph():
    import os

    if not os.environ.get("KDOCS_INTEGRATION"):
        pytest.skip("Requires reference FalkorDB")
    value = FalkorGraph("redis://127.0.0.1:16379", "test_v2_" + uuid.uuid4().hex).initialize()
    yield value
    value.delete()


def test_v2_qualified_assertions_roundtrip_without_positive_shortcuts(graph):
    values = [
        AssertionRecord(
            id=f"a{i}",
            subject_id="s",
            predicate_uri="urn:p",
            object_id="o",
            document_ids=["d"],
            evidence_refs=["e"],
            schema_version=2,
            qualifiers=AssertionQualifiers(polarity=polarity, modality="asserted"),
        )
        for i, polarity in enumerate(("negative", "unknown", "positive"))
    ]
    graph.apply(
        GraphMutation(
            operation_id="write",
            expected_revision=0,
            entities=[EntityRecord(id="s", label="S"), EntityRecord(id="o", label="O")],
            assertions=values,
        )
    )
    returned = graph.assertions_by_ids([a.id for a in values])
    assert {item["id"]: AssertionRecord.model_validate(item) for item in returned} == {
        a.id: a for a in values
    }
    assert graph._rows("MATCH ()-[r:RELATES]->() RETURN r.assertion_id") == [["a2"]]


def test_records_are_immutable_paged_filtered_and_replayable(graph):
    records = [
        semantic.SemanticRecord(
            id="r" + str(i),
            kind="memory" if i < 2 else "wiki",
            payload_json='{"text":"été"}',
            document_ids=["d"],
        )
        for i in range(3)
    ]
    mutation = GraphMutation(operation_id="records", expected_revision=0, records=records)
    marker = graph.apply(mutation)
    assert graph.apply(mutation) == marker
    assert graph.records_by_ids(["r0"]) == [records[0].model_dump()]
    page = graph.records_page(kinds=["memory"], limit=1)
    assert [r["id"] for r in page["items"]] == ["r0"] and not page["complete"]
    assert [
        r["id"]
        for r in graph.records_page(kinds=["memory"], cursor=page["next_cursor"], limit=1)["items"]
    ] == ["r1"]
    with pytest.raises(ConflictError):
        graph.apply(
            GraphMutation(operation_id="replace", expected_revision=1, records=[records[0]])
        )
    with pytest.raises(ConflictError):
        graph.records_page(kinds=["wiki"], cursor=page["next_cursor"], limit=1)
    with pytest.raises(ValidationFailure):
        graph.records_page(kinds=[], limit=1)


def test_record_purge_preconditions_are_atomic_and_record_only_changes_mark_revision(graph):
    record = semantic.SemanticRecord(id="r", kind="memory", payload_json='{"secret":"erase"}')
    graph.apply(GraphMutation(operation_id="record", expected_revision=0, records=[record]))
    with pytest.raises(ConflictError):
        graph.apply(
            GraphMutation(
                operation_id="badpurge",
                expected_revision=1,
                entities=[EntityRecord(id="leak", label="No")],
                purge_record_ids=["missing"],
            )
        )
    assert graph.head()["revision"] == 1 and graph.raw_entities() == []
    purge = GraphMutation(operation_id="purge", expected_revision=1, purge_record_ids=["r"])
    assert graph.apply(purge)["revision"] == 2
    assert graph.apply(purge)["revision"] == 2
    assert graph.records_by_ids(["r"]) == []


def test_adjacency_is_bounded_and_retains_negative_assertion_provenance(graph):
    value = AssertionRecord(
        id="a",
        subject_id="s",
        predicate_uri="urn:p",
        object_id="o",
        state="human_verified",
        document_ids=["d"],
        evidence_refs=["e"],
        schema_version=2,
        qualifiers=AssertionQualifiers(polarity="negative"),
    )
    graph.apply(
        GraphMutation(
            operation_id="adjacent",
            expected_revision=0,
            entities=[EntityRecord(id="s", label="S"), EntityRecord(id="o", label="O")],
            assertions=[value],
        )
    )
    assert [
        a["id"]
        for a in graph.adjacent_assertions(entity_ids=["o"], states=["human_verified"], limit=1)
    ] == ["a"]
    assert graph.adjacent_assertions(entity_ids=["o"], states=["candidate"], limit=1) == []
    with pytest.raises(ValidationFailure):
        graph.adjacent_assertions(entity_ids=["o"], states=["human_verified"], limit=201)
