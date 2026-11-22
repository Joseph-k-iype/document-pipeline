import httpx
import pytest
from document_parser import ParserClient, ParserConfig, ParserRegistry
from document_parser.adapters.bridge import ParserBridge
from document_parser.native import NativeTextParser
from document_parser.sources import capture
from monitoring_audit.attempts import AttemptHookError, attempt_scope


class Observer:
    def __init__(self):
        self.attempts = []
        self.payloads = []

    async def before_attempt(self, info):
        self.attempts.append(info)
        return str(len(self.attempts))

    async def after_attempt(self, attempt_id, *, response=None, error=None):
        pass

    async def capture(self, attempt_id, kind, payload):
        self.payloads.append((attempt_id, kind, payload))


def source_fixture():
    config = ParserConfig(require_qualified=False)
    payload, source = capture(b"private original source", config, media_type="text/plain")
    return payload, source, config


def test_bound_observer_presence_is_context_local():
    from monitoring_audit.attempts import has_attempt_observer

    assert not has_attempt_observer()
    with attempt_scope(Observer()):
        assert has_attempt_observer()
        with attempt_scope(None):
            assert not has_attempt_observer()
        assert has_attempt_observer()
    assert not has_attempt_observer()


def test_direct_bridge_fails_closed_before_http_when_observed():
    payload, source, config = source_fixture()
    requests = []
    bridge = ParserBridge(
        "native_text",
        "https://bridge.test/parse",
        version="2",
        transport=httpx.MockTransport(
            lambda request: requests.append(request) or httpx.Response(503)
        ),
    )
    observer = Observer()
    with attempt_scope(observer), pytest.raises(AttemptHookError) as failure:
        bridge.parse(payload, source, config)
    assert failure.value.reason_code == "capture_failed"
    assert requests == observer.attempts == observer.payloads == []
    assert "private original source" not in str(failure.value)
    assert bridge.supports_attempt_observer is False


def test_bridge_worker_fails_closed_before_pickle_or_subprocess(monkeypatch):
    from document_parser import workers

    payload, source, config = source_fixture()
    bridge = ParserBridge("docling", "http://127.0.0.1:5001/parse")

    def forbidden(*args, **kwargs):
        raise AssertionError("An unsupported observed bridge reached process setup")

    monkeypatch.setattr(workers.pickle, "dumps", forbidden)
    monkeypatch.setattr(workers.subprocess, "Popen", forbidden)
    with attempt_scope(Observer()), pytest.raises(AttemptHookError) as failure:
        workers.invoke(bridge, payload, source, config, remaining=1)
    assert failure.value.reason_code == "capture_failed"


@pytest.mark.asyncio
async def test_async_parser_cannot_lose_observer_in_thread_or_fallback_to_native(monkeypatch):
    from document_parser import workers

    bridge = ParserBridge("bridge_fixture", "http://127.0.0.1:5001/parse")
    bridge.capabilities = bridge.capabilities.model_copy(update={"formats": ["text/plain"]})
    registry = ParserRegistry(builtins=False)
    registry.register(bridge)
    registry.register(NativeTextParser())
    client = ParserClient(
        {"require_qualified": False, "engine_priority": ("bridge_fixture", "native_text")},
        registry=registry,
    )

    def forbidden(*args, **kwargs):
        raise AssertionError("An observed bridge or its fallback reached subprocess launch")

    monkeypatch.setattr(workers.subprocess, "Popen", forbidden)
    observer = Observer()
    with attempt_scope(observer), pytest.raises(AttemptHookError) as failure:
        await client.aparse(b"private original source", media_type="text/plain")
    assert failure.value.reason_code == "capture_failed"
    assert observer.attempts == []


def test_unobserved_direct_bridge_retains_existing_http_behavior():
    payload, source, config = source_fixture()
    document = NativeTextParser().parse(payload, source, config)
    requests = []
    bridge = ParserBridge(
        "native_text",
        "http://127.0.0.1:5001/parse",
        version="2",
        transport=httpx.MockTransport(
            lambda request: (
                requests.append(request)
                or httpx.Response(200, json=document.model_dump(mode="json"))
            )
        ),
    )
    assert bridge.parse(payload, source, config) == document
    assert len(requests) == 1
    assert payload in requests[0].content


@pytest.mark.asyncio
async def test_observed_native_parser_keeps_worker_isolation_and_no_provider_debit():
    observer = Observer()
    with attempt_scope(observer):
        result = await ParserClient().aparse(b"local native source", media_type="text/plain")
    assert result.document.blocks[0].text == "local native source"
    assert observer.attempts == observer.payloads == []
    assert result.provenance.external_service_calls[0].service == "local_worker:native_text"
