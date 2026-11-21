"""OpenRouter native HTTP adapter. No local tokenizer or model SDK dependency."""

import asyncio
import json
import math
from copy import deepcopy
from typing import Any

import httpx
from pydantic import Field, SecretStr

from ..contracts import Contract, ProcessingContext
from ..errors import AdapterError, ResourceLimitError, SecurityPolicyError, ValidationFailure


def strict_response_schema(schema: dict) -> dict:
    """Compile SDK/Pydantic schemas for strict provider structured output.

    Defaults describe local decoding, not optional wire keys. Providers require
    all object keys; nullable fields retain their explicit JSON null branches.
    This creates a separate wire representation without modifying SDK contracts.
    """

    def visit(value):
        if not isinstance(value, dict):
            return value
        result = deepcopy(value)
        result.pop("default", None)
        # Property/definition names are data, including a legal name 'default'.
        # Descend only into schema positions, never enum/const/default values.
        for key in ("properties", "$defs", "definitions", "patternProperties"):
            if isinstance(result.get(key), dict):
                result[key] = {name: visit(child) for name, child in result[key].items()}
        for key in ("items", "additionalProperties", "not", "contains"):
            if isinstance(result.get(key), dict):
                result[key] = visit(result[key])
        for key in ("anyOf", "allOf", "oneOf", "prefixItems"):
            if isinstance(result.get(key), list):
                result[key] = [visit(child) for child in result[key]]
        if result.get("type") == "object":
            properties = result.get("properties", {})
            if result.get("additionalProperties") not in (None, False):
                raise ValidationFailure("Structured output requires explicitly bounded object keys")
            result["additionalProperties"] = False
            result["required"] = list(properties)
        return result

    return visit(schema)


class OpenRouterConfig(Contract):
    api_key: SecretStr
    model: str = Field(min_length=1)
    embedding_model: str | None = None
    dimensions: int | None = Field(default=None, gt=0, le=4096)
    max_input_chars: int = Field(default=48000, gt=0)
    max_input_bytes: int = Field(default=192000, gt=0)
    max_completion_tokens: int = Field(default=4096, gt=0)
    timeout_seconds: float = Field(default=60, gt=0)
    max_attempts: int = Field(default=2, ge=1, le=4)
    upstream_providers: list[str] = Field(default_factory=list)


class Completion(Contract):
    content: dict[str, Any]
    model: str
    request_id: str | None = None
    usage: dict[str, Any] = Field(default_factory=dict)


class Embeddings(Contract):
    vectors: list[list[float]]
    model: str
    reported_model: str | None = None
    dimensions: int
    usage: dict[str, Any] = Field(default_factory=dict)


