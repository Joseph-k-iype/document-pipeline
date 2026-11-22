import httpx
import pytest
from chunk_embed.embeddings import EmbeddingClient, EmbeddingConfig
from chunk_embed.governance import GovernancePolicy
from chunk_embed.providers import HTTPProvider


class Observer:
    def __init__(self, limit=100):
        self.limit = limit
        self.attempts = []
        self.results = []
        self.payloads = []

    async def before_attempt(self, info):
        if len(self.attempts) >= self.limit:
            raise RuntimeError("budget denied")
        self.attempts.append(info)
        return str(len(self.attempts))

    async def after_attempt(self, attempt_id, *, response=None, error=None):
        self.results.append((attempt_id, response, error))

    async def capture(self, attempt_id, kind, payload):
        self.payloads.append((attempt_id, kind, payload))


def client(handle, **kwargs):
    config = EmbeddingConfig(dimensions=2, **kwargs)
    return EmbeddingClient(
        config,
        provider=HTTPProvider(config, transport=httpx.MockTransport(handle)),
        policy=GovernancePolicy(remote_processing_consent=True),
    )


def success(request):
    return httpx.Response(
        200,
        json={"model": "text-embedding-3-small", "data": [{"index": 0, "embedding": [1.0, 2.0]}]},
    )


@pytest.mark.asyncio
async def test_budget_counts_discovery_and_each_embedding_retry_without_double_count():
    from monitoring_audit.attempts import AttemptHookError, attempt_scope

    requests = []

    def handle(request):
        requests.append(request)
        return (
            httpx.Response(200, json={"data": []})
            if request.method == "GET"
            else httpx.Response(
                503, content=b'{"error":"private remote body"}', headers={"Retry-After": "0"}
            )
        )

    observer = Observer(limit=2)
    instance = client(handle, api_key="private-api-key", max_attempts=3)
    with attempt_scope(observer):
        await instance._adiscover()
        with pytest.raises(AttemptHookError):
            await instance.aembed_query("private source text")
    assert len(requests) == len(observer.attempts) == len(observer.results) == 2
    assert [info["stage"] for info in observer.attempts] == ["model_discovery", "embedding"]
    assert ("1", "request.http", b"") in observer.payloads
    assert ("2", "request.http", requests[1].content) in observer.payloads
    assert ("2", "response.http", b'{"error":"private remote body"}') in observer.payloads
    assert "private-api-key" not in str(observer.payloads)
    assert "private source text" not in str(observer.attempts)
    assert "private remote body" not in str(observer.results)


@pytest.mark.asyncio
async def test_custom_provider_capture_and_sync_bridge_context_propagation():
    from monitoring_audit.attempts import attempt_scope

    class Provider:
        async def aembed(self, texts, *, purpose, timeout):
            return {
                "model": "text-embedding-3-small",
                "data": [{"index": 0, "embedding": [1.0, 2.0]}],
            }

    instance = EmbeddingClient(
        EmbeddingConfig(dimensions=2),
        provider=Provider(),
        policy=GovernancePolicy(remote_processing_consent=True),
    )
    observer = Observer()
    with attempt_scope(observer):
        result = instance.embed_query("exact query")
    assert result.vectors == [[1.0, 2.0]]
    assert len(observer.attempts) == len(observer.results) == 1
    assert (
        "1",
        "request.normalized",
        {"texts": ["exact query"], "purpose": "query", "discovery": False},
    ) in observer.payloads
    assert any(kind == "response.normalized" for _, kind, _ in observer.payloads)
    assert instance.embed_query("unobserved").vectors == [[1.0, 2.0]]
    assert len(observer.attempts) == 1


@pytest.mark.asyncio
async def test_consent_denial_has_no_observer_attempt():
    from chunk_embed.errors import GovernanceError
    from monitoring_audit.attempts import attempt_scope

    observer = Observer()
    instance = client(success)
    instance.policy = GovernancePolicy(remote_processing_consent=False)
    with attempt_scope(observer), pytest.raises(GovernanceError):
        await instance.aembed_query("evidence")
    assert observer.attempts == []


@pytest.mark.asyncio
async def test_observer_capture_failure_does_not_retry_or_silently_fallback_discovery():
    from chunk_embed.errors import ProviderError
    from monitoring_audit.attempts import AttemptHookError, attempt_scope

    class Failing(Observer):
        async def capture(self, *args):
            error = ProviderError("observer is unavailable")
            error.retryable = True
            raise error

    requests = []
    instance = client(lambda request: requests.append(request) or success(request))
    observer = Failing()
    with attempt_scope(observer), pytest.raises(AttemptHookError):
        await instance._adiscover()
    assert requests == []
    assert len(observer.attempts) == len(observer.results) == 1


@pytest.mark.asyncio
async def test_interrupted_embedding_captures_partial_visible_body():
    from chunk_embed.errors import ProviderError
    from monitoring_audit.attempts import attempt_scope

    class Interrupted(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"data":['
            raise httpx.ReadError("private transport failure")

    observer = Observer()
    instance = client(lambda request: httpx.Response(200, stream=Interrupted()), max_attempts=1)
    with attempt_scope(observer), pytest.raises(ProviderError):
        await instance.aembed_query("private input")
    assert ("1", "response.http.partial", b'{"data":[') in observer.payloads
    assert observer.results[0][-1]["outcome"] == "unknown"
    assert "private" not in str(observer.results)


@pytest.mark.asyncio
async def test_embedding_retry_completes_with_matching_attempt_outcomes():
    from monitoring_audit.attempts import attempt_scope

    requests = []

    def handle(request):
        requests.append(request)
        return (
            httpx.Response(429, headers={"Retry-After": "0"}, content=b"rate limited")
            if len(requests) == 1
            else success(request)
        )

    observer = Observer()
    with attempt_scope(observer):
        result = await client(handle).aembed_query("exact query")
    assert result.vectors == [[1.0, 2.0]]
    assert len(requests) == len(observer.attempts) == len(observer.results) == 2
    assert observer.results[0][-1]["outcome"] == "failed"
    assert observer.results[1][1] == {"status": "complete"}


@pytest.mark.asyncio
async def test_shared_remaining_deadline_bounds_actual_embedding_wait():
    import asyncio

    from chunk_embed.errors import ResourceLimitError
    from monitoring_audit.attempts import attempt_scope

    class TimedObserver(Observer):
        def remaining_seconds(self):
            return 0.01

    seen_timeouts = []

    class Provider:
        async def aembed(self, texts, *, purpose, timeout):
            seen_timeouts.append(timeout)
            await asyncio.Event().wait()

    instance = EmbeddingClient(
        EmbeddingConfig(dimensions=2),
        provider=Provider(),
        policy=GovernancePolicy(remote_processing_consent=True),
    )
    observer = TimedObserver()
    with attempt_scope(observer), pytest.raises(ResourceLimitError):
        await instance.aembed_query("evidence")
    assert seen_timeouts == [0.01]
    assert observer.results[0][-1] == {
        "type": "TimeoutError",
        "outcome": "unknown",
        "timeout": True,
    }
