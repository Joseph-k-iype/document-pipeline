import asyncio
import json

import httpx
import pytest
from entity_extract import ExtractionClient, ExtractionPolicy, HTTPCompletionProvider
from entity_extract.providers import Completion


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


@pytest.mark.asyncio
async def test_shared_budget_counts_sdk_retry_and_captures_exact_failed_http_body(monkeypatch):
    from monitoring_audit.attempts import AttemptHookError, attempt_scope

    monkeypatch.setenv("HOOK_KEY", "private-infrastructure-key")
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(503, content=b'{"error":"private provider failure"}')

    observer = Observer(limit=1)
    provider = HTTPCompletionProvider(
        model="configured", api_key_env="HOOK_KEY", transport=httpx.MockTransport(handle)
    )
    policy = ExtractionPolicy(remote_processing_consent=True, allowed_models=("configured",))
    with attempt_scope(observer), pytest.raises(AttemptHookError):
        await ExtractionClient(
            {"strategy": "llm_joint", "max_attempts": 3}, provider=provider, policy=policy
        ).aextract("Original evidence")
    assert len(requests) == len(observer.attempts) == len(observer.results) == 1
    assert observer.attempts[0]["stage"] == "extract"
    assert ("1", "request.http", requests[0].content) in observer.payloads
    assert ("1", "response.http", b'{"error":"private provider failure"}') in observer.payloads
    assert "Original evidence" not in str(observer.attempts)
    assert "private-infrastructure-key" not in str(observer.payloads)
    assert "private provider failure" not in str(observer.results)


@pytest.mark.asyncio
async def test_custom_provider_normalized_capture_and_no_observer_compatibility():
    from monitoring_audit.attempts import attempt_scope

    class Provider:
        capabilities = {"model": "local", "provider": "fixture", "remote": False}

        async def complete_json(self, system, user, schema, *, context):
            return Completion({"entities": [], "assertions": []}, "local", {})

    client = ExtractionClient({"strategy": "llm_joint"}, provider=Provider())
    observer = Observer()
    with attempt_scope(observer):
        result = await client.aextract("Original evidence")
    assert result.state == "complete"
    assert len(observer.attempts) == len(observer.results) == 1
    request = next(
        payload for _, kind, payload in observer.payloads if kind == "request.normalized"
    )
    assert json.loads(request["user"])["blocks"][0]["text"] == "Original evidence"
    assert next(payload for _, kind, payload in observer.payloads if kind == "response.normalized")[
        "content"
    ] == {"entities": [], "assertions": []}
    assert (await client.aextract("Original evidence")).state == "complete"
    assert len(observer.attempts) == 1


@pytest.mark.asyncio
async def test_remote_consent_denies_before_observer_or_provider():
    from entity_extract.errors import SecurityPolicyError
    from monitoring_audit.attempts import attempt_scope

    observer = Observer()
    provider = HTTPCompletionProvider(model="configured")
    with attempt_scope(observer), pytest.raises(SecurityPolicyError):
        await ExtractionClient({"strategy": "llm_joint"}, provider=provider).aextract("evidence")
    assert observer.attempts == []


@pytest.mark.asyncio
async def test_shared_remaining_deadline_cancels_actual_provider_and_observes_unknown():
    from monitoring_audit.attempts import attempt_scope

    class TimedObserver(Observer):
        def remaining_seconds(self):
            return 0.01

    entered = asyncio.Event()

    class Provider:
        capabilities = {"model": "local", "provider": "fixture", "remote": False}

        async def complete_json(self, *args, **kwargs):
            entered.set()
            await asyncio.Event().wait()

    observer = TimedObserver()
    with attempt_scope(observer), pytest.raises(TimeoutError):
        await ExtractionClient({"strategy": "llm_joint"}, provider=Provider()).aextract("evidence")
    assert entered.is_set()
    assert observer.results[0][-1]["outcome"] == "unknown"


@pytest.mark.asyncio
async def test_hook_failure_is_fatal_even_when_partial_extraction_is_allowed():
    from monitoring_audit.attempts import AttemptHookError, attempt_scope

    observer = Observer(limit=0)
    provider = HTTPCompletionProvider(model="configured")
    policy = ExtractionPolicy(remote_processing_consent=True, allowed_models=("configured",))
    with attempt_scope(observer), pytest.raises(AttemptHookError):
        await ExtractionClient(
            {"strategy": "llm_joint", "allow_partial": True}, provider=provider, policy=policy
        ).aextract("evidence")


@pytest.mark.asyncio
async def test_interrupted_completion_captures_partial_visible_body(monkeypatch):
    from entity_extract.errors import AdapterError
    from monitoring_audit.attempts import attempt_scope

    monkeypatch.setenv("HOOK_KEY", "private-key")

    class Interrupted(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"private":"partial'
            raise httpx.ReadError("private transport failure")

    observer = Observer()
    provider = HTTPCompletionProvider(
        model="configured",
        api_key_env="HOOK_KEY",
        transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=Interrupted())),
    )
    policy = ExtractionPolicy(remote_processing_consent=True, allowed_models=("configured",))
    with attempt_scope(observer), pytest.raises(AdapterError):
        await ExtractionClient(
            {"strategy": "llm_joint", "max_attempts": 1}, provider=provider, policy=policy
        ).aextract("evidence")
    assert ("1", "response.http.partial", b'{"private":"partial') in observer.payloads
    assert observer.results[0][-1]["outcome"] == "unknown"
    assert "private" not in str(observer.results)


