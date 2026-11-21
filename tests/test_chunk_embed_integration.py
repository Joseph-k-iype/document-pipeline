import pytest
from postgres_test_support import postgres_test_url


def test_extracted_chunker_preserves_legacy_generation_and_json():
    from knowledge_docs import ChunkOptions, DocumentClient
    from knowledge_docs.identity import identifier

    doc = DocumentClient().parse(b"First. Second.", media_type="text/plain")
    options = ChunkOptions(strategy="sentence")
    result = DocumentClient().chunk(doc, options)
    assert result.generation_id == identifier("chunks", doc.generation_id, options, "native-v3")
    assert result.options.model_dump() == options.model_dump()


@pytest.mark.asyncio
async def test_guard_routes_query_to_query_provider(tmp_path):
    from test_disclosure import runtime_fixture

    from knowledge_docs.intelligence.openrouter import Embeddings

    runtime, _, actor, job = runtime_fixture(tmp_path)

    class Provider:
        capabilities = {"model": "fake", "embedding_model": "fake", "dimensions": 2}

        async def embed_documents(self, texts, *, context):
            return Embeddings(vectors=[[1.0, 0.0] for _ in texts], model="fake", dimensions=2)

        async def embed_query(self, text, *, context):
            return Embeddings(vectors=[[0.0, 1.0]], model="fake", dimensions=2)

    runtime.provider = Provider()
    guarded = runtime._provider_for(actor, document_ids=[job["document_id"]], allow_external=True)
    query = await guarded.embed_query("same text", context=runtime.context(actor))
    document = await guarded.embed_documents(["same text"], context=runtime.context(actor))
    assert query.vectors == [[0.0, 1.0]]
    assert document.vectors == [[1.0, 0.0]]


def test_separate_embedding_provider_does_not_require_completion_model(tmp_path):
    from test_disclosure import Executor

    from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
    from knowledge_docs.runtime.extensions import RuntimeAdapters

    class Embedder:
        capabilities = {"embedding_model": "embed", "dimensions": 3}

    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime")),
        adapters=RuntimeAdapters(embeddings=Embedder(), executor=Executor()),
    )
    assert runtime.embedding_provider.capabilities["embedding_model"] == "embed"
    assert runtime.provider is None


def test_runtime_upload_returns_ingestion_run_and_run_item_metadata(tmp_path):
    from test_disclosure import runtime_fixture

    runtime, _, actor, job = runtime_fixture(tmp_path)
    captured = runtime.ledger.get("job", job["id"], tenant=actor.tenant_id)["payload"]
    assert captured["provenance"]["context"]["ingestion_id"]
    assert captured["provenance"]["context"]["run_id"]
    assert captured["provenance"]["records"]


@pytest.mark.asyncio
async def test_sdk_embedding_injection_pins_dimensions_and_commits_audit(tmp_path):
    import httpx
    from chunk_embed import EmbeddingClient, EmbeddingConfig
    from chunk_embed.providers import HTTPProvider
    from test_disclosure import Executor

    from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
    from knowledge_docs.runtime.extensions import RuntimeAdapters
    from knowledge_docs.runtime.security import Principal

    config = EmbeddingConfig(provider="gateway", base_url="https://fixture/v1", model="fixture")
    client = EmbeddingClient(
        config,
        provider=HTTPProvider(
            config,
            transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    200, json={"model": "fixture", "data": [{"index": 0, "embedding": [1.0, 0.0]}]}
                )
            ),
        ),
    )
    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime")),
        adapters=RuntimeAdapters(embeddings=client, executor=Executor()),
    )
    principal = Principal(tenant_id="t", actor_id="operator", roles=["operator"])
    result = await runtime._provider_for(principal, allow_external=True).embed_documents(
        ["Original source."], context=runtime.context(principal)
    )
    assert result.dimensions == 2
    assert runtime.embedding_provider.capabilities["dimensions"] == 2
    accepted = runtime.ledger.list("accepted_output", tenant="t")[0]["payload"]
    assert accepted["provenance"]["records"]
    import json

    from knowledge_docs.runtime.artifacts import ArtifactRef

    envelope = json.loads(
        runtime.artifacts.get(ArtifactRef.model_validate(accepted["envelope_artifact"]))
    )
    assert envelope["schema_version"] == "1.0"
    assert envelope["representation_fingerprint"]
    assert "api_key" not in envelope["resolved_config"]
    events = runtime.ledger.history(accepted["provenance"]["context"]["run_id"], tenant="t")
    assert any(event["event_type"] == "external_service_intent" for event in events)
    assert "Original source." not in str(events)