class OpenRouter:
    def __init__(
        self, config: OpenRouterConfig, *, transport: httpx.AsyncBaseTransport | None = None
    ):
        self.config = config
        self.transport = transport

    @property
    def capabilities(self):
        return {
            "provider": "openrouter",
            "model": self.config.model,
            "embedding_model": self.config.embedding_model,
            "dimensions": self.config.dimensions,
            "remote": True,
            "sizing": "native_characters_and_utf8_bytes",
        }

    def _admit(self, texts: list[str], model: str, context: ProcessingContext):
        if not context.allow_external_processing or model not in context.allowed_models:
            raise SecurityPolicyError(
                "OpenRouter processing is not permitted for this source/model"
            )
        if (
            sum(len(t) for t in texts) > self.config.max_input_chars
            or sum(len(t.encode("utf-8")) for t in texts) > self.config.max_input_bytes
        ):
            raise ResourceLimitError("Model request exceeds native character/byte budget")

    def _routing(self):
        routing = {"require_parameters": True, "allow_fallbacks": False, "data_collection": "deny"}
        if self.config.upstream_providers:
            routing["only"] = self.config.upstream_providers
        return routing

    async def _post(self, endpoint: str, body: dict):
        headers = {
            "Authorization": f"Bearer {self.config.api_key.get_secret_value()}",
            "Content-Type": "application/json",
            "X-Title": "Knowledge Docs",
        }
        async with httpx.AsyncClient(
            base_url="https://openrouter.ai/api/v1/",
            headers=headers,
            timeout=self.config.timeout_seconds,
            transport=self.transport,
            follow_redirects=False,
        ) as client:
            for attempt in range(self.config.max_attempts):
                # A retry is another disclosure. Operation-scoped context is
                # reauthorized by the runtime, including after Retry-After.
                from ..runtime.disclosure import attempt_admission

                admission = attempt_admission.get()
                if admission:
                    admission()
                try:
                    response = await client.post(endpoint, json=body)
                except httpx.TransportError as exc:
                    if attempt + 1 == self.config.max_attempts:
                        raise AdapterError(
                            "OpenRouter transport unavailable", stage="model"
                        ) from exc
                    await asyncio.sleep(min(2**attempt, 4))
                    continue
                if (
                    response.status_code in (429, 500, 502, 503, 504)
                    and attempt + 1 < self.config.max_attempts
                ):
                    await asyncio.sleep(min(2**attempt, 4))
                    continue
                if response.status_code >= 400:
                    error = AdapterError(
                        "OpenRouter rejected the request",
                        stage="model",
                        details={"http_status": response.status_code},
                    )
                    error.retryable = response.status_code in (429, 500, 502, 503, 504)
                    raise error
                try:
                    payload = response.json()
                except ValueError as exc:
                    raise ValidationFailure("OpenRouter returned invalid JSON") from exc
                if "error" in payload:
                    raise AdapterError("OpenRouter returned a provider error", stage="model")
                return payload
        raise AdapterError("OpenRouter request did not complete")

    async def complete_json(
        self, system: str, user: str, schema: dict, *, context: ProcessingContext
    ) -> Completion:
        wire_schema = strict_response_schema(schema)
        self._admit(
            [system, user, json.dumps(wire_schema, ensure_ascii=False)], self.config.model, context
        )
        payload = await self._post(
            "chat/completions",
            {
                "model": self.config.model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "knowledge_output",
                        "strict": True,
                        "schema": wire_schema,
                    },
                },
                "max_completion_tokens": self.config.max_completion_tokens,
                "temperature": 0,
                "provider": self._routing(),
            },
        )
        try:
            choice = payload["choices"][0]
            if choice.get("finish_reason") != "stop":
                raise ValidationFailure(
                    "Model output did not complete; no partial assertions accepted"
                )
            content = json.loads(choice["message"]["content"])
            if not isinstance(content, dict):
                raise ValueError("Expected JSON object")
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ValidationFailure("Model output is not a valid structured object") from exc
        return Completion(
            content=content,
            model=payload.get("model", self.config.model),
            request_id=payload.get("id"),
            usage=payload.get("usage", {}),
        )

    async def embed_documents(self, texts: list[str], *, context: ProcessingContext) -> Embeddings:
        model = self.config.embedding_model
        if not model:
            raise ValidationFailure("No OpenRouter embedding model configured")
        if not texts:
            raise ValidationFailure("Embedding batch must not be empty")
        self._admit(texts, model, context)
        body = {
            "model": model,
            "input": texts,
            "encoding_format": "float",
            "provider": self._routing(),
        }
        if self.config.dimensions:
            body["dimensions"] = self.config.dimensions
        payload = await self._post("embeddings", body)
        reported_model = payload.get("model")
        # OpenRouter's live OpenAI response can retain the upstream model name.
        # Normalize only this explicitly qualified alias, never arbitrary suffixes
        # or vendors. Preserve the original name in accepted immutable artifacts.
        aliases = {"openai/text-embedding-3-small": {"text-embedding-3-small"}}
        if (
            reported_model is not None
            and reported_model != model
            and (
                not isinstance(reported_model, str)
                or reported_model not in aliases.get(model, set())
            )
        ):
            raise ValidationFailure("Embedding response model differs from the pinned model")
        try:
            rows = sorted(payload["data"], key=lambda row: row["index"])
            if [r["index"] for r in rows] != list(range(len(texts))):
                raise ValueError("Embedding indices do not match inputs")
            vectors = [[float(n) for n in r["embedding"]] for r in rows]
            dimensions = self.config.dimensions or len(vectors[0])
            if dimensions < 1 or any(
                len(v) != dimensions or any(not math.isfinite(n) for n in v) for v in vectors
            ):
                raise ValueError("Invalid embedding dimensions or numeric values")
        except (KeyError, ValueError, TypeError, IndexError) as exc:
            raise ValidationFailure(
                "Embedding response violates the configured vector contract"
            ) from exc
        return Embeddings(
            vectors=vectors,
            model=model,
            reported_model=reported_model,
            dimensions=dimensions,
            usage=payload.get("usage", {}),
        )

    async def embed_query(self, text: str, *, context: ProcessingContext) -> Embeddings:
        return await self.embed_documents([text], context=context)
