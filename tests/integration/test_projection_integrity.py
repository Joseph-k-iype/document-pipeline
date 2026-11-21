"""Local real Elasticsearch frozen-source proof; no provider calls."""

import os
import uuid

import pytest
from postgres_test_support import postgres_projection_engine

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("vector", [[0.123456789123, -0.987654321765, 0.25], [0.1, 0.2, 0.3]])
def test_real_sealed_projection_float32_vectors_and_same_count_substitution(vector):
    if not os.getenv("KDOCS_INTEGRATION"):
        pytest.skip("Requires isolated reference Elasticsearch")
    from knowledge_docs.adapters.elastic import ElasticSearch
    from knowledge_docs.configuration import read_env
    from knowledge_docs.errors import ValidationFailure
    from knowledge_docs.runtime.projections import ProjectionAccumulator, verify_projection

    url = read_env(".env").get("ELASTICSEARCH_URL")
    if not url:
        pytest.skip("ELASTICSEARCH_URL must be configured in .env")
    adapter = ElasticSearch(url, "test-projection-integrity-" + uuid.uuid4().hex, dimensions=3)
    adapter.initialize()
    try:
        rows = [
            {
                "chunk_id": f"chunk-{index:04}",
                "document_id": "doc",
                "tenant_id": "synthetic-test",
                "text": "frozen original",
                "context_prefix": "context",
                "acl_terms": ["alice"],
                "evidence_refs": [f"evidence-{index:04}"],
                "kind": "paragraph",
                "ontology_version": "v1",
                "section_path": ["Policy"],
                "vector": vector,
                "graph_name": "synthetic-graph-v1",
                "graph_revision": 7,
                "release_id": "synthetic-release-v1",
                "corpus_id": "synthetic-product",
                "assertion_ids": [f"assertion-{index:04}"],
                "entity_ids": ["subject", "object"],
            }
            for index in range(1001)
        ]
        with ProjectionAccumulator(dimensions=3, engine=postgres_projection_engine()) as expected:
            for start in range(0, len(rows), 500):
                batch = rows[start : start + 500]
                expected.add_rows(batch)
                adapter.index_chunks(batch, refresh=False)
            proof = expected.finish()
        adapter.seal()
        assert verify_projection(adapter, proof, page_size=100) == proof
        adapter.client.indices.put_settings(
            index=adapter.index, settings={"index.blocks.write": False}
        )
        adapter.index_chunks(
            [{**rows[-1], "assertion_ids": ["same-count-substituted-relationship"]}]
        )
        adapter.seal()
        assert adapter.count() == proof["count"]
        with pytest.raises(ValidationFailure):
            verify_projection(adapter, proof, page_size=100)
    finally:
        adapter.delete()
        adapter.client.close()


def test_real_vector_source_profile_rejects_lossy_existing_index():
    if not os.getenv("KDOCS_INTEGRATION"):
        pytest.skip("Requires isolated reference Elasticsearch")
    from knowledge_docs.adapters.elastic import ElasticSearch
    from knowledge_docs.configuration import read_env
    from knowledge_docs.errors import ValidationFailure

    url = read_env(".env").get("ELASTICSEARCH_URL")
    if not url:
        pytest.skip("ELASTICSEARCH_URL must be configured in .env")
    adapter = ElasticSearch(url, "test-vector-profile-" + uuid.uuid4().hex, dimensions=3)
    adapter.client.indices.create(
        index=adapter.index,
        mappings={"properties": {"vector": {"type": "dense_vector", "dims": 3}}},
        settings={"index.mapping.exclude_source_vectors": True},
    )
    try:
        with pytest.raises(ValidationFailure, match="new concrete index"):
            adapter.initialize()
        assert adapter.exists()
    finally:
        adapter.delete()
        adapter.client.close()
