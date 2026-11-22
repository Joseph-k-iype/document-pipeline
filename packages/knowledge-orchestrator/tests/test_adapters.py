import json
from types import SimpleNamespace

import pytest
from chunk_embed.provenance import ExecutionContext
from knowledge_orchestrator.adapters import builtin_registry, default_workflow
from knowledge_orchestrator.contracts import Evaluation, GateResult, ProductSpec


class Context:
    def __init__(self, tenant="tenant"):
        self.run_id = "orchestration-run"
        self.tenant_id = tenant
        self.attempt_id = "attempt"
        self.sdk_context = ExecutionContext(
            tenant_id=tenant, run_id=self.run_id, attempt_id=self.attempt_id
        )
        self.captures = []

    async def capture(self, kind, payload, **metadata):
        self.captures.append((kind, payload, metadata))

    def authorize(self, action, target):
        return True


async def chunked(registry=None, context=None):
    registry, context = registry or builtin_registry(), context or Context()
    parsed = (
        await registry.get("parse").execute({"source": b"Alice works at Acme."}, context, {})
    )["result"]
    return (
        await registry.get("chunk").execute({"parsed": parsed.model_dump(mode="json")}, context, {})
    )["result"]


@pytest.mark.asyncio
async def test_native_workflow_preserves_source_through_json_resume_and_is_provisional():
    registry, context = builtin_registry(), Context()
    registry.validate(default_workflow())
    result = await chunked(registry, context)
    assert result.source_document.blocks[0].text == "Alice works at Acme."
    decoded = json.loads(result.model_dump_json())
    assert decoded["source_document"]["source"]["sha256"]
    evaluated = await registry.get("evaluate").execute({"chunked": decoded}, context, {})
    assert evaluated["evaluation"].eligible
    assert not evaluated["evaluation"].satisfies(ProductSpec(id="both"))
    assert {"parse.accepted", "chunk.accepted"} <= {
        event.event_type for event in result.provenance.events
    }


def test_optional_services_require_explicit_injection():
    with pytest.raises(ValueError, match="not registered"):
        builtin_registry().validate(default_workflow(include_extraction=True))


def test_governed_parser_rejects_unobservable_subprocess_bridges_before_execution():
    from document_parser import ParserClient
    from document_parser.adapters.bridge import ParserBridge
    from document_parser.registry import ParserRegistry

    registry = ParserRegistry()
    bridge = ParserBridge("docling", "http://localhost:8000", version="pinned")
    bridge.supports_attempt_observer = False
    registry.register(bridge)
    with pytest.raises(ValueError, match="governed parser"):
        builtin_registry(parser=ParserClient(registry=registry))
    # Explicit native routes do not admit an otherwise registered bridge.
    builtin_registry(parser=ParserClient({"engine": "native_text"}, registry=registry))


class EmptyProvider:
    capabilities = {"provider": "offline", "model": "empty-model", "remote": False}

    async def complete_json(self, system, user, schema, *, context):
        return SimpleNamespace(
            content={"entities": [], "assertions": []}, model="empty-model", usage={}
        )


@pytest.mark.asyncio
async def test_offline_extraction_restores_source_and_does_not_claim_quality():
    from entity_extract import ExtractionClient

    client = ExtractionClient({"strategy": "llm_joint"}, provider=EmptyProvider())
    registry, context = builtin_registry(extraction=client), Context()
    result = await chunked(registry, context)
    extracted = await registry.get("extract").execute(
        {"chunked": json.loads(result.model_dump_json())}, context, {"max_calls": 2}
    )
    assert extracted["result"].state == "complete"
    assert extracted["result"].document.blocks[0].text == "Alice works at Acme."
    assert extracted["result"].provenance.context.run_id == context.run_id
    assert client.config.max_calls != 2


def test_provider_identity_changes_plugin_fingerprint():
    from entity_extract import ExtractionClient

    first = builtin_registry(extraction=ExtractionClient(provider=EmptyProvider()))
    other = EmptyProvider()
    other.capabilities = {**other.capabilities, "model": "other-model"}
    second = builtin_registry(extraction=ExtractionClient(provider=other))
    assert first.get("extract").fingerprint != second.get("extract").fingerprint


@pytest.mark.asyncio
async def test_generic_evaluator_preserves_benchmark_evidence():
    expected = Evaluation(
        dataset_ref="gold@2",
        gates=(
            GateResult(
                id="retrieval",
                category="retrieval",
                passed=True,
                basis="benchmark",
                evaluator_revision="scorer@9",
                evidence_refs=("labels@2",),
            ),
        ),
    )

    async def evaluator(value, *, context, config):
        return expected

    registry, context = builtin_registry(evaluator=evaluator), Context()
    result = await registry.get("evaluate").execute(
        {"chunked": await chunked(registry, context)}, context, {}
    )
    assert result == {"evaluation": expected}


