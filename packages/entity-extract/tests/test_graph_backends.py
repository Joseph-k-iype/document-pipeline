import os
from uuid import uuid4

import pytest
from test_client import Provider


@pytest.mark.integration
@pytest.mark.parametrize("backend", ["falkordb", "neo4j"])
def test_real_graph_conformance(backend):
    if os.environ.get("ENTITY_EXTRACT_INTEGRATION") != "1":
        pytest.skip("Explicit graph integration opt-in required")
    from entity_extract import ExtractionClient
    from entity_extract.errors import ConflictError
    from entity_extract.semantic import GraphMutation

    name = "entity_test_" + uuid4().hex
    if backend == "falkordb":
        from entity_extract.graphs.falkor import FalkorGraph

        graph = FalkorGraph(
            os.environ.get("ENTITY_FALKOR_URL", "redis://127.0.0.1:16379"), name
        ).initialize()
    else:
        from entity_extract.graphs.neo4j import Neo4jGraph

        graph = Neo4jGraph(
            os.environ.get("ENTITY_NEO4J_URL", "bolt://127.0.0.1:17687"), name
        ).initialize()
    try:
        client = ExtractionClient({"strategy": "llm_joint"}, provider=Provider(), graph=graph)
        extracted = client.extract("Alice works at Acme.")
        first = client.write(extracted)
        assert len(first.receipts) == 1
        assert client.write(extracted).receipts == first.receipts
        assert graph.assertions_by_ids([extracted.assertions[0].id])[0]["state"] == "candidate"
        with pytest.raises(ConflictError):
            graph.apply(
                GraphMutation(operation_id=first.receipts[0]["operation_id"], expected_revision=0)
            )
        assert graph.head()["revision"] == 1
    finally:
        if backend == "falkordb":
            graph.graph.delete()
        else:
            graph._read("MATCH (n {namespace:$namespace}) DETACH DELETE n", {"namespace": name})
            graph.driver.close()


@pytest.mark.integration
@pytest.mark.parametrize("backend", ["falkordb", "neo4j"])
def test_real_graph_identical_claim_from_distinct_extractions(backend):
    if os.environ.get("ENTITY_EXTRACT_INTEGRATION") != "1":
        pytest.skip("Explicit graph integration opt-in required")
    from chunk_embed.provenance import ExecutionContext
    from entity_extract import ExtractionClient
    from entity_extract.graphs import connect

    name = "entity_reuse_" + uuid4().hex
    url = (
        os.environ.get("ENTITY_FALKOR_URL", "redis://127.0.0.1:16379")
        if backend == "falkordb"
        else os.environ.get("ENTITY_NEO4J_URL", "bolt://127.0.0.1:17687")
    )
    g = connect(url, name, backend=backend).initialize()
    try:
        c = ExtractionClient({"strategy": "llm_joint"}, provider=Provider(), graph=g)
        first, second = [
            c.extract("Alice works at Acme.", context=ExecutionContext(tenant_id="t", actor_id=a))
            for a in ("alice", "bob")
        ]
        assert first.id != second.id and first.assertions == second.assertions
        c.write(first)
        assert c.write(second).receipts[0]["revision"] == 2
        assert len(g.assertions_by_ids([first.assertions[0].id])) == 1
    finally:
        if backend == "falkordb":
            g.graph.delete()
        else:
            g._read("MATCH (n {namespace:$namespace}) DETACH DELETE n", {"namespace": name})
            g.driver.close()


@pytest.mark.integration
@pytest.mark.parametrize("backend", ["falkordb", "neo4j"])
def test_real_graph_recovers_unknown_ack_from_authoritative_receipt(backend):
    if os.environ.get("ENTITY_EXTRACT_INTEGRATION") != "1":
        pytest.skip("Explicit graph integration opt-in required")
    from entity_extract import ExtractionClient
    from entity_extract.graphs import connect

    name = "entity_ack_" + uuid4().hex
    url = (
        os.environ.get("ENTITY_FALKOR_URL", "redis://127.0.0.1:16379")
        if backend == "falkordb"
        else os.environ.get("ENTITY_NEO4J_URL", "bolt://127.0.0.1:17687")
    )
    g = connect(url, name, backend=backend).initialize()
    original = g.apply

    def lost_ack(mutation):
        original(mutation)
        raise OSError("Injected lost acknowledgement")

    try:
        c = ExtractionClient({"strategy": "llm_joint"}, provider=Provider(), graph=g)
        r = c.extract("Alice works at Acme.")
        g.apply = lost_ack
        with pytest.raises(OSError) as failure:
            c.write(r)
        assert any(
            v.record_type == "_kg_delta" and v.state == "unknown"
            for v in failure.value.metadata.records
        )
        g.apply = original
        assert c.write(r).receipts[0]["revision"] == 1
        assert g.head()["revision"] == 1
    finally:
        if backend == "falkordb":
            g.graph.delete()
        else:
            g._read("MATCH (n {namespace:$namespace}) DETACH DELETE n", {"namespace": name})
            g.driver.close()
