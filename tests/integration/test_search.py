import os
import uuid

import pytest

pytestmark = pytest.mark.integration


@pytest.fixture
def search():
    if not os.environ.get("KDOCS_INTEGRATION"):
        pytest.skip("Requires local Elasticsearch")
    from knowledge_docs.adapters.elastic import ElasticSearch

    adapter = ElasticSearch("http://127.0.0.1:19200", "test_" + uuid.uuid4().hex, dimensions=3)
    adapter.initialize()
    yield adapter
    adapter.delete()


def test_hybrid_search_prefilters_both_branches_and_reports_facets(search):
    search.index_chunks(
        [
            {
                "chunk_id": "a",
                "document_id": "public",
                "tenant_id": "t",
                "text": "supplier contract payment",
                "acl_terms": ["alice"],
                "vector": [1.0, 0.0, 0.0],
                "graph_name": "graph-v1",
                "graph_revision": 3,
                "release_id": "release-v1",
                "corpus_id": "default",
                "assertion_ids": ["relation-a"],
                "entity_ids": ["subject-a", "object-a"],
            },
            {
                "chunk_id": "b",
                "document_id": "secret",
                "tenant_id": "t",
                "text": "secret supplier contract",
                "acl_terms": ["bob"],
                "vector": [1.0, 0.0, 0.0],
            },
            {
                "chunk_id": "c",
                "document_id": "other",
                "tenant_id": "other",
                "text": "supplier contract",
                "acl_terms": ["alice"],
                "vector": [1.0, 0.0, 0.0],
            },
        ]
    )
    filters = {
        "bool": {"filter": [{"term": {"tenant_id": "t"}}, {"terms": {"acl_terms": ["alice"]}}]}
    }
    result = search.search("supplier contract", filters=filters, vector=[1.0, 0.0, 0.0])
    assert [h["chunk_id"] for h in result["hits"]] == ["a"]
    assert result["total"] == 1
    assert result["facets"]["documents"]["value"] == 1
    assert result["hits"][0]["highlights"]
    lexical = search.search("supplier contract", filters=filters)["hits"][0]
    vector_only = search.search("unmatchedlexicalterm", filters=filters, vector=[1.0, 0.0, 0.0])
    assert vector_only["total"] == 0
    nearest = vector_only["hits"][0]
    for field in [
        "graph_name",
        "graph_revision",
        "release_id",
        "corpus_id",
        "assertion_ids",
        "entity_ids",
    ]:
        assert lexical[field] == nearest[field] == result["hits"][0][field]
    assert nearest["assertion_ids"] == ["relation-a"]
    assert "vector" not in nearest


def test_bad_vector_rejected_before_any_bulk_write(search):
    from knowledge_docs.errors import ValidationFailure

    with pytest.raises(ValidationFailure):
        search.index_chunks(
            [
                {
                    "chunk_id": "bad",
                    "document_id": "d",
                    "tenant_id": "t",
                    "text": "x",
                    "acl_terms": ["*"],
                    "vector": [1.0],
                }
            ]
        )
    assert search.count() == 0
