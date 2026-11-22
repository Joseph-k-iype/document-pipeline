"""Small native HTTP adapters; no local embedding model or tokenizer imports."""

import importlib
from typing import Protocol

from monitoring_audit.attempts import capture_http_response, capture_payload

from .errors import CapabilityUnavailableError, ProviderError


class EmbeddingProvider(Protocol):
    def discover(self, *, timeout: float) -> dict: ...
    async def adiscover(self, *, timeout: float) -> dict: ...
    def embed(self, texts, *, purpose: str, timeout: float) -> dict: ...
    async def aembed(self, texts, *, purpose: str, timeout: float) -> dict: ...


class HTTPProvider:
    """OpenRouter or a LiteLLM/OpenAI-compatible gateway, without the LiteLLM SDK.

    Transport injection supports local HTTP conformance tests. Each method makes
    exactly one attempt; the client owns deadlines, audit, policy, and retries.
    """

    def __init__(self, config, *, transport=None, async_transport=None):
        self.config = config
        self.transport = transport
        self.async_transport = async_transport if async_transport is not None else transport
        try:
            self._httpx = importlib.import_module("httpx")
        except ImportError:
            raise CapabilityUnavailableError(
                "Install chunk-embed[http] for HTTP embeddings", stage="initialization"
            ) from None

    def _url(self, discovery=False):
        path = (
            ("embeddings/models" if self.config.provider == "openrouter" else "models")
            if discovery
            else "embeddings"
        )
        return self.config.base_url.rstrip("/") + "/" + path

    def _headers(self):
        headers = {"Content-Type": "application/json"}
        if self.config.api_key:
            headers["Authorization"] = "Bearer " + self.config.api_key
        return headers

    def _body(self, texts, purpose):
        body = {"model": self.config.model, "input": texts, "encoding_format": "float"}
        if self.config.dimensions is not None:
            body["dimensions"] = self.config.dimensions
        if purpose in self.config.input_type_mapping:
            body["input_type"] = self.config.input_type_mapping[purpose]
        if self.config.provider == "openrouter":
            body["provider"] = {
                "require_parameters": True,
                "allow_fallbacks": False,
                "data_collection": "deny",
            }
        return body

    def request_metadata(self, *, texts, purpose, discovery=False):
        request = self._httpx.Request(
            "GET" if discovery else "POST",
            self._url(discovery),
            **({} if discovery else {"json": self._body(texts, purpose)}),
        )
        return {"request_bytes": len(request.content)}

    def _parse(self, response):
        if response.status_code < 200 or response.status_code >= 300:
            error = ProviderError(
                "Embedding service request failed",
                stage="provider",
                details={
                    "status_code": response.status_code,
                    "retry_after": response.headers.get("Retry-After"),
                    "http": {
                        "request_bytes": len(response.request.content),
                        "response_bytes": len(response.content),
                        "provider_request_id": response.headers.get("x-request-id"),
                    },
                },
            )
            error.retryable = response.status_code in (429, 502, 503, 504)
            raise error
        try:
            value = response.json()
        except (ValueError, TypeError):
            raise ProviderError(
                "Embedding service returned invalid JSON", stage="provider"
            ) from None
        if not isinstance(value, dict):
            raise ProviderError("Embedding service returned invalid response", stage="provider")
        if self.config.provider == "openrouter" and isinstance(value.get("usage"), dict):
            # OpenRouter includes billing flags and structured details alongside
            # numeric measurements. The protected HTTP capture retains them;
            # the typed SDK usage mapping contains measurements only.
            metadata = {
                "is_byok",
                "cost_details",
                "prompt_tokens_details",
                "completion_tokens_details",
            }
            value["usage"] = {
                key: item for key, item in value["usage"].items() if key not in metadata
            }
        value["_sdk_http"] = {
            "request_bytes": len(response.request.content),
            "response_bytes": len(response.content),
            "provider_request_id": response.headers.get("x-request-id") or value.get("id"),
        }
        return value

    def _request(self, *, discovery, texts=None, purpose=None, timeout):
        try:
            with self._httpx.Client(transport=self.transport, follow_redirects=False) as client:
                response = client.request(
                    "GET" if discovery else "POST",
                    self._url(discovery),
                    headers=self._headers(),
                    timeout=timeout,
                    **({} if discovery else {"json": self._body(texts, purpose)}),
                )
            return self._parse(response)
        except self._httpx.TransportError:
            error = ProviderError(
                "Embedding service transport failed",
                stage="provider",
                details={"remote_outcome": "unknown"},
            )
            error.retryable = True
            raise error from None

    async def _arequest(self, *, discovery, texts=None, purpose=None, timeout):
        try:
            async with self._httpx.AsyncClient(
                transport=self.async_transport, follow_redirects=False
            ) as client:
                request = client.build_request(
                    "GET" if discovery else "POST",
                    self._url(discovery),
                    headers=self._headers(),
                    timeout=timeout,
                    **({} if discovery else {"json": self._body(texts, purpose)}),
                )
                await capture_payload("request.http", request.content)
                response = await capture_http_response(await client.send(request, stream=True))
            return self._parse(response)
        except self._httpx.TransportError:
            error = ProviderError(
                "Embedding service transport failed",
                stage="provider",
                details={"remote_outcome": "unknown"},
            )
            error.retryable = True
            raise error from None

    def discover(self, *, timeout):
        return self._request(discovery=True, timeout=timeout)

    async def adiscover(self, *, timeout):
        return await self._arequest(discovery=True, timeout=timeout)

    def embed(self, texts, *, purpose, timeout):
        return self._request(discovery=False, texts=texts, purpose=purpose, timeout=timeout)

    async def aembed(self, texts, *, purpose, timeout):
        return await self._arequest(discovery=False, texts=texts, purpose=purpose, timeout=timeout)


OpenRouterProvider = HTTPProvider
LiteLLMGatewayProvider = HTTPProvider
