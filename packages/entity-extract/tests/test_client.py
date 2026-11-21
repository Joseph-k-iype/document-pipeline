import json
from types import SimpleNamespace

import pytest


def output(payload):
    block = payload["blocks"][0]
    text = block["text"]
    start = block.get("start", 0)

    def span(a, b):
        return dict(block_id=block["block_id"], start=start + a, end=start + b, quote=text[a:b])

    return dict(
        entities=[
            dict(
                local_id="a",
                label="Alice",
                class_uri="urn:knowledge-docs:open:class:person",
                evidence=[span(0, 5)],
            ),
            dict(
                local_id="b",
                label="Acme",
                class_uri="urn:knowledge-docs:open:class:organization",
                evidence=[span(15, 19)],
            ),
        ],
        assertions=[
            dict(
                subject="a",
                predicate_uri="urn:knowledge-docs:open:property:works-at",
                object="b",
                literal=None,
                evidence=[span(0, 19)],
            )
        ],
    )


class Provider:
    capabilities = {"provider": "test", "model": "test-model", "remote": False}

    def __init__(self):
        self.stages = []

    async def complete_json(self, system, user, schema, *, context):
        p = json.loads(user)
        stage = p["stage"]
        self.stages.append(stage)
        if stage in {"extract", "entities", "relations", "repair", "reconcile"}:
            result = output(p)
            if stage == "entities":
                result["assertions"] = []
        elif stage == "verify":
            result = {
                "assessments": [
                    {"assertion_id": a["id"], "verdict": "supported"} for a in p["assertions"]
                ]
            }
        elif stage == "critique":
            result = {"actions": []}
        else:
            result = {"actions": []}
        return SimpleNamespace(content=result, model="test-model", usage={})


def test_joint_exact_grounding_metadata():
    from entity_extract import ExtractionClient

    p = Provider()
    result = ExtractionClient({"strategy": "llm_joint"}, provider=p).extract("Alice works at Acme.")
    assert len(result.assertions) == 1
    assert result.mentions[0].entity_id in {e.id for e in result.entities}
    assert result.assertions[0].state == "candidate"
    assert result.state == "complete"
    assert {
        "kg_run",
        "graph_node",
        "graph_edge",
        "run_item",
        "external_service_call",
        "source_record",
    } <= {r.record_type for r in result.metadata.records}
    assert p.stages == ["extract"]


def test_deep_has_real_stages_and_budget_admission():
    from entity_extract import ExtractionClient
    from entity_extract.errors import ResourceLimitError

    p = Provider()
    client = ExtractionClient(provider=p)
    r = client.extract("Alice works at Acme.")
    assert {"entities", "relations", "verify", "critique"} <= set(p.stages)
    assert r.assessments[0].verdict == "supported"
    p = Provider()
    with pytest.raises(ResourceLimitError):
        ExtractionClient({"max_calls": 1}, provider=p).extract("Alice works at Acme.")
    assert not p.stages


def test_bad_evidence_denied():
    from entity_extract import ExtractionClient
    from entity_extract.errors import ValidationFailure

    with pytest.raises(ValidationFailure):
        ExtractionClient({"strategy": "llm_joint"}, provider=Provider()).extract(
            "xxxxx works at Acme."
        )


@pytest.mark.asyncio
async def test_batch_and_remote_permission():
    from entity_extract import ExtractionClient
    from entity_extract.errors import SecurityPolicyError

    p = Provider()
    p.capabilities = {**p.capabilities, "remote": True}
    with pytest.raises(SecurityPolicyError):
        await ExtractionClient(provider=p).aextract("Alice works at Acme.")
    p = Provider()
    c = ExtractionClient({"strategy": "llm_joint"}, provider=p)
    rows = [r async for r in c.aiter_extract(["Alice works at Acme.", "wrong"])]
    assert rows[0].result.state == "complete"
    assert rows[1].error.code == "validation_failed"


def test_governed_operation_snapshots_context_and_source():
    from chunk_embed.documents import ChunkDocument
    from chunk_embed.provenance import ExecutionContext
    from entity_extract import ExtractionClient

    c = ExtractionClient({"strategy": "llm_joint"}, provider=Provider())
    source = ChunkDocument.from_text("Alice works at Acme.")
    operation = c.operation(source, context=ExecutionContext(tenant_id="t"))
    source.blocks.clear()
    assert len(operation.execute().assertions) == 1


def test_sync_batch_consumes_sources_incrementally():
    from entity_extract import ExtractionClient

    def sources():
        yield "Alice works at Acme."
        raise AssertionError("Second input consumed too early")

    rows = ExtractionClient({"strategy": "llm_joint"}, provider=Provider()).iter_extract(sources())
    assert next(rows).result.state == "complete"
