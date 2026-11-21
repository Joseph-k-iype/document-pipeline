import json

import httpx
import pytest
from chunk_embed.embeddings import EmbeddingConfig
from chunk_embed.errors import ProviderError
from chunk_embed.providers import HTTPProvider


def test_openrouter_uses_exact_model_and_restrictive_routing():
    seen = []

    def handle(request):
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "model": "text-embedding-3-small",
                "data": [{"index": 0, "embedding": [1.0, 2.0]}],
            },
        )

    provider = HTTPProvider(EmbeddingConfig(dimensions=2), transport=httpx.MockTransport(handle))
    result = provider.embed(["hello"], purpose="document", timeout=1)
    assert result["model"] == "text-embedding-3-small"
    body = json.loads(seen[0].content)
    assert body["model"] == "openai/text-embedding-3-small"
    assert body["provider"] == {
        "require_parameters": True,
        "allow_fallbacks": False,
        "data_collection": "deny",
    }
    assert seen[0].url.path == "/api/v1/embeddings"


def test_gateway_discovery_uses_models_and_never_injects_openrouter_routing():
    seen = []

    def handle(request):
        seen.append(request)
        return httpx.Response(200, json={"data": []})

    provider = HTTPProvider(
        EmbeddingConfig(
            provider="gateway", base_url="https://gateway.test/v1", model="team-embed", dimensions=2
        ),
        transport=httpx.MockTransport(handle),
    )
    provider.discover(timeout=1)
    provider.embed(["x"], purpose="query", timeout=1)
    assert seen[0].url.path == "/v1/models"
    assert "provider" not in json.loads(seen[1].content)


def test_error_never_contains_remote_body():
    provider = HTTPProvider(
        EmbeddingConfig(dimensions=2),
        transport=httpx.MockTransport(lambda r: httpx.Response(401, text="secret user input")),
    )
    with pytest.raises(ProviderError) as err:
        provider.embed(["secret user input"], purpose="query", timeout=1)
    assert "secret" not in str(err.value)
    assert err.value.details["status_code"] == 401
