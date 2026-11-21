"""Derived knowledge projections authorize dependencies before either retrieval branch."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from knowledge_docs.errors import AdapterError, ValidationFailure


def row(record_id="r", **changes):
    return (
        dict(
            record_id=record_id,
            logical_id="topic",
            version=1,
            kind="wiki",
            text="Acme research",
            tenant_id="t",
            owner_id="alice",
            audience=["*"],
            source_document_ids=["d1", "d2"],
            release_id="release",
        )
        | changes
    )


def adapter(client, dimensions=3):
    from knowledge_docs.adapters.knowledge_elastic import KnowledgeProjectionIndex

    return KnowledgeProjectionIndex(
        "http://unused", "knowledge-test", dimensions=dimensions, client=client
    )


def test_both_retrieval_branches_require_every_current_source_and_visibility_term():
    calls = []
    source = row()

    def search(**options):
        calls.append(options)
        return {
            "hits": {
                "hits": [{"_id": "r", "_source": deepcopy(source), "_score": 2}],
                "total": {"value": 1, "relation": "eq"},
            }
        }

    result = adapter(SimpleNamespace(search=search)).search(
        "Acme",
        tenant_id="t",
        actor_terms=["alice", "*"],
        authorized_document_ids=["d1", "d2"],
        kind="wiki",
        release_id="release",
        vector=[3, 0, 0],
        limit=10,
    )
    lexical = calls[0]["query"]["bool"]["filter"]
    vector = calls[1]["knn"]["filter"]
    assert lexical == vector
    assert {"term": {"tenant_id": "t"}} in lexical
    assert {"term": {"release_id": "release"}} in lexical
    dependencies = next(
        part["bool"]
        for part in lexical
        if "bool" in part
        and any("terms_set" in choice for choice in part["bool"].get("should", []))
    )
    constraint = next(
        part["terms_set"]["source_document_ids"]
        for part in dependencies["should"]
        if "terms_set" in part
    )
    assert constraint["terms"] == ["d1", "d2"]
    assert (
        constraint["minimum_should_match_script"]["source"] == "doc['source_document_ids'].size()"
    )
    assert dependencies["minimum_should_match"] == 1
    assert calls[1]["knn"]["query_vector"] == [1.0, 0.0, 0.0]
    assert result["hits"][0]["record_id"] == "r"
    assert result["mode"] == "hybrid_rrf" and result["complete"] is False
    assert "confidence" not in result["hits"][0]


def test_lexical_ranking_stable_ties_and_completeness_describe_actual_returned_candidates():
    def search(**options):
        return {
            "hits": {
                "hits": [{"_id": key, "_source": row(key), "_score": 2} for key in ("b", "a")],
                "total": {"value": 2, "relation": "eq"},
            }
        }

    index = adapter(SimpleNamespace(search=search))
    options = dict(
        tenant_id="t", actor_terms=["alice"], authorized_document_ids=["d1", "d2"], kind="wiki"
    )
    result = index.search("Acme", **options)
    assert [hit["record_id"] for hit in result["hits"]] == ["a", "b"]
    assert result["mode"] == "bm25" and result["complete"] is True
    truncated = index.search("Acme", limit=1, **options)
    assert len(truncated["hits"]) == 1 and truncated["complete"] is False


@pytest.mark.parametrize("bad", [[float("nan"), 1, 2], [0, 0, 0], [True, 1, 2], [1, 2]])
def test_invalid_index_vectors_never_write_a_bulk_prefix(bad):
    writes = []
    index = adapter(SimpleNamespace(bulk=lambda **options: writes.append(options)))
    with pytest.raises(ValidationFailure):
        index.index_records([row("a"), row("b")], vectors=[[1, 0, 0], bad])
    assert writes == []


def test_projection_bulk_failures_are_explicit_and_vectors_are_normalized():
    writes = []

    def bulk(**options):
        writes.append(options)
        return {"errors": True, "items": [{"index": {"_id": "r", "status": 429}}]}

    with pytest.raises(AdapterError):
        adapter(SimpleNamespace(bulk=bulk)).index_records([row()], vectors=[[3, 0, 0]])
    assert writes[0]["operations"][1]["vector"] == [1.0, 0.0, 0.0]


def test_oversized_or_unauthorized_search_is_rejected_before_retrieval():
    reads = []
    index = adapter(SimpleNamespace(search=lambda **options: reads.append(options)))
    for options in [
        dict(actor_terms=[]),
        dict(authorized_document_ids=[str(i) for i in range(20001)]),
        dict(limit=101),
        dict(vector=[float("inf"), 0, 1]),
    ]:
        base = dict(
            tenant_id="t", actor_terms=["alice"], authorized_document_ids=["d1"], kind="wiki"
        )
        base.update(options)
        with pytest.raises(ValidationFailure):
            index.search("Acme", **base)
    assert reads == []


def test_backend_returning_ineligible_dependency_fails_closed():
    result = {
        "hits": {"hits": [{"_id": "r", "_source": row()}], "total": {"value": 1, "relation": "eq"}}
    }
    with pytest.raises(AdapterError):
        adapter(SimpleNamespace(search=lambda **options: result)).search(
            "Acme",
            tenant_id="t",
            actor_terms=["alice"],
            authorized_document_ids=["d1"],
            kind="wiki",
        )


def test_seal_checks_write_block_acknowledgement_and_readback():
    settings = []
    client = SimpleNamespace(
        indices=SimpleNamespace(
            refresh=lambda **options: None,
            put_settings=lambda **options: settings.append(options) or {"acknowledged": True},
            get_settings=lambda **options: {
                "knowledge-test": {"settings": {"index.blocks.write": "false"}}
            },
        )
    )
    with pytest.raises(AdapterError):
        adapter(client).seal()
    assert settings[0]["settings"] == {"index.blocks.write": True}


def test_initialize_rejects_existing_index_with_unindexed_or_noncosine_vector():
    index = adapter(SimpleNamespace())
    mapping = index._mapping()
    mapping["properties"]["vector"]["index"] = False
    index.client = SimpleNamespace(
        indices=SimpleNamespace(
            exists=lambda **options: True,
            get_mapping=lambda **options: {"knowledge-test": {"mappings": mapping}},
        )
    )
    with pytest.raises(ValidationFailure):
        index.initialize()


def test_embedding_payload_counts_toward_the_per_record_byte_limit_before_any_write():
    writes = []
    item = row() | {"text": "a" * 190000}
    index = adapter(
        SimpleNamespace(
            bulk=lambda **options: writes.append(options) or {"items": [{"index": {"status": 200}}]}
        ),
        dimensions=4096,
    )
    with pytest.raises(ValidationFailure):
        index.index_records([item], vectors=[list(range(1, 4097))])
    assert writes == []
