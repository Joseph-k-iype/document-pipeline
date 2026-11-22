import json

import httpx
from entity_extract import ExtractionClient, ExtractionPolicy
from entity_extract.providers import HTTPCompletionProvider
from test_client import output


def test_live_completion_projects_numeric_usage_without_losing_source_grounding(monkeypatch):
    monkeypatch.setenv("USAGE_TEST_KEY", "synthetic")

    def respond(request):
        body = json.loads(request.content)
        content = output(json.loads(body["messages"][1]["content"]))
        return httpx.Response(
            200,
            json={
                "id": "usage-fixture",
                "model": "openai/test-model",
                "choices": [{"message": {"content": json.dumps(content)}}],
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 8,
                    "total_tokens": 18,
                    "cost": 0.0001,
                    "is_byok": False,
                    "cost_details": {"upstream_inference_cost": 0.0001},
                },
            },
        )

    provider = HTTPCompletionProvider(
        model="openai/test-model",
        api_key_env="USAGE_TEST_KEY",
        transport=httpx.MockTransport(respond),
    )
    result = ExtractionClient(
        {"strategy": "llm_joint"},
        provider=provider,
        policy=ExtractionPolicy(
            remote_processing_consent=True, allowed_models=("openai/test-model",)
        ),
    ).extract("Alice works at Acme.")
    assert result.state == "complete"
    assert len(result.assertions) == 1
    assert result.usage == {
        "prompt_tokens": 10,
        "completion_tokens": 8,
        "total_tokens": 18,
        "cost": 0.0001,
    }
