import httpx
import pytest
from chunk_embed import EmbeddingClient, GovernancePolicy
from chunk_embed.embeddings import EmbeddingConfig
from chunk_embed.errors import ValidationFailure
from chunk_embed.providers import HTTPProvider


def test_openrouter_usage_metadata_does_not_invalidate_real_vectors():
    config = EmbeddingConfig(dimensions=2)

    def respond(request):
        return httpx.Response(
            200,
            json={
                "model": "text-embedding-3-small",
                "data": [{"index": 0, "embedding": [0.3, 0.7]}],
                "usage": {
                    "prompt_tokens": 5,
                    "total_tokens": 5,
                    "cost": 0.00001,
                    "is_byok": False,
                    "cost_details": {"upstream_inference_cost": 0.00001},
                },
            },
        )

    result = EmbeddingClient(
        config,
        provider=HTTPProvider(config, transport=httpx.MockTransport(respond)),
        policy=GovernancePolicy(remote_processing_consent=True),
    ).embed_documents(["Source"])
    assert result.vectors == [[0.3, 0.7]]
    assert result.usage == {"prompt_tokens": 5, "total_tokens": 5, "cost": 0.00001}


def test_openrouter_boolean_token_count_is_still_rejected():
    config = EmbeddingConfig(dimensions=2)

    def respond(request):
        return httpx.Response(
            200,
            json={
                "model": "text-embedding-3-small",
                "data": [{"index": 0, "embedding": [1, 1]}],
                "usage": {"prompt_tokens": True},
            },
        )

    with pytest.raises(ValidationFailure):
        EmbeddingClient(
            config,
            provider=HTTPProvider(config, transport=httpx.MockTransport(respond)),
            policy=GovernancePolicy(remote_processing_consent=True),
        ).embed_documents(["Source"])
