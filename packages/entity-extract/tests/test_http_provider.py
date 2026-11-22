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
    limit = len(requests[0].content) - 1
    requests.clear()
    result = ExtractionClient(
        {"strategy": "llm_joint", "response_reserve_chars": 0, "max_input_bytes": limit},
        provider=provider,
        policy=policy,
    ).extract(source)
    assert result.state == "complete"
    assert len(requests) > 1
    assert all(len(request.content) <= limit for request in requests)
    pieces = [
        block
        for request in requests
        for block in json.loads(json.loads(request.content)["messages"][1]["content"])["blocks"]
    ]
    assert "".join(block["text"] for block in sorted(pieces, key=lambda b: b["start"])) == source


def test_structured_http_wiring_repairs_and_reassesses_complete_endpoints(monkeypatch):
    from test_structured_strategy import StructuredFixture

    monkeypatch.setenv("ENTITY_FIXTURE_KEY", "fixture-private-credential")
    fixture = StructuredFixture(wrong_endpoint=True)
    stages = []

    async def handle(request):
        body = json.loads(request.content)
        user = body["messages"][1]["content"]
        payload = json.loads(user)
        stages.append(payload["stage"])
        schema = body["response_format"]["json_schema"]["schema"]
        if payload["stage"] == "structured_assess":
            assert "value_correct" in schema["$defs"]["Judgment"]["properties"]
            assert "modality_correct" in schema["$defs"]["Judgment"]["properties"]
        if payload["stage"] == "structured_generate":
            assert "id" not in schema["$defs"]["ResourceCandidate"]["properties"]
        if payload["stage"] == "structured_repair":
            assert set(schema["properties"]["candidates"]["required"]) == {
                c["id"] for c in payload["candidates"]
            }
            assert schema["$defs"]["ResourceCandidate"]["properties"]["literal"]["type"] == "null"
            assert schema["$defs"]["LiteralCandidate"]["properties"]["object"]["type"] == "null"
        response = await fixture.complete_json(body["messages"][0]["content"], user, schema)
        if payload["stage"] in {"structured_generate", "structured_coverage"}:
            response.content["candidates"] = [
                {key: value for key, value in candidate.items() if key != "id"}
                for candidate in response.content["candidates"]
            ]
        if payload["stage"] in {"structured_assess", "structured_repair"}:
            field = "decisions" if payload["stage"] == "structured_assess" else "candidates"
            if field == "candidates":
                for candidate, original in zip(
                    response.content[field], payload["candidates"], strict=True
                ):
                    candidate["id"] = original["id"]
            response.content[field] = {
                c["id"]: {k: v for k, v in c.items() if k != "id"} for c in response.content[field]
            }
        return httpx.Response(
            200,
            json={
                "model": "configured",
                "choices": [
                    {"finish_reason": "stop", "message": {"content": json.dumps(response.content)}}
                ],
            },
        )

    provider = HTTPCompletionProvider(
        model="configured", api_key_env="ENTITY_FIXTURE_KEY", transport=httpx.MockTransport(handle)
    )
    result = ExtractionClient(
        {"strategy": "structured"},
        provider=provider,
        policy=ExtractionPolicy(remote_processing_consent=True, allowed_models=("configured",)),
    ).extract("Alice works at Acme.")
    assert stages == [
        "structured_generate",
        "structured_repair",
        "structured_assess",
        "structured_coverage",
    ]
    assert result.semantic_report.decisions[0].repair_rounds == 1
    assert "fixture-private-credential" not in result.metadata.model_dump_json()
