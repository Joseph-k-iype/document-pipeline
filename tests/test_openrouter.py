import json

import httpx
import pytest

from knowledge_docs import ProcessingContext


def test_strict_schema_preserves_default_named_properties_and_definitions():
    from knowledge_docs.intelligence.openrouter import strict_response_schema

    schema = {
        "type": "object",
        "properties": {
            "default": {"$ref": "#/$defs/default"},
            "other": {"type": "string", "default": "local"},
        },
        "$defs": {"default": {"type": "string", "enum": ["default", "other"]}},
    }
    wire = strict_response_schema(schema)
    assert wire["required"] == ["default", "other"]
    assert wire["properties"]["default"] == {"$ref": "#/$defs/default"}
    assert wire["$defs"]["default"]["enum"] == ["default", "other"]
    assert "default" not in wire["properties"]["other"]


@pytest.mark.asyncio
async def test_pydantic_optional_qualification_schema_is_valid_strict_wire_schema():
    """The live OpenAI route rejects omitted required keys in nested $defs."""
    from knowledge_docs.intelligence.extraction import ModelExtraction
    from knowledge_docs.intelligence.openrouter import OpenRouter, OpenRouterConfig

    schema = ModelExtraction.model_json_schema()
    original = json.dumps(schema, sort_keys=True)

    def inspect(value):
        if isinstance(value, dict):
            if value.get("type") == "object":
                assert value["required"] == list(value.get("properties", {}))
                assert value["additionalProperties"] is False
            assert "default" not in value
            for child in value.values():
                inspect(child)
        elif isinstance(value, list):
            for child in value:
                inspect(child)

    def respond(request):
        inspect(json.loads(request.content)["response_format"]["json_schema"]["schema"])
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": '{"entities":[],"assertions":[]}'},
                    }
                ]
            },
        )

    provider = OpenRouter(
        OpenRouterConfig(api_key="fixture", model="vendor/model"),
        transport=httpx.MockTransport(respond),
    )
    await provider.complete_json("Extract", "Source", schema, context=context())
    assert json.dumps(schema, sort_keys=True) == original


def context():
    return ProcessingContext(
        tenant_id="t",
        workspace_id="w",
        source_policy_ref="p",
        allow_external_processing=True,
        allowed_models=["vendor/model", "vendor/embed"],
    )


@pytest.mark.asyncio
async def test_openrouter_structured_output_preserves_native_usage():
    from knowledge_docs.intelligence.openrouter import OpenRouter, OpenRouterConfig

    seen = []

    def respond(request):
        body = json.loads(request.content)
        seen.append(body)
        assert request.url.host == "openrouter.ai"
        assert body["provider"]["require_parameters"] is True
        return httpx.Response(
            200,
            json={
                "id": "req-1",
                "model": "vendor/model",
                "choices": [
                    {"finish_reason": "stop", "message": {"content": '{"assertions": []}'}}
                ],
                "usage": {"prompt_tokens": 17, "completion_tokens": 8, "total_tokens": 25},
            },
        )

    provider = OpenRouter(
        OpenRouterConfig(api_key="test-key", model="vendor/model"),
        transport=httpx.MockTransport(respond),
    )
    result = await provider.complete_json(
        "Extract grounded facts",
        "source text",
        {
            "type": "object",
            "properties": {"assertions": {"type": "array", "items": {"type": "string"}}},
            "required": ["assertions"],
            "additionalProperties": False,
        },
        context=context(),
    )
    assert result.content == {"assertions": []}
    assert result.usage["total_tokens"] == 25
    assert len(seen) == 1


@pytest.mark.asyncio
async def test_openrouter_policy_and_native_byte_budgets_prevent_network_calls():
    from knowledge_docs.errors import ResourceLimitError, SecurityPolicyError
    from knowledge_docs.intelligence.openrouter import OpenRouter, OpenRouterConfig

    def forbidden(request):
        pytest.fail("Network call must be denied before transport")

    provider = OpenRouter(
        OpenRouterConfig(api_key="test", model="vendor/model", max_input_chars=10),
        transport=httpx.MockTransport(forbidden),
    )
    with pytest.raises(SecurityPolicyError):
        await provider.complete_json(
            "s", "x", {}, context=context().model_copy(update={"allow_external_processing": False})
        )
    with pytest.raises(ResourceLimitError):
        await provider.complete_json("s", "x" * 20, {}, context=context())


@pytest.mark.asyncio
async def test_embeddings_reorder_indices_and_reject_invalid_dimensions():
    from knowledge_docs.intelligence.openrouter import OpenRouter, OpenRouterConfig

    def respond(request):
        return httpx.Response(
            200,
            json={
                "model": "vendor/embed",
                "data": [
                    {"index": 1, "embedding": [0.0, 1.0]},
                    {"index": 0, "embedding": [1.0, 0.0]},
                ],
                "usage": {"total_tokens": 4},
            },
        )

    provider = OpenRouter(
        OpenRouterConfig(
            api_key="test", model="vendor/model", embedding_model="vendor/embed", dimensions=2
        ),
        transport=httpx.MockTransport(respond),
    )
    result = await provider.embed_documents(["first", "second"], context=context())
    assert result.vectors == [[1.0, 0.0], [0.0, 1.0]]


@pytest.mark.asyncio
@pytest.mark.parametrize("reported", ["text-embedding-3-small", "openai/text-embedding-3-small"])
async def test_live_openai_embedding_alias_preserves_pinned_model_and_reported_identity(reported):
    from knowledge_docs.intelligence.openrouter import OpenRouter, OpenRouterConfig
    from knowledge_docs.runtime.accepted_outputs import validate_embeddings

    provider = OpenRouter(
        OpenRouterConfig(
            api_key="fixture",
            model="vendor/model",
            embedding_model="openai/text-embedding-3-small",
            dimensions=2,
        ),
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                json={
                    "model": reported,
                    "data": [{"index": 0, "embedding": [1.0, 0.1]}],
                },
            )
        ),
    )
    result = await provider.embed_documents(
        ["Public synthetic fixture."],
        context=context().model_copy(update={"allowed_models": ["openai/text-embedding-3-small"]}),
    )
    validate_embeddings(result, count=1, model="openai/text-embedding-3-small", dimensions=2)
    assert result.model == "openai/text-embedding-3-small"
    assert result.reported_model == reported


@pytest.mark.asyncio
async def test_embedding_model_alias_does_not_accept_another_vendor_or_model():
    from knowledge_docs.errors import ValidationFailure
    from knowledge_docs.intelligence.openrouter import OpenRouter, OpenRouterConfig

    provider = OpenRouter(
        OpenRouterConfig(
            api_key="fixture",
            model="vendor/model",
            embedding_model="openai/text-embedding-3-small",
            dimensions=2,
        ),
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                json={
                    "model": "other-vendor/text-embedding-3-small",
                    "data": [{"index": 0, "embedding": [1.0, 0.1]}],
                },
            )
        ),
    )
    with pytest.raises(ValidationFailure, match="model"):
        await provider.embed_documents(
            ["Public synthetic fixture."],
            context=context().model_copy(
                update={"allowed_models": ["openai/text-embedding-3-small"]}
            ),
        )