@pytest.mark.asyncio
async def test_runtime_embedding_receipts_distinguish_endpoints(tmp_path):
    from dataclasses import replace

    import httpx
    from chunk_embed import EmbeddingClient, EmbeddingConfig
    from chunk_embed.providers import HTTPProvider
    from test_disclosure import Executor

    from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
    from knowledge_docs.runtime.extensions import RuntimeAdapters
    from knowledge_docs.runtime.security import Principal

    def embedder(endpoint, vector):
        config = EmbeddingConfig(
            provider="gateway", base_url=endpoint, model="fixture", dimensions=2
        )
        return EmbeddingClient(
            config,
            provider=HTTPProvider(
                config,
                transport=httpx.MockTransport(
                    lambda request: httpx.Response(
                        200, json={"model": "fixture", "data": [{"index": 0, "embedding": vector}]}
                    )
                ),
            ),
        )

    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime")),
        adapters=RuntimeAdapters(
            embeddings=embedder("https://a/v1", [1.0, 0.0]), executor=Executor()
        ),
    )
    actor = Principal(tenant_id="t", actor_id="op", roles=["operator"])
    first = await runtime._provider_for(actor, allow_external=True).embed_documents(
        ["Same."], context=runtime.context(actor)
    )
    runtime.adapters = replace(runtime.adapters, embeddings=embedder("https://b/v1", [0.0, 1.0]))
    runtime.__dict__.pop("_injected_sdk_embeddings", None)
    second = await runtime._provider_for(actor, allow_external=True).embed_documents(
        ["Same."], context=runtime.context(actor)
    )
    assert first.vectors != second.vectors


@pytest.mark.asyncio
async def test_runtime_receipt_reuse_records_consumer_without_another_service_call(tmp_path):
    import httpx
    from chunk_embed import EmbeddingClient, EmbeddingConfig
    from chunk_embed.providers import HTTPProvider
    from test_disclosure import Executor

    from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
    from knowledge_docs.runtime.extensions import RuntimeAdapters
    from knowledge_docs.runtime.security import Principal

    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(
            200, json={"model": "fixture", "data": [{"index": 0, "embedding": [1.0, 0.0]}]}
        )

    config = EmbeddingConfig(
        provider="gateway", base_url="https://fixture/v1", model="fixture", dimensions=2
    )
    client = EmbeddingClient(
        config, provider=HTTPProvider(config, transport=httpx.MockTransport(respond))
    )
    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime")),
        adapters=RuntimeAdapters(embeddings=client, executor=Executor()),
    )
    actor = Principal(tenant_id="t", actor_id="op", roles=["operator"])
    for _ in range(2):
        await runtime._provider_for(actor, allow_external=True).embed_documents(
            ["Same."], context=runtime.context(actor)
        )
    assert len(calls) == 1
    manifests = runtime.ledger.list("provenance_manifest", tenant="t")
    assert any(
        event["event_type"] == "cache.reused"
        for row in manifests
        for event in row["payload"]["events"]
    )


