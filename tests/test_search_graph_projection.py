"""Fulltext and vector search carry the identical per-chunk graph identity."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from knowledge_docs.adapters.elastic import ElasticSearch
from knowledge_docs.errors import ValidationFailure


def graph_row():
    return {
        "chunk_id": "chunk",
        "document_id": "document",
        "tenant_id": "tenant",
        "text": "searchable relation quote",
        "acl_terms": ["alice"],
        "graph_name": "graph",
        "graph_revision": 3,
        "release_id": "release",
        "corpus_id": "default",
        "assertion_ids": ["assertion"],
        "entity_ids": ["subject", "object"],
        "vector": [0.1, 0.2, 0.3],
    }


def adapter(client):
    search = ElasticSearch.__new__(ElasticSearch)
    search.index, search.dimensions, search.client = "index", 3, client
    return search


def test_explicit_graph_mapping_keeps_bm25_and_indexed_dense_vectors():
    created = []
    search = adapter(
        SimpleNamespace(
            indices=SimpleNamespace(exists=lambda **k: False, create=lambda **k: created.append(k))
        )
    )
    search.initialize()
    mapping = created[0]["mappings"]["properties"]
    for field in ["graph_name", "release_id", "corpus_id", "assertion_ids", "entity_ids"]:
        assert mapping[field] == {"type": "keyword"}
    assert mapping["graph_revision"] == {"type": "long"}
    assert mapping["text"] == {"type": "text"}
    assert mapping["vector"]["type"] == "dense_vector"
    assert mapping["vector"]["index"] is True
    assert mapping["vector"]["dims"] == 3


def test_both_search_branches_return_chunk_graph_links_with_authorization_prefilters():
    calls = []
    source = graph_row()

    def query(**options):
        calls.append(options)
        hits = [] if "query" in options else [{"_id": "chunk", "_source": deepcopy(source)}]
        return {"hits": {"hits": hits, "total": {"value": 0}}}

    search = adapter(SimpleNamespace(search=query))
    filters = {
        "bool": {"filter": [{"term": {"tenant_id": "tenant"}}, {"terms": {"acl_terms": ["alice"]}}]}
    }
    found = search.search("relation", filters=filters, vector=source["vector"])["hits"][0]
    assert found["assertion_ids"] == ["assertion"]
    assert found["entity_ids"] == ["subject", "object"]
    assert found["graph_revision"] == 3
    assert "vector" not in found
    assert calls[0]["query"]["bool"]["filter"] == [filters]
    assert calls[1]["knn"]["filter"] == filters


def test_invalid_graph_reference_is_rejected_before_bulk_write():
    writes = []
    search = adapter(SimpleNamespace(bulk=lambda **k: writes.append(k)))
    source = graph_row() | {"graph_revision": True}
    with pytest.raises(ValidationFailure):
        search.index_chunks([source])
    assert writes == []


@pytest.mark.parametrize("sealed", [False, True])
def test_additive_mapping_upgrades_unfinished_indices_and_preserves_sealed_legacy(sealed):
    changes = []

    def settings(**options):
        if options.get("name") == "index.mapping.exclude_source_vectors":
            return {"index": {"settings": {"index.mapping.exclude_source_vectors": "false"}}}
        return {"index": {"settings": {"index": {"blocks": {"write": str(sealed).lower()}}}}}

    search = adapter(
        SimpleNamespace(
            indices=SimpleNamespace(
                exists=lambda **k: True,
                get_mapping=lambda **k: {
                    "index": {"mappings": {"properties": {"vector": {"dims": 3}}}}
                },
                get_settings=settings,
                put_mapping=lambda **k: changes.append(k),
            )
        )
    )
    search.initialize()
    assert bool(changes) is not sealed
    if changes:
        assert changes[0]["properties"]["graph_revision"] == {"type": "long"}