@pytest.mark.asyncio
async def test_structural_evaluation_rejects_missing_original_source():
    result = (await chunked()).model_dump(mode="json")
    result["source_document"] = None
    evaluation = (
        await builtin_registry().get("evaluate").execute({"chunked": result}, Context(), {})
    )["evaluation"]
    assert not evaluation.eligible


@pytest.mark.asyncio
async def test_embedding_overrides_reconfigure_wire_model_without_mutating_injected_clients():
    import httpx
    from chunk_embed.embeddings import EmbeddingClient, EmbeddingConfig
    from chunk_embed.governance import GovernancePolicy
    from chunk_embed.providers import HTTPProvider

    seen = []

    def respond(request):
        body = json.loads(request.content)
        seen.append(body)
        return httpx.Response(
            200,
            json={
                "model": body["model"],
                "data": [
                    {"index": i, "embedding": [1.0, 2.0]} for i, _ in enumerate(body["input"])
                ],
                "usage": {},
            },
        )

    config = EmbeddingConfig(dimensions=2)
    provider = HTTPProvider(config, transport=httpx.MockTransport(respond))
    client = EmbeddingClient(
        config, provider=provider, policy=GovernancePolicy(remote_processing_consent=True)
    )
    registry, context = builtin_registry(embeddings=client), Context()
    result = (
        await registry.get("embed").execute(
            {"chunked": await chunked(registry, context)}, context, {"model": "replacement-model"}
        )
    )["result"]
    assert seen[0]["model"] == "replacement-model"
    assert result.items[0]["chunk_id"]
    assert client.config.model == provider.config.model == config.model


@pytest.mark.asyncio
async def test_entity_extract_evaluator_keeps_labeled_revisions_and_metric_thresholds():
    from entity_extract.evaluation import EvaluationClient
    from entity_extract.metadata import MetricDefinition

    metric = MetricDefinition(
        id="metric",
        name="recall",
        meaning="Labeled recall",
        scorer_revision="recall@7",
        threshold=0.8,
    )
    evaluator = EvaluationClient(
        [(metric, lambda predicted, labeled: (1.0, len(labeled), 0))], authorize=lambda *args: True
    )
    registry, context = builtin_registry(evaluator=evaluator), Context()
    result = await registry.get("evaluate").execute(
        {"chunked": await chunked(registry, context)},
        context,
        {
            "predicted": ["a"],
            "labeled": ["a"],
            "target_ref": "candidate",
            "target_digest": "digest",
            "dataset_ref": "gold",
            "dataset_revision": "gold@2",
            "label_revision": "labels@4",
        },
    )
    gate = result["evaluation"].gates[0]
    assert gate.basis == "benchmark"
    assert gate.passed is True
    assert gate.evaluator_revision == "recall@7"
    assert {"gold@2", "labels@4"} <= set(gate.evidence_refs)
    assert context.captures[0][0] == "evaluation_evidence"


def test_provider_capture_capabilities_distinguish_raw_http_from_normalized_calls():
    from entity_extract import ExtractionClient
    from entity_extract.providers import HTTPCompletionProvider

    custom = builtin_registry(extraction=ExtractionClient(provider=EmptyProvider())).get("extract")
    http = builtin_registry(
        extraction=ExtractionClient(provider=HTTPCompletionProvider(model="model"))
    ).get("extract")
    assert {"request", "response"} <= set(custom.captures)
    assert "request.http" not in custom.captures
    assert {"request.http", "response.http"} <= set(http.captures)


@pytest.mark.asyncio
async def test_generic_labeled_set_evaluator_can_return_existing_lifecycle_result():
    from entity_extract.evaluation import evaluate_sets

    def evaluator(value, *, context, config):
        return evaluate_sets(
            ["a"],
            ["a"],
            target_ref="candidate",
            target_digest="digest",
            dataset_ref="gold",
            dataset_revision="gold@2",
            label_revision="labels@4",
            tenant_id=context.tenant_id,
            context=context.sdk_context,
        )

    registry, context = builtin_registry(evaluator=evaluator), Context()
    result = await registry.get("evaluate").execute(
        {"chunked": await chunked(registry, context)}, context, {"thresholds": {"f1": 0.9}}
    )
    gate = next(g for g in result["evaluation"].gates if g.id == "f1")
    assert gate.passed is True
    assert gate.basis == "benchmark"


@pytest.mark.asyncio
async def test_direct_sdk_chunking_result_keeps_its_excluded_original_document():
    from chunk_embed.client import ChunkingClient

    context = Context()
    result = await ChunkingClient().achunk("Original source text.", context=context.sdk_context)
    evaluation = (
        await builtin_registry().get("evaluate").execute({"chunked": result}, context, {})
    )["evaluation"]
    assert evaluation.eligible
