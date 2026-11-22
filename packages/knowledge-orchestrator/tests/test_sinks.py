from types import SimpleNamespace

import pytest
from chunk_embed.provenance import ExecutionContext
from knowledge_orchestrator.sinks import GraphStagingSink, MemoryStagingSink


class Context:
    def __init__(self, tenant="tenant"):
        self.tenant_id, self.run_id = tenant, "run"
        self.sdk_context = ExecutionContext(tenant_id=tenant, run_id=self.run_id)

    def authorize(self, action, target):
        return True


class EmptyProvider:
    capabilities = {"provider": "offline", "model": "empty-model", "remote": False}

    async def complete_json(self, *args, **kwargs):
        return SimpleNamespace(
            content={"entities": [], "assertions": []}, model="empty-model", usage={}
        )


async def chunked(registry, context):
    parsed = (
        await registry.get("parse").execute({"source": b"Alice works at Acme."}, context, {})
    )["result"]
    return (await registry.get("chunk").execute({"parsed": parsed}, context, {}))["result"]


@pytest.mark.asyncio
async def test_memory_staging_is_idempotent_and_tenant_scoped():
    sink, context = MemoryStagingSink(), Context()
    receipt = await sink.write({"extract.result": {"id": "candidate"}}, context, "key")
    assert receipt == await sink.write({"extract.result": {"id": "candidate"}}, context, "key")
    assert receipt == await sink.reconcile(context, "key")
    assert await sink.reconcile(Context("other"), "key") is None
    with pytest.raises(ValueError, match="different"):
        await sink.write({"extract.result": {"id": "different"}}, context, "key")
    assert receipt["durability"] == "memory"


@pytest.mark.asyncio
async def test_graph_stages_candidates_and_reconciles_actual_markers():
    from entity_extract import ExtractionClient
    from entity_extract.graphs.memory import MemoryGraph
    from knowledge_orchestrator.adapters import builtin_registry

    context, graph = Context(), MemoryGraph("candidate-only")
    client = ExtractionClient({"strategy": "llm_joint"}, provider=EmptyProvider())
    registry = builtin_registry(extraction=client)
    result = (
        await registry.get("extract").execute(
            {"chunked": await chunked(registry, context)}, context, {}
        )
    )["result"]
    sink = GraphStagingSink(client=client, graph=graph, namespace="candidate")
    outputs = {"extract.result": result.model_dump(mode="json")}
    receipt = await sink.write(outputs, context, "key")
    assert receipt["state"] == "candidate"
    assert receipt["namespace"] == "candidate"
    assert receipt == await sink.write(outputs, context, "key")
    assert receipt["plan_id"] == (await sink.reconcile(context, "key"))["plan_id"]
    assert await sink.reconcile(context, "unknown") is None


@pytest.mark.asyncio
async def test_staging_requires_authorization():
    context = Context()
    context.authorize = lambda action, target: False
    with pytest.raises(PermissionError):
        await MemoryStagingSink().write({"value": 1}, context, "key")


class GroundedProvider:
    capabilities = {"provider": "offline", "model": "grounded-model", "remote": False}

    async def complete_json(self, system, user, schema, *, context):
        import json

        block = json.loads(user)["blocks"][0]
        text = block["text"]

        def span(start, end):
            return {
                "block_id": block["block_id"],
                "start": block.get("start", 0) + start,
                "end": block.get("start", 0) + end,
                "quote": text[start:end],
            }

        return SimpleNamespace(
            content={
                "entities": [
                    {
                        "local_id": "a",
                        "label": "Alice",
                        "class_uri": "urn:knowledge-docs:open:class:person",
                        "evidence": [span(0, 5)],
                    },
                    {
                        "local_id": "b",
                        "label": "Acme",
                        "class_uri": "urn:knowledge-docs:open:class:company",
                        "evidence": [span(15, 19)],
                    },
                ],
                "assertions": [
                    {
                        "subject": "a",
                        "predicate_uri": "urn:knowledge-docs:open:property:works-at",
                        "object": "b",
                        "evidence": [span(0, 19)],
                    }
                ],
            },
            model="grounded-model",
            usage={},
        )


@pytest.mark.asyncio
async def test_graph_reconciles_committed_candidate_after_lost_acknowledgement():
    from entity_extract import ExtractionClient
    from entity_extract.graphs.memory import MemoryGraph
    from knowledge_orchestrator.adapters import builtin_registry

    class LostAckGraph(MemoryGraph):
        def apply(self, mutation, **kwargs):
            super().apply(mutation, **kwargs)
            raise RuntimeError("acknowledgement lost")

    client = ExtractionClient({"strategy": "llm_joint"}, provider=GroundedProvider())
    graph, context, bindings = LostAckGraph("candidate-recovery"), Context(), {}
    registry = builtin_registry(extraction=client)
    result = (
        await registry.get("extract").execute(
            {"chunked": await chunked(registry, context)}, context, {}
        )
    )["result"]
    assert len(result.assertions) == 1
    sink = GraphStagingSink(client=client, graph=graph, namespace="candidate", bindings=bindings)
    with pytest.raises(RuntimeError, match="acknowledgement lost"):
        await sink.write({"extract.result": result.model_dump(mode="json")}, context, "key")
    # Another sink instance can recover from host-retained binding and actual markers.
    recovered = GraphStagingSink(
        client=client, graph=graph, namespace="candidate", bindings=bindings
    )
    receipt = await recovered.reconcile(context, "key")
    assert len(receipt["receipts"]) == 1
    assert graph.assertions_by_ids([result.assertions[0].id])[0]["state"] == "candidate"
    assert graph.head()["revision"] == 1
    await recovered.write({"extract.result": result.model_dump(mode="json")}, context, "key")
    assert graph.head()["revision"] == 1