@pytest.mark.asyncio
async def test_nested_window_retry_counts_each_actual_invocation():
    from monitoring_audit.attempts import attempt_scope

    class Transient(Exception):
        retryable = True

    class Provider:
        capabilities = {"model": "local", "provider": "fixture", "remote": False}

        def __init__(self):
            self.calls = {}

        async def complete_json(self, system, user, schema, *, context):
            start = json.loads(user)["blocks"][0]["start"]
            self.calls[start] = self.calls.get(start, 0) + 1
            if self.calls[start] == 1:
                raise Transient("private failed provider message")
            return Completion({"entities": [], "assertions": []}, "local", {})

    observer = Observer()
    provider = Provider()
    with attempt_scope(observer):
        result = await ExtractionClient(
            {"strategy": "llm_joint", "window_chars": 128, "concurrency": 2}, provider=provider
        ).aextract("x" * 256)
    assert result.state == "complete"
    assert provider.calls == {0: 2, 128: 2}
    assert len(observer.attempts) == len(observer.results) == 4
    assert sorted(info["attempt"] for info in observer.attempts) == [1, 1, 2, 2]
    assert all(info["remote"] is False for info in observer.attempts)
    assert "private" not in str(observer.results)


@pytest.mark.asyncio
async def test_tool_observation_pairs_without_provider_attempt_admission():
    from monitoring_audit.attempts import attempt_scope, capture_observation

    observer = Observer(limit=0)
    with attempt_scope(observer):
        observation_id = await capture_observation(
            "tool.input", {"tool": "reader", "input": "private input"}
        )
        returned_id = await capture_observation(
            "tool.output",
            {"tool": "reader", "output": "private output"},
            observation_id=observation_id,
        )
    assert observation_id == returned_id
    assert observation_id
    assert [entry[0] for entry in observer.payloads] == [observation_id, observation_id]
    assert observer.attempts == observer.results == []
    assert await capture_observation("tool.input", {"unobserved": True}) is None


class ToolActionProvider:
    capabilities = {"model": "local", "provider": "fixture", "remote": False}

    def __init__(self, action):
        self.action = action
        self.calls = 0

    async def complete_json(self, system, user, schema, *, context):
        self.calls += 1
        stage = json.loads(user)["stage"]
        if stage == "critique":
            content = {
                "actions": [
                    {"action": self.action, "window_index": 0, "query": "private ontology query"}
                ]
            }
        elif stage == "verify":
            content = {"assessments": []}
        else:
            content = {"entities": [], "assertions": []}
        return Completion(content, "local", {})


@pytest.mark.asyncio
async def test_deep_neighbor_reader_captures_actual_returned_original_blocks_without_extra_charge():
    from monitoring_audit.attempts import attempt_scope

    source = "private original source ".ljust(128, "x")
    returned_blocks = []

    class Reader:
        async def read(self, document, *, action, context):
            selected = [
                {
                    "block_id": document.blocks[0].block_id,
                    "start": 0,
                    "text": document.blocks[0].text,
                }
            ]
            returned_blocks.extend(selected)
            return selected

    provider = ToolActionProvider("inspect_neighbor")
    observer = Observer()
    with attempt_scope(observer):
        result = await ExtractionClient(provider=provider, context_reader=Reader()).aextract(source)
    inputs = [
        (identity, body)
        for identity, kind, body in observer.payloads
        if kind == "tool.input" and body["tool"] == "context"
    ]
    assert len(inputs) == 1
    identity, body = inputs[0]
    assert body["input"]["action"].action == "inspect_neighbor"
    assert body["input"]["document"].blocks[0].text == source
    assert (
        identity,
        "tool.output",
        {"tool": "context", "output": returned_blocks},
    ) in observer.payloads
    assert len(observer.attempts) == len(observer.results) == provider.calls == 6
    assert source not in str(observer.attempts)
    assert source not in result.provenance.model_dump_json()


@pytest.mark.asyncio
async def test_deep_ontology_lookup_captures_actual_view_and_query_before_repair():
    from entity_extract.ontology import OntologyManager
    from monitoring_audit.attempts import attempt_scope

    ontology = OntologyManager().import_bundle(
        "@prefix owl: <http://www.w3.org/2002/07/owl#> .\n"
        "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
        '<urn:private:Person> a owl:Class; rdfs:label "private vocabulary label" .',
        syntax="turtle",
    )
    provider = ToolActionProvider("retrieve_terms")
    observer = Observer()
    with attempt_scope(observer):
        result = await ExtractionClient(provider=provider).aextract(
            "private source content", ontology=ontology
        )
    lookups = [
        (identity, body)
        for identity, kind, body in observer.payloads
        if kind == "tool.input" and body["tool"] == "ontology"
    ]
    assert len(lookups) == 2
    identity, body = lookups[1]
    assert body["input"]["query"] == "private ontology query"
    output = next(
        body["output"]
        for seen_id, kind, body in observer.payloads
        if seen_id == identity and kind == "tool.output"
    )
    assert output[0]["terms"][0]["label"] == "private vocabulary label"
    assert "private vocabulary label" in output[1].representation
    assert len(observer.attempts) == provider.calls == 6
    assert "private ontology query" not in str(observer.attempts)
    assert result.state == "complete"


