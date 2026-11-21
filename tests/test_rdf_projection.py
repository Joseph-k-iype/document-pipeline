"""Release instance fragments never require a whole-graph entity materialization."""

import pytest

pytest.importorskip("pyoxigraph")

from knowledge_docs.errors import ConflictError, ValidationFailure
from knowledge_docs.runtime.artifacts import LocalArtifactStore
from knowledge_docs.runtime.rdf_projection import iter_instance_rdf_fragments


class Graph:
    name = "sealed-generation"

    def __init__(self):
        self.revision, self.lookups = 7, []

    def head(self):
        return {"revision": self.revision, "state": "sealed"}

    def entities_by_ids(self, ids):
        self.lookups.append(ids)
        return [{"id": id, "kind": "urn:Person"} for id in ids]


def assertion(index=0, **changes):
    return {
        "id": f"a-{index}",
        "subject_id": f"person-{index}",
        "predicate_uri": "urn:label",
        "literal": "été",
        "language": "fr",
        "state": "human_verified",
        **changes,
    }


def test_independent_fragments_keep_iris_graphs_literal_forms_and_bounded_lookups(tmp_path):
    import pyoxigraph as ox

    graph, store = Graph(), LocalArtifactStore(tmp_path)
    batches = [[assertion(index) for index in range(start, start + 200)] for start in (0, 200, 400)]
    refs = list(
        iter_instance_rdf_fragments(
            graph, batches, artifacts=store, tenant_id="test", expected_revision=7
        )
    )
    assert len(refs) == 3
    assert all(len(ids) <= 400 for ids in graph.lookups)
    data = [
        quad for ref in refs for quad in ox.parse(input=store.get(ref), format=ox.RdfFormat.N_QUADS)
    ]
    assert len(data) == 1200
    labels = [quad for quad in data if quad.predicate.value == "urn:label"]
    assert len(labels) == 600 and labels[0].object.language == "fr"
    assert labels[0].graph_name.value.startswith("urn:kdocs:assertion:")
    assert all(ref.content_type == "application/n-quads" for ref in refs)


def test_revision_change_between_fragments_rejects_complete_dataset(tmp_path):
    graph, store = Graph(), LocalArtifactStore(tmp_path)
    fragments = iter_instance_rdf_fragments(
        graph,
        [[assertion(0)], [assertion(1)]],
        artifacts=store,
        tenant_id="test",
        expected_revision=7,
    )
    next(fragments)
    graph.revision += 1
    with pytest.raises(ConflictError):
        next(fragments)


def test_unapproved_or_missing_endpoint_data_cannot_enter_instance_validation(tmp_path):
    graph, store = Graph(), LocalArtifactStore(tmp_path)
    with pytest.raises(ValidationFailure):
        list(
            iter_instance_rdf_fragments(
                graph,
                [[assertion(state="proposed")]],
                artifacts=store,
                tenant_id="test",
                expected_revision=7,
            )
        )
    graph.entities_by_ids = lambda ids: []
    with pytest.raises(ValidationFailure):
        list(
            iter_instance_rdf_fragments(
                graph, [[assertion()]], artifacts=store, tenant_id="test", expected_revision=7
            )
        )


@pytest.mark.parametrize(
    "qualifiers,positive",
    [
        ({"polarity": "negative", "modality": "asserted"}, False),
        ({"polarity": "unknown", "modality": "unknown"}, False),
        ({"polarity": "positive", "modality": "possible"}, False),
        ({"polarity": "positive", "modality": "asserted", "conditions": ["if paid"]}, False),
        ({"polarity": "positive", "modality": "asserted", "attribution": "Supplier"}, False),
        ({"polarity": "positive", "modality": "asserted"}, True),
    ],
)
def test_v2_rdf_reifies_qualified_meaning_and_only_asserts_safe_domain_facts(
    tmp_path, qualifiers, positive
):
    import json

    import pyoxigraph as ox

    graph, store = Graph(), LocalArtifactStore(tmp_path)
    value = assertion(
        schema_version=2,
        qualifiers={
            **qualifiers,
            "quantities": [{"value": "25", "unit": "INR", "supporting_refs": ["e"]}],
        },
        document_ids=["d"],
        evidence_refs=["e"],
        validity={"valid_time": {"start": "2026-01-01T00:00:00Z"}},
    )
    refs = list(
        iter_instance_rdf_fragments(
            graph, [[value]], artifacts=store, tenant_id="t", expected_revision=7
        )
    )
    quads = list(ox.parse(input=store.get(refs[0]), format=ox.RdfFormat.N_QUADS))
    assert len([q for q in quads if q.predicate.value == "urn:label"]) == int(positive)
    assert any(
        q.predicate.value == "http://www.w3.org/1999/02/22-rdf-syntax-ns#subject"
        and q.object.value == "urn:kdocs:entity:person-0"
        for q in quads
    )
    serialized = [q.object.value for q in quads if q.predicate.value == "urn:kdocs:assertionJSON"]
    assert len(serialized) == 1
    payload = json.loads(serialized[0])
    assert payload["qualifiers"]["polarity"] == qualifiers["polarity"]
    assert payload["qualifiers"]["quantities"][0]["unit"] == "INR"
    assert payload["validity"]["recorded_time"] is None
    assert payload["document_ids"] == ["d"] and payload["evidence_refs"] == ["e"]


def test_v2_rdf_with_missing_qualifiers_remains_unknown(tmp_path):
    import pyoxigraph as ox

    graph, store = Graph(), LocalArtifactStore(tmp_path)
    value = assertion(schema_version=2, document_ids=["d"], evidence_refs=["e"])
    ref = list(
        iter_instance_rdf_fragments(
            graph, [[value]], artifacts=store, tenant_id="t", expected_revision=7
        )
    )[0]
    quads = list(ox.parse(input=store.get(ref), format=ox.RdfFormat.N_QUADS))
    assert not any(q.predicate.value == "urn:label" for q in quads)
    assert any(
        q.predicate.value == "urn:kdocs:polarity" and q.object.value == "unknown" for q in quads
    )
