"""Pinned ontology retrieval has explicit scope and native representation limits."""

import pytest

from knowledge_docs.errors import InputValidationError
from knowledge_docs.identity import digest
from knowledge_docs.ontology.models import ExtractionScope, OntologyBundle, OntologyTerm
from knowledge_docs.ontology.retrieval import (
    ContextBudget,
    LocalOntologyTermIndex,
    OntologyContextRetriever,
    TermCandidates,
)


def bundle(terms):
    return OntologyBundle(
        ontology_id="urn:ontology",
        version_id="v1",
        name="Test",
        syntax="turtle",
        content="",
        nquads="",
        blank_node_scope="test",
        terms=terms,
    )


def retrieve(ontology, query="", scope=None, budget=None, index=None):
    return OntologyContextRetriever(ontology, index=index).retrieve(
        ontology_version_id="v1",
        scope=scope or ExtractionScope(),
        query=query,
        budget=budget or ContextBudget(max_codepoints=20000, max_utf8_bytes=60000, max_terms=100),
    )


def test_multilingual_synonyms_beyond_prefix_and_distinct_same_label_iris():
    terms = [OntologyTerm(uri=f"urn:C{i:03}", label="Class", kind="class") for i in range(50)]
    terms += [
        OntologyTerm(uri="urn:z", label="Class", kind="class", labels=['"médecin"@fr']),
        OntologyTerm(uri="urn:zz", label="Class", kind="class", definitions=['"soins"@fr']),
    ]
    view = retrieve(bundle(terms), "médecin soins")
    assert set(view.retrieved_iris) == {"urn:z", "urn:zz"}
    assert view.retrieval_revision
    assert view.scope_digest == digest({"ontology_version_id": "v1", "scope": {"class_uris": None}})


def test_selected_scope_over_capacity_reports_omitted_without_expanding_scope():
    ontology = bundle(
        [
            OntologyTerm(uri="urn:A", label="A", kind="class", parents=["urn:B"]),
            OntologyTerm(uri="urn:B", label="B", kind="class"),
            OntologyTerm(uri="urn:C", label="C", kind="class"),
        ]
    )
    view = retrieve(
        ontology,
        "A",
        ExtractionScope(class_uris=["urn:A", "urn:C"]),
        ContextBudget(max_codepoints=20000, max_utf8_bytes=60000, max_terms=1),
    )
    assert view.retrieved_iris == ["urn:A"]
    assert {c.uri for c in view.omitted_candidates} == {"urn:C"}
    assert "urn:B" not in [t.uri for t in view.terms]
    assert "class_outside_scope" in {c.reason for c in view.unresolved_candidates}
    assert not view.complete


def test_zero_matching_classes_remains_unresolved_not_invalid():
    view = retrieve(bundle([OntologyTerm(uri="urn:A", label="A", kind="class")]), "unknown")
    assert view.retrieved_iris == []
    assert view.unresolved_candidates[0].reason == "no_class_retrieved"
    assert not view.complete


def test_property_endpoint_omissions_are_explicit_and_deterministic():
    ontology = bundle(
        [
            OntologyTerm(uri="urn:A", label="Alice", kind="class"),
            OntologyTerm(
                uri="urn:p",
                label="p",
                kind="object_property",
                domain=["urn:A"],
                range=["urn:B", "urn:missing"],
            ),
            OntologyTerm(uri="urn:B", label="B", kind="class"),
        ]
    )
    view = retrieve(
        ontology,
        "Alice",
        budget=ContextBudget(max_codepoints=20000, max_utf8_bytes=60000, max_terms=2),
    )
    assert view.retrieved_iris == ["urn:A", "urn:p"]
    assert [(c.uri, c.reason) for c in view.omitted_candidates] == [("urn:B", "term_budget")]
    assert ("urn:missing", "unknown_endpoint") in [
        (c.uri, c.reason) for c in view.unresolved_candidates
    ]
    assert view == retrieve(
        ontology,
        "Alice",
        budget=ContextBudget(max_codepoints=20000, max_utf8_bytes=60000, max_terms=2),
    )


def test_native_prompt_reservations_and_utf8_are_counted():
    ontology = bundle([OntologyTerm(uri="urn:A", label="été " * 100, kind="class")])
    view = retrieve(
        ontology,
        "été",
        budget=ContextBudget(
            max_codepoints=1000,
            max_utf8_bytes=1600,
            max_terms=2,
            source="é" * 500,
            schema="{}",
            prefix="P",
            response_reserve_codepoints=10,
            response_reserve_utf8_bytes=20,
        ),
    )
    assert view.retrieved_iris == []
    assert view.omitted_candidates[0].reason == "native_context_budget"
    assert view.source_codepoints == 500 and view.source_utf8_bytes == 1000
    assert view.used_utf8_bytes <= 1600


def test_retriever_rejects_stale_version_and_cross_scope_backend_hits():
    ontology = bundle(
        [
            OntologyTerm(uri="urn:A", label="A", kind="class"),
            OntologyTerm(uri="urn:B", label="B", kind="class"),
        ]
    )

    class BadIndex:
        revision = "bad-v1"

        def search(self, **kwargs):
            return TermCandidates(ontology_version_id="v1", iris=["urn:B"])

    view = retrieve(ontology, "B", ExtractionScope(class_uris=["urn:A"]), index=BadIndex())
    assert view.retrieved_iris == ["urn:A"]
    assert any(c.reason == "class_outside_scope" for c in view.unresolved_candidates)
    with pytest.raises(InputValidationError):
        OntologyContextRetriever(ontology).retrieve(
            ontology_version_id="stale", scope=ExtractionScope(), query="", budget=ContextBudget()
        )

    class StaleIndex(BadIndex):
        def search(self, **kwargs):
            return TermCandidates(ontology_version_id="old", iris=["urn:A"])

    with pytest.raises(InputValidationError):
        retrieve(ontology, "A", index=StaleIndex())


def test_elastic_filters_pinned_version_and_exact_scope_before_limiting():
    from knowledge_docs.adapters.ontology_elastic import ElasticOntologyTermIndex

    class Client:
        def search(self, **kwargs):
            self.request = kwargs
            return {
                "hits": {
                    "total": {"value": 1, "relation": "eq"},
                    "hits": [{"_source": {"uri": "urn:A", "ontology_version_id": "v1"}}],
                }
            }

    client = Client()
    index = ElasticOntologyTermIndex(client, "ontology-v1", revision="projection-sha")
    found = index.search(
        ontology_version_id="v1", scope=ExtractionScope(class_uris=["urn:A"]), query="A", limit=10
    )
    assert found.iris == ["urn:A"]
    filters = client.request["query"]["bool"]["filter"]
    assert {"term": {"ontology_version_id": "v1"}} in filters
    assert {"term": {"projection_revision": "projection-sha"}} in filters
    assert {"terms": {"scope_classes": ["urn:A"]}} in filters
    assert client.request["index"] == "ontology-v1"


def test_local_index_ranks_only_evidence_and_reports_candidate_truncation():
    ontology = bundle(
        [OntologyTerm(uri=f"urn:{i}", label="shared", kind="class") for i in range(20)]
    )
    found = LocalOntologyTermIndex(ontology).search(
        ontology_version_id="v1", scope=ExtractionScope(), query="shared", limit=2
    )
    assert found.iris == ["urn:0", "urn:1"]
    assert not found.complete and found.total == 20


def test_budget_serialization_round_trip_preserves_schema_accounting():
    value = ContextBudget(schema="schema text")
    assert ContextBudget.model_validate_json(value.model_dump_json()) == value