@pytest.mark.asyncio
async def test_planner_and_resolver_capture_complete_exchange_without_extra_attempts():
    from monitoring_audit.attempts import attempt_scope

    class Planner:
        async def plan(self, document, *, windows, context):
            return {"actions": []}

    class Resolver:
        async def propose(self, entities, *, document, context):
            return [{"state": "proposed", "note": "private resolver result"}]

    observer = Observer()
    provider = ToolActionProvider("repair")
    with attempt_scope(observer):
        result = await ExtractionClient(
            {"strategy": "llm_joint"}, provider=provider, planner=Planner(), resolver=Resolver()
        ).aextract("private source")
    tools = {
        body["tool"]: identity for identity, kind, body in observer.payloads if kind == "tool.input"
    }
    assert {"plan", "resolve"} <= tools.keys()
    assert (
        tools["plan"],
        "tool.output",
        {"tool": "plan", "output": {"actions": []}},
    ) in observer.payloads
    assert (
        tools["resolve"],
        "tool.output",
        {"tool": "resolve", "output": [{"state": "proposed", "note": "private resolver result"}]},
    ) in observer.payloads
    assert len(observer.attempts) == provider.calls == 1
    assert result.state == "complete"


@pytest.mark.asyncio
async def test_tool_timeout_has_paired_safe_failure_body_without_provider_charge():
    from entity_extract.errors import ResourceLimitError
    from monitoring_audit.attempts import attempt_scope

    class Planner:
        async def plan(self, *args, **kwargs):
            raise TimeoutError("private failure body")

    observer = Observer()
    with attempt_scope(observer), pytest.raises(ResourceLimitError):
        await ExtractionClient(provider=ToolActionProvider("repair"), planner=Planner()).aextract(
            "private source"
        )
    identity = next(
        identity
        for identity, kind, body in observer.payloads
        if kind == "tool.input" and body["tool"] == "plan"
    )
    failure = next(
        body
        for seen_id, kind, body in observer.payloads
        if seen_id == identity and kind == "tool.error"
    )
    assert failure == {
        "tool": "plan",
        "error": {"type": "TimeoutError", "outcome": "unknown", "timeout": True},
    }
    assert "private failure body" not in str(observer.payloads)
    assert observer.attempts == observer.results == []


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_kind, expected_reads", [("tool.input", 0), ("tool.output", 1)])
async def test_tool_capture_failure_stays_fatal_under_partial_extraction(
    failure_kind, expected_reads
):
    from monitoring_audit.attempts import AttemptHookError, attempt_scope

    class Failing(Observer):
        async def capture(self, attempt_id, kind, payload):
            if kind == failure_kind and payload["tool"] == "context":
                raise PermissionError("private capture failure")
            await super().capture(attempt_id, kind, payload)

    class Reader:
        calls = 0

        async def read(self, document, *, action, context):
            self.calls += 1
            return [
                {
                    "block_id": document.blocks[0].block_id,
                    "start": 0,
                    "text": document.blocks[0].text,
                }
            ]

    observer = Failing()
    reader = Reader()
    with attempt_scope(observer), pytest.raises(AttemptHookError) as failure:
        await ExtractionClient(
            {"allow_partial": True},
            provider=ToolActionProvider("inspect_neighbor"),
            context_reader=reader,
        ).aextract("private source")
    assert failure.value.reason_code == "policy_denied"
    assert reader.calls == expected_reads
    assert "private capture failure" not in str(failure.value)


@pytest.mark.asyncio
async def test_actual_reader_failure_has_paired_safe_tool_diagnostics():
    from monitoring_audit.attempts import attempt_scope

    class Reader:
        async def read(self, *args, **kwargs):
            raise RuntimeError("unique protected reader failure")

    observer = Observer()
    provider = ToolActionProvider("inspect_neighbor")
    with attempt_scope(observer), pytest.raises(RuntimeError):
        await ExtractionClient(provider=provider, context_reader=Reader()).aextract(
            "private source"
        )
    identity = next(
        identity
        for identity, kind, body in observer.payloads
        if kind == "tool.input" and body["tool"] == "context"
    )
    failure = next(
        body
        for seen_id, kind, body in observer.payloads
        if seen_id == identity and kind == "tool.error"
    )
    assert failure == {"tool": "context", "error": {"type": "RuntimeError", "outcome": "failed"}}
    assert "unique protected reader failure" not in str(observer.payloads)
    assert len(observer.attempts) == provider.calls == 4
