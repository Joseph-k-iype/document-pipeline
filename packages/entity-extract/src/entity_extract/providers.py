"""Cancellable schema completion via explicitly selected HTTP endpoints."""

import os
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlsplit

from monitoring_audit.attempts import capture_http_response, capture_payload

from .errors import AdapterError, ValidationFailure


class CompletionProvider(Protocol):
    @property
    def capabilities(self) -> dict: ...
    async def complete_json(self, system, user, schema, *, context): ...


@dataclass(frozen=True)
class Completion:
    content: dict
    model: str
    usage: dict
    request_id: str | None = None
    response_bytes: int | None = None


def strict_schema(value):
    if not isinstance(value, dict):
        return value
    result = {k: v for k, v in value.items() if k != "default"}
    for key in ("properties", "$defs", "definitions"):
        if key in result:
            result[key] = {k: strict_schema(v) for k, v in result[key].items()}
    for key in ("items", "additionalProperties"):
        if isinstance(result.get(key), dict):
            result[key] = strict_schema(result[key])
    for key in ("anyOf", "oneOf", "allOf", "prefixItems"):
        if key in result:
            result[key] = [strict_schema(v) for v in result[key]]
    if result.get("type") == "object":
        result["additionalProperties"] = False
        result["required"] = list(result.get("properties", {}))
    return result


class HTTPCompletionProvider:
    def __init__(
        self,
        *,
        model,
        provider="openrouter",
        base_url=None,
        api_key_env="OPENROUTER_API_KEY",
        max_output_tokens=4096,
        transport=None,
    ):
        if not model:
            raise ValueError("An explicit model is required")
        if provider not in {"openrouter", "gateway"}:
            raise ValueError("Unsupported provider")
        self.model, self.provider, self.api_key_env = model, provider, api_key_env
        self.base_url = base_url or (
            "https://openrouter.ai/api/v1" if provider == "openrouter" else None
        )
        if not self.base_url:
            raise ValueError("Gateway endpoint is required")
        endpoint = urlsplit(self.base_url)
        if (
            endpoint.username
            or endpoint.password
            or endpoint.query
            or endpoint.fragment
            or not endpoint.hostname
        ):
            raise ValueError("Endpoint must not include credentials, query or fragment")
        if endpoint.scheme != "https" and not (
            endpoint.scheme == "http" and endpoint.hostname in {"localhost", "127.0.0.1", "::1"}
        ):
            raise ValueError("HTTPS endpoint required")
        self.max_output_tokens, self.transport = max_output_tokens, transport

    @property
    def capabilities(self):
        return {
            "provider": self.provider,
            "model": self.model,
            "remote": True,
            "endpoint": self.base_url,
        }

    def _body(self, system, user, schema):
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "extraction",
                    "strict": True,
                    "schema": strict_schema(schema),
                },
            },
            "max_tokens": self.max_output_tokens,
        }
        if self.provider == "openrouter":
            body["provider"] = {
                "require_parameters": True,
                "allow_fallbacks": False,
                "data_collection": "deny",
            }
        return body

    def request_metadata(self, system, user, schema):
        import httpx

        from .identity import digest

        request = httpx.Request(
            "POST",
            str(self.base_url).rstrip("/") + "/chat/completions",
            json=self._body(system, user, schema),
        )
        return {
            "input_digest": digest(request.content),
            "request_bytes": len(request.content),
            "request_codepoints": len(request.content.decode("utf-8")),
        }

    async def complete_json(self, system, user, schema, *, context):
        import httpx

        key = os.environ.get(self.api_key_env)
        if not key:
            raise AdapterError("Provider credential is unavailable")
        body = self._body(system, user, schema)
        async with httpx.AsyncClient(
            transport=self.transport, follow_redirects=False, timeout=None
        ) as client:
            try:
                request = client.build_request(
                    "POST",
                    str(self.base_url).rstrip("/") + "/chat/completions",
                    json=body,
                    headers={"Authorization": "Bearer " + key},
                )
                await capture_payload("request.http", request.content)
                response = await capture_http_response(await client.send(request, stream=True))
            except httpx.TransportError as exc:
                error = AdapterError(
                    "Provider transport failed", details={"remote_outcome": "unknown"}
                )
                error.retryable = True
                raise error from exc
        if response.status_code >= 400:
            error = AdapterError("Provider request failed")
            error.retryable = response.status_code in {429, 500, 502, 503, 504}
            raise error
        try:
            value = response.json()
            if value["choices"][0].get("finish_reason") not in ("stop", None):
                raise ValueError("Incomplete response")
            usage = value.get("usage") or {}
            if self.provider == "openrouter" and isinstance(usage, dict):
                metadata = {
                    "is_byok",
                    "cost_details",
                    "prompt_tokens_details",
                    "completion_tokens_details",
                }
                usage = {key: item for key, item in usage.items() if key not in metadata}
            return Completion(
                json_loads(value["choices"][0]["message"]["content"]),
                value["model"],
                usage,
                value.get("id"),
                len(response.content),
            )
        except (KeyError, IndexError, ValueError, TypeError) as exc:
            raise ValidationFailure("Invalid structured completion") from exc


def json_loads(value):
    import json

    return json.loads(value)
