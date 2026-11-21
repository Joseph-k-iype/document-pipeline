"""Real derived-knowledge security filtering on an isolated Elasticsearch index."""

import os
import uuid

import pytest


@pytest.mark.integration
def test_real_knowledge_projection_filters_all_dependencies_before_bm25_and_knn_and_seals():
    if not os.getenv("KDOCS_INTEGRATION"):
        pytest.skip("Requires isolated reference Elasticsearch on 19200")
    from elasticsearch import Elasticsearch

    from knowledge_docs.adapters.knowledge_elastic import KnowledgeProjectionIndex
    from knowledge_docs.errors import AdapterError

    client = Elasticsearch("http://127.0.0.1:19200", request_timeout=10, max_retries=0)
    name = "knowledge-test-" + uuid.uuid4().hex
    index = KnowledgeProjectionIndex("http://unused", name, dimensions=1536, client=client)

    def record(identity, **changes):
        return {
            "record_id": identity,
            "logical_id": identity,
            "version": 1,
            "kind": "wiki",
            "text": "Acme research",
            "tenant_id": "t",
            "owner_id": "alice",
            "audience": ["*"],
            "source_document_ids": ["d1", "d2"],
            "release_id": "release",
        } | changes

    vector = [1.0] + [0.0] * 1535
    try:
        assert not index.exists()
        assert index.initialize() is index
        assert index.exists()
        # Initialization verifies this projection kind rather than accepting a
        # source chunk or ontology index with an incompatible mapping.
        index.initialize()
        records = [
            record("allowed"),
            record("partial", source_document_ids=["d1", "d3"]),
            record("private", owner_id="bob", audience=[], source_document_ids=["d1"]),
            record("other-tenant", tenant_id="other"),
            record("empty", source_document_ids=[], audience=["alice"]),
            record("memory", kind="memory", release_id=None),
        ]
        assert index.index_records(records, vectors=[vector] * len(records)) == {"indexed": 6}
        options = dict(
            tenant_id="t",
            actor_terms=["alice", "*"],
            authorized_document_ids=["d1", "d2"],
            kind="wiki",
            release_id="release",
        )
        lexical = index.search("Acme research", **options)
        assert {hit["record_id"] for hit in lexical["hits"]} == {"allowed", "empty"}
        assert lexical["complete"] and lexical["total"] == 2
        hybrid = index.search("Acme research", vector=vector, **options)
        assert {hit["record_id"] for hit in hybrid["hits"]} == {"allowed", "empty"}
        assert hybrid["mode"] == "hybrid_rrf" and hybrid["complete"] is False
        assert all("vector" not in hit for hit in hybrid["hits"])
        options["authorized_document_ids"] = ["d1"]
        assert [hit["record_id"] for hit in index.search("Acme", **options)["hits"]] == ["empty"]
        options["authorized_document_ids"] = []
        assert [
            hit["record_id"] for hit in index.search("Acme", vector=vector, **options)["hits"]
        ] == ["empty"]
        assert index.delete_ids(["private", "missing"]) == {"deleted": 1}
        index.seal()
        assert index.is_sealed()
        with pytest.raises(AdapterError):
            index.index_records([record("late")])
        with pytest.raises(Exception) as failure:
            client.index(index=name, id="bypass", document=record("bypass"))
        assert getattr(failure.value, "status_code", None) == 403
    finally:
        if index.exists():
            client.indices.delete(index=name)
        client.close()