def test_runtime_stores_versioned_chunk_envelope_alongside_legacy_projection(tmp_path):
    import json

    from chunk_embed import ChunkingResult
    from test_disclosure import Executor

    from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
    from knowledge_docs.runtime.extensions import RuntimeAdapters
    from knowledge_docs.runtime.security import Principal

    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime")),
        adapters=RuntimeAdapters(executor=Executor()),
    )
    actor = Principal(tenant_id="t", actor_id="operator", roles=["operator"])
    runtime.submit_files([("a.txt", "text/plain", b"Exact source evidence.")], actor)
    runtime.run_pending()
    metadata = runtime.documents(actor)[0]
    from knowledge_docs.runtime.artifacts import ArtifactRef

    envelope = ChunkingResult.model_validate(
        json.loads(
            runtime.artifacts.get(ArtifactRef.model_validate(metadata["chunk_envelope_artifact"]))
        )
    )
    assert envelope.chunk_set.generation_id
    assert envelope.provenance.section_fingerprints
    assert envelope.provenance.context.tenant_id == "t"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "restriction",
    [
        {"remote_processing_consent": False},
        {"allowed_models": ("other-model",)},
        {"allowed_providers": ("openrouter",)},
        {"allowed_regions": ("eu",)},
        {"require_durable_audit": True},
        {"authorizer": lambda **kwargs: False},
    ],
)
async def test_runtime_cannot_relax_injected_sdk_governance(tmp_path, restriction):
    import httpx
    from chunk_embed import EmbeddingClient, EmbeddingConfig, GovernancePolicy
    from chunk_embed.providers import HTTPProvider
    from test_disclosure import Executor

    from knowledge_docs.errors import SecurityPolicyError
    from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
    from knowledge_docs.runtime.extensions import RuntimeAdapters
    from knowledge_docs.runtime.security import Principal

    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(
            200, json={"model": "fixture", "data": [{"index": 0, "embedding": [1.0, 0.0]}]}
        )

    config = EmbeddingConfig(
        provider="gateway", base_url="https://fixture/v1", model="fixture", dimensions=2
    )
    policy = GovernancePolicy(**{"remote_processing_consent": True, **restriction})
    client = EmbeddingClient(
        config, provider=HTTPProvider(config, transport=httpx.MockTransport(respond)), policy=policy
    )
    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime")),
        adapters=RuntimeAdapters(embeddings=client, executor=Executor()),
    )
    actor = Principal(tenant_id="t", actor_id="op", roles=["operator"])
    if restriction.get("require_durable_audit"):
        await runtime._provider_for(actor, allow_external=True).embed_documents(
            ["Source."], context=runtime.context(actor)
        )
        assert len(calls) == 1
        assert runtime.ledger.list("prov_external_service_call", tenant="t")
    else:
        with pytest.raises(SecurityPolicyError):
            await runtime._provider_for(actor, allow_external=True).embed_documents(
                ["Source."], context=runtime.context(actor)
            )
        assert not calls


@pytest.mark.asyncio
async def test_runtime_cache_rechecks_injected_policy_revocation(tmp_path):
    from dataclasses import replace

    import httpx
    from chunk_embed import EmbeddingClient, EmbeddingConfig, GovernancePolicy
    from chunk_embed.providers import HTTPProvider
    from test_disclosure import Executor

    from knowledge_docs.errors import SecurityPolicyError
    from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
    from knowledge_docs.runtime.extensions import RuntimeAdapters
    from knowledge_docs.runtime.security import Principal

    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(
            200, json={"model": "fixture", "data": [{"index": 0, "embedding": [1.0, 0.0]}]}
        )

    config = EmbeddingConfig(
        provider="gateway", base_url="https://fixture/v1", model="fixture", dimensions=2
    )
    client = EmbeddingClient(
        config,
        provider=HTTPProvider(config, transport=httpx.MockTransport(respond)),
        policy=GovernancePolicy(
            remote_processing_consent=True,
            authorizer=lambda **kwargs: kwargs["context"].workspace_id == "default",
        ),
    )
    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime")),
        adapters=RuntimeAdapters(embeddings=client, executor=Executor()),
    )
    actor = Principal(tenant_id="t", actor_id="op", roles=["operator"])
    await runtime._provider_for(actor, allow_external=True).embed_documents(
        ["Source."], context=runtime.context(actor)
    )
    client.policy = replace(client.policy, policy_revision="revised-policy")
    await runtime._provider_for(actor, allow_external=True).embed_documents(
        ["Source."], context=runtime.context(actor)
    )
    assert len(calls) == 2
    client.policy = replace(client.policy, remote_processing_consent=False)
    with pytest.raises(SecurityPolicyError):
        await runtime._provider_for(actor, allow_external=True).embed_documents(
            ["Source."], context=runtime.context(actor)
        )
    assert len(calls) == 2
