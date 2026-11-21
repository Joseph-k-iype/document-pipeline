import asyncio

import pytest
from chunk_embed import EmbeddingClient, EmbeddingConfig
from postgres_test_support import postgres_test_url
from test_disclosure import Executor

from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
from knowledge_docs.runtime.extensions import RuntimeAdapters
from knowledge_docs.runtime.security import Principal


class Provider:
    def __init__(self):
        self.calls = []

    async def aembed(self, texts, *, purpose, **kwargs):
        self.calls.append((tuple(texts), purpose))
        await asyncio.sleep(0)
        return {
            "model": "fixture",
            "data": [
                {"index": i, "embedding": [1.0, float(ord(text[0]))]}
                for i, text in enumerate(texts)
            ],
        }


def setup(tmp_path):
    provider = Provider()
    c = EmbeddingClient(
        EmbeddingConfig(
            provider="gateway", base_url="http://fixture/v1", model="fixture", dimensions=2
        ),
        provider=provider,
    )
    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime")),
        adapters=RuntimeAdapters(embeddings=c, executor=Executor()),
    )
    actor = Principal(tenant_id="t", actor_id="operator", roles=["operator"])
    return runtime, actor, provider


@pytest.mark.asyncio
async def test_runtime_outcome_keeps_query_references_receipt_and_envelope_together(tmp_path):
    runtime, actor, provider = setup(tmp_path)
    outcome = await runtime._provider_for(actor, allow_external=True).embed_outcome(
        ["Question?"],
        context=runtime.context(actor),
        purpose="query",
        references=[{"input_id": "q", "chunk_id": "source-chunk", "source_version_id": "v"}],
    )
    assert provider.calls == [(("Question?",), "query")]
    assert outcome.result.vectors == [[1.0, 81.0]]
    assert outcome.accepted.acceptance_id
    assert outcome.provenance.durability == "persisted"
    assert outcome.provenance.context.run_id == outcome.accepted.provenance["context"]["run_id"]
    assert outcome.envelope["items"][0]["chunk_id"] == "source-chunk"
    assert outcome.envelope["items"][0]["source_version_id"] == "v"


@pytest.mark.asyncio
async def test_runtime_reuse_outcome_distinguishes_current_consumer_from_producer(tmp_path):
    runtime, actor, provider = setup(tmp_path)
    embedder = runtime._provider_for(actor, allow_external=True)
    produced = await embedder.embed_outcome(["Source"], context=runtime.context(actor))
    reused = await embedder.embed_outcome(["Source"], context=runtime.context(actor))
    assert len(provider.calls) == 1
    assert reused.accepted == produced.accepted
    assert reused.reused is True
    assert reused.provenance.context.run_id != produced.provenance.context.run_id
    assert reused.producer_provenance == produced.provenance
    assert reused.provenance.external_service_calls == produced.provenance.external_service_calls
    assert any(e.event_type == "cache.reused" for e in reused.provenance.events)


@pytest.mark.asyncio
async def test_shared_runtime_embedder_concurrently_returns_matching_accepted_outcomes(tmp_path):
    runtime, actor, _ = setup(tmp_path)
    embedder = runtime._provider_for(actor, allow_external=True)
    a, b = await asyncio.gather(
        embedder.embed_outcome(
            ["A"], context=runtime.context(actor), references=[{"input_id": "a"}]
        ),
        embedder.embed_outcome(
            ["B"], context=runtime.context(actor), references=[{"input_id": "b"}]
        ),
    )
    assert a.result.vectors != b.result.vectors
    assert a.accepted.acceptance_id != b.accepted.acceptance_id
    assert a.envelope["items"][0]["input_id"] == "a"
    assert b.envelope["items"][0]["input_id"] == "b"
    assert a.provenance.context.run_id == a.accepted.provenance["context"]["run_id"]
    assert b.provenance.context.run_id == b.accepted.provenance["context"]["run_id"]
