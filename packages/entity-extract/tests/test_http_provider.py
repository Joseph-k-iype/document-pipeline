import json

import httpx
import pytest
from entity_extract import ExtractionClient, ExtractionPolicy, HTTPCompletionProvider
from entity_extract.identity import digest


def test_native_provider_retry_records_exact_request_and_safe_metadata(monkeypatch):
    monkeypatch.setenv("ENTITY_FIXTURE_KEY", "fixture-private-credential")
    requests = []

    def handle(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(503, json={"error": "unavailable"})
        return httpx.Response(
            200,
            json={
                "id": "provider-request",
                "model": "configured",
                "usage": {"input_tokens": 1},
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": json.dumps({"entities": [], "assertions": []})},
                    }
                ],
            },
        )

    provider = HTTPCompletionProvider(
        model="configured", api_key_env="ENTITY_FIXTURE_KEY", transport=httpx.MockTransport(handle)
    )
    policy = ExtractionPolicy(remote_processing_consent=True, allowed_models=("configured",))
    result = ExtractionClient({"strategy": "llm_joint"}, provider=provider, policy=policy).extract(
        "Original Éva evidence."
    )
    calls = [r for r in result.metadata.records if r.record_type == "external_service_call"]
    intents = [r for r in calls if r.status == "intent"]
    assert len(intents) == 2
    assert intents[1].retry_of_call_id == intents[0].id
    assert intents[0].input_digest == digest(requests[0].content)
    assert intents[0].request_bytes == len(requests[0].content)
    assert "fixture-private-credential" not in result.metadata.model_dump_json()
    assert "Original Éva evidence." not in result.provenance.model_dump_json()


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost.evil/v1",
        "https://user:password@example.com/v1",
        "http://127.0.0.1.evil/v1",
    ],
)
def test_endpoint_validation_rejects_credentials_and_loopback_lookalikes(url):
    with pytest.raises(ValueError):
        HTTPCompletionProvider(model="configured", base_url=url)


def test_serialized_json_escaping_cannot_bypass_wire_budget(monkeypatch):
    from entity_extract.errors import ResourceLimitError

    monkeypatch.setenv("ENTITY_FIXTURE_KEY", "fixture-private-credential")
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "model": "configured",
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": '{"entities":[],"assertions":[]}'},
                    }
                ],
            },
        )

    provider = HTTPCompletionProvider(
        model="configured", api_key_env="ENTITY_FIXTURE_KEY", transport=httpx.MockTransport(handle)
    )
    policy = ExtractionPolicy(remote_processing_consent=True, allowed_models=("configured",))
    source = '"' * 3000
    ExtractionClient(
        {"strategy": "llm_joint", "response_reserve_chars": 0}, provider=provider, policy=policy
    ).extract(source)
    with pytest.raises(ResourceLimitError):
        ExtractionClient(
            {
                "strategy": "llm_joint",
                "response_reserve_chars": 0,
                "max_input_bytes": len(requests[0].content) - 1,
            },
            provider=provider,
            policy=policy,
        ).extract(source)
    assert len(requests) == 1
