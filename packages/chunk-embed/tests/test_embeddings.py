import asyncio
import json

import httpx
import pytest
from chunk_embed.embeddings import EmbeddingClient, EmbeddingConfig, EmbeddingInput
from chunk_embed.errors import ProviderError, ResourceLimitError, ValidationFailure
from chunk_embed.governance import GovernancePolicy
from chunk_embed.providers import HTTPProvider
from postgres_test_support import postgres_test_url


def client(handle, **kwargs):
    config = EmbeddingConfig(dimensions=2, **kwargs)
    return EmbeddingClient(
        config,
        provider=HTTPProvider(config, transport=httpx.MockTransport(handle)),
        policy=GovernancePolicy(remote_processing_consent=True),
    )


def response(request):
    body = json.loads(request.content)
    return httpx.Response(
        200,
        json={
            "model": "text-embedding-3-small",
            "data": [
                {"index": i, "embedding": [float(i + 1), 1.0]} for i, _ in enumerate(body["input"])
            ],
            "usage": {"prompt_tokens": 5},
        },
    )


def test_batches_preserve_source_item_mapping_and_usage():
    c = client(response, batch_size=1)
    result = c.embed_documents(
        [EmbeddingInput("a", chunk_id="c1"), EmbeddingInput("b", chunk_id="c2")]
    )
    assert result.vectors == [[1.0, 1.0], [1.0, 1.0]]
    assert [i["chunk_id"] for i in result.items] == ["c1", "c2"]
    assert result.usage["prompt_tokens"] == 10
    assert result.reported_model == "text-embedding-3-small"


def test_embedding_preserves_partial_upstream_completeness():
    from chunk_embed.provenance import ProvenanceBundle

    result = client(response).embed_documents(
        [
            EmbeddingInput(
                "a",
                provenance=ProvenanceBundle(
                    completeness="partial", missing_source_ids=("missing-source",)
                ),
            )
        ]
    )
    assert result.provenance.completeness == "partial"
    assert result.provenance.missing_source_ids == ("missing-source",)


def test_embedding_rejects_all_input_history_before_importing_any_conflicting_batch():
    from chunk_embed.errors import ConflictError
    from chunk_embed.provenance import AuditEvent, DataSource, ProvenanceBundle

    event = AuditEvent(id="same-event", event_type="original", run_id="producer")
    first = ProvenanceBundle(
        records=(DataSource(id="unaccepted-source", kind="file"),), events=(event,)
    )
    second = ProvenanceBundle(events=(event.model_copy(update={"event_type": "changed"}),))
    with pytest.raises(ConflictError) as failure:
        client(response).embed_documents(
            [EmbeddingInput("a", provenance=first), EmbeddingInput("b", provenance=second)]
        )
    bundle = failure.value.provenance
    assert bundle.status == "failed"
    assert not bundle.data_sources
    assert all(item.id != "same-event" for item in bundle.events)
    assert not bundle.external_service_calls


@pytest.mark.parametrize(
    "data",
    [
        [{"index": 0, "embedding": [True, 1.0]}],
        [{"index": 0, "embedding": [0.0, 0.0]}],
        [{"index": 0, "embedding": [float("nan"), 1.0]}],
        [{"index": 0, "embedding": [1.0]}],
        [{"index": 1, "embedding": [1.0, 1.0]}],
        [],
    ],
)
def test_invalid_provider_vectors_are_rejected(data):
    c = client(
        lambda r: (
            httpx.Response(200, json={"model": "text-embedding-3-small", "data": data})
            if not any(isinstance(v, float) and v != v for d in data for v in d["embedding"])
            else httpx.Response(
                200,
                content=b'{"model":"text-embedding-3-small","data":[{"index":0,"embedding":[NaN,1]}]}',
            )
        )
    )
    with pytest.raises((ValidationFailure, ProviderError)):
        c.embed_query("a")


def test_unknown_dimensions_pin_first_real_result_and_reject_change():
    config = EmbeddingConfig(dimensions=None)
    sizes = iter([2, 3])

    def handle(r):
        return httpx.Response(
            200,
            json={
                "model": "text-embedding-3-small",
                "data": [{"index": 0, "embedding": [1.0] * next(sizes)}],
            },
        )

    c = EmbeddingClient(
        config,
        provider=HTTPProvider(config, transport=httpx.MockTransport(handle)),
        policy=GovernancePolicy(remote_processing_consent=True),
    )
    assert c.embed_query("a").dimensions == 2
    with pytest.raises(ValidationFailure):
        c.embed_query("b")


def test_item_over_budget_never_reaches_provider():
    seen = []
    c = client(lambda r: seen.append(r) or response(r), max_request_chars=2)
    with pytest.raises(ResourceLimitError):
        c.embed_query("long")
    assert seen == []


def test_discovery_does_not_choose_different_catalog_model():
    seen = []

    def handle(r):
        seen.append(r)
        return (
            httpx.Response(200, json={"data": [{"id": "some-other-model", "dimensions": 9}]})
            if r.method == "GET"
            else response(r)
        )

    config = EmbeddingConfig(dimensions=2)
    c = EmbeddingClient.from_config(
        config,
        provider=HTTPProvider(config, transport=httpx.MockTransport(handle)),
        policy=GovernancePolicy(remote_processing_consent=True),
    )
    assert c.embed_query("a").model == "openai/text-embedding-3-small"
    assert [r.method for r in seen] == ["GET", "POST"]


@pytest.mark.asyncio
async def test_async_batches_bounded_and_match_sync_output():
    c = client(response, batch_size=1, concurrency=2)
    result = await c.aembed_documents(["a", "b", "c"])
    assert result.vectors == [[1.0, 1.0]] * 3


def test_model_mismatch_never_accepted():
    c = client(
        lambda r: httpx.Response(
            200, json={"model": "different", "data": [{"index": 0, "embedding": [1.0, 1.0]}]}
        )
    )
    with pytest.raises(ValidationFailure):
        c.embed_query("a")


def test_retry_attempts_are_audited_without_payloads():
    attempts = []

    def handle(r):
        attempts.append(r)
        return (
            httpx.Response(429, headers={"Retry-After": "0"}) if len(attempts) == 1 else response(r)
        )

    c = client(handle)
    result = c.embed_query("secret payload")
    calls = [r for r in result.provenance.records if r.record_type == "external_service_call"]
    assert len([r for r in calls if r.status == "intent"]) == 2
    assert len([r for r in calls if r.status == "failed"]) == 1
    assert [issue.state for issue in result.provenance.run_issues] == ["open", "recovered"]
    assert result.provenance.run_issues[-1].supersedes_id == result.provenance.run_issues[0].id
    assert "secret payload" not in result.provenance.model_dump_json()
    assert result.profile.dimensions == 2


def test_policy_revoked_after_response_never_returns_or_caches():
    from chunk_embed.cache import MemoryEmbeddingCache
    from chunk_embed.errors import GovernanceError

    allowed = {"value": True}

    def handle(r):
        allowed["value"] = False
        return response(r)

    c = client(handle)
    c.policy = GovernancePolicy(
        remote_processing_consent=True,
        cache_scope="trusted",
        authorizer=lambda **kw: allowed["value"],
    )
    c.cache = MemoryEmbeddingCache()
    with pytest.raises(GovernanceError):
        c.embed_query("a")
    assert len(c.cache._entries) == 0


def test_cache_reuse_records_original_producer_and_new_consumer():
    from chunk_embed.cache import MemoryEmbeddingCache

    count = []
    c = client(lambda r: count.append(r) or response(r))
    c.cache = MemoryEmbeddingCache()
    c.policy = GovernancePolicy(remote_processing_consent=True, cache_scope="host-scoped")
    first = c.embed_query("a")
    second = c.embed_query("a")
    document = c.embed_documents(["a"])
    assert len(count) == 2
    assert second.items[0]["producer_run_id"] == first.provenance.context.run_id
    assert second.items[0]["consuming_run_id"] != first.provenance.context.run_id
    assert second.items[0]["cache_hit"]
    assert not document.items[0]["cache_hit"]


def test_durable_intent_is_checkpointed_before_http_and_failure_stops_send():
    from chunk_embed.errors import AuditPersistenceError

    seen = []

    class Sink:
        durable = True

        def append(self, bundle):
            raise RuntimeError("storage unavailable")

    c = client(lambda r: seen.append(r) or response(r), require_durable_audit=True)
    with pytest.raises(AuditPersistenceError):
        c.embed_query("a", sink=Sink())
    assert seen == []


def test_discovery_error_requires_complete_profile():
    from chunk_embed.errors import ConfigurationError

    config = EmbeddingConfig(max_attempts=1)
    provider = HTTPProvider(config, transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    with pytest.raises(ConfigurationError):
        EmbeddingClient.from_config(
            config, provider=provider, policy=GovernancePolicy(remote_processing_consent=True)
        )
    config = EmbeddingConfig(dimensions=2, max_attempts=1)
    c = EmbeddingClient.from_config(
        config,
        provider=HTTPProvider(config, transport=httpx.MockTransport(lambda r: httpx.Response(503))),
        policy=GovernancePolicy(remote_processing_consent=True),
    )
    assert "model_discovery_unavailable_using_configured_profile" in c.diagnostics


@pytest.mark.asyncio
async def test_async_cancellation_cancels_all_inflight_batches():
    started = asyncio.Event()
    active = set()
    cancelled = []

    class Provider:
        async def aembed(self, texts, **kw):
            active.add(texts[0])
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                active.remove(texts[0])
                cancelled.append(texts[0])

    c = EmbeddingClient(
        EmbeddingConfig(dimensions=2, batch_size=1, concurrency=2),
        provider=Provider(),
        policy=GovernancePolicy(remote_processing_consent=True),
    )
    task = asyncio.create_task(c.aembed_documents(["a", "b", "c"]))
    await started.wait()
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert active == set()
    assert len(cancelled) <= 2


def test_malformed_first_batch_stops_later_outbound_batches():
    seen = []

    def handle(r):
        seen.append(r)
        return httpx.Response(200, json={"model": "text-embedding-3-small", "data": []})

    c = client(handle, batch_size=1, concurrency=1)
    with pytest.raises(ValidationFailure):
        c.embed_documents(["a", "b", "c"])
    assert len(seen) == 1


def test_unaccepted_operation_does_not_pin_dimensions():
    from chunk_embed.errors import AuditPersistenceError

    class Sink:
        durable = True

        def append(self, bundle):
            if any(e.event_type == "embedding_operation_accepted" for e in bundle.events):
                raise RuntimeError("failed acceptance")

    config = EmbeddingConfig()
    c = EmbeddingClient(
        config,
        provider=HTTPProvider(config, transport=httpx.MockTransport(response)),
        policy=GovernancePolicy(remote_processing_consent=True),
    )
    with pytest.raises(AuditPersistenceError):
        c.embed_query("a", sink=Sink())
    assert c.capabilities["dimensions"] is None


def test_upstream_provenance_is_preserved_without_overriding_consumer_context():
    from chunk_embed.audit import AuditSession
    from chunk_embed.provenance import ExecutionContext, SourceObject

    source = AuditSession(ExecutionContext(tenant_id="tenant", run_id="original"))
    source.record(
        SourceObject(id="src_v1", source_id="source", logical_object_id="doc", version="1")
    )
    source.event("source_observed", subject_id="src_v1")
    upstream = source.finish()
    c = client(response)
    context = ExecutionContext(tenant_id="tenant", run_id="consumer")
    result = c.embed_query(
        EmbeddingInput("a", source_object_version_id="src_v1", provenance=upstream), context=context
    )
    assert result.provenance.context == context
    assert any(r.id == "src_v1" for r in result.provenance.records)
    assert any(e.run_id == upstream.context.run_id for e in result.provenance.events)
    assert any(
        e.parent_id == "src_v1" and e.relation == "embedded_from" for e in result.provenance.edges
    )


def test_staged_byte_mismatch_blocks_outbound_attempt_and_preserves_evidence():
    from chunk_embed.errors import GovernanceError
    from chunk_embed.provenance import ProvenanceBundle, StagedObject

    staged = StagedObject(source_object_id="src", expected_sha256="a" * 64, actual_sha256="b" * 64)
    upstream = ProvenanceBundle(records=(staged,))
    seen = []
    c = client(lambda r: seen.append(r) or response(r))
    with pytest.raises(GovernanceError):
        c.embed_query(EmbeddingInput("a", provenance=upstream))
    assert seen == []
    assert upstream.records[0].verification_status == "mismatch"


def test_transport_uncertainty_is_linked_to_intent_and_retry_mapping():
    calls = []

    def handle(r):
        calls.append(r)
        if len(calls) == 1:
            raise httpx.ReadTimeout("private", request=r)
        result = response(r)
        data = result.json()
        data["id"] = "req_123"
        return httpx.Response(200, json=data)

    c = client(handle, batch_size=1)
    result = c.embed_documents([EmbeddingInput("secret", input_id="input_a", run_item_id="item_a")])
    records = [r for r in result.provenance.records if r.record_type == "external_service_call"]
    intents = [r for r in records if r.status == "intent"]
    unknown = [r for r in records if r.status == "unknown"]
    complete = [r for r in records if r.status == "complete"]
    assert len(unknown) == 1 and len(intents) == 2
    assert intents[0].request_bytes > 0
    assert intents[0].attempt_id and intents[1].attempt_id
    assert intents[0].attempt_id != intents[1].attempt_id
    assert unknown[0].attempt_id == intents[0].attempt_id
    assert complete[0].attempt_id == intents[1].attempt_id
    item = next(r for r in result.provenance.records if r.record_type == "run_item")
    assert set(item.attempt_ids) == {intents[0].attempt_id, intents[1].attempt_id}
    assert intents[1].retry_of_call_id == intents[0].id
    assert unknown[0].request_id == intents[0].id
    assert complete[0].request_id == intents[1].id
    assert complete[0].provider_request_id == "req_123"
    assert complete[0].request_bytes > 0 and complete[0].response_bytes > 0
    assert complete[0].usage["prompt_tokens"] == 5
    assert complete[0].started_at <= complete[0].completed_at
    assert intents[0].input_ids == ("input_a",) and intents[0].run_item_ids == ("item_a",)
    assert any(
        e.parent_id == intents[0].id and e.child_id == unknown[0].id
        for e in result.provenance.edges
    )
    assert result.schema_version == "1.0"
    assert result.representation_fingerprint == result.profile.profile_id
    assert "api_key" not in result.resolved_config


def test_implicit_constructor_context_creates_distinct_child_runs():
    from chunk_embed.audit import MemoryAuditSink
    from chunk_embed.provenance import ExecutionContext

    context = ExecutionContext(tenant_id="t", actor_id="actor")
    config = EmbeddingConfig(dimensions=2)
    c = EmbeddingClient.from_config(
        config,
        context=context,
        sink=MemoryAuditSink(),
        provider=HTTPProvider(
            config,
            transport=httpx.MockTransport(
                lambda r: (
                    httpx.Response(200, json={"data": []}) if r.method == "GET" else response(r)
                )
            ),
        ),
        policy=GovernancePolicy(remote_processing_consent=True),
    )
    first = c.embed_query("a")
    second = c.embed_query("b")
    assert (
        len(
            {
                context.run_id,
                c.discovery_provenance.context.run_id,
                first.provenance.context.run_id,
                second.provenance.context.run_id,
            }
        )
        == 4
    )
    assert first.provenance.context.parent_run_id == context.run_id
    assert first.provenance.context.tenant_id == "t"
    assert first.provenance.context.ingestion_id == context.ingestion_id


def test_sync_uses_cancellable_async_http_for_total_deadline():
    import time

    async def handle(r):
        await asyncio.sleep(0.5)
        return response(r)

    config = EmbeddingConfig(dimensions=2, deadline_seconds=0.04, max_attempts=1)
    c = EmbeddingClient(
        config,
        provider=HTTPProvider(config, async_transport=httpx.MockTransport(handle)),
        policy=GovernancePolicy(remote_processing_consent=True),
    )
    started = time.monotonic()
    with pytest.raises(ResourceLimitError) as error:
        c.embed_query("a")
    assert time.monotonic() - started < 0.3
    outcomes = [
        r
        for r in error.value.provenance.records
        if r.record_type == "external_service_call" and r.status != "intent"
    ]
    assert outcomes[0].status == "unknown"


def test_sync_total_deadline_cancels_trickling_http_body():
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_response(200)
            self.send_header("Content-Length", "1000")
            self.end_headers()
            for _ in range(1000):
                try:
                    self.wfile.write(b" ")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    return
                time.sleep(0.01)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()
    try:
        c = EmbeddingClient(
            EmbeddingConfig(
                provider="gateway",
                model="fixture",
                base_url=f"http://127.0.0.1:{server.server_port}/v1",
                deadline_seconds=0.12,
            ),
            policy=GovernancePolicy(remote_processing_consent=True),
        )
        started = time.monotonic()
        with pytest.raises(ResourceLimitError) as failure:
            c.embed_query("hello")
        assert time.monotonic() - started < 0.5
        assert any(
            r.status == "unknown"
            for r in failure.value.provenance.records
            if r.record_type == "external_service_call"
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=1)


@pytest.mark.asyncio
async def test_factory_template_context_can_be_reused_with_transactional_sink():
    from uuid import uuid4

    sa = pytest.importorskip("sqlalchemy")
    from chunk_embed.postgres import PostgresAuditSink
    from chunk_embed.provenance import ExecutionContext

    url = postgres_test_url()
    engine = sa.create_engine(url)
    tenant = "factory-" + str(uuid4())
    sink = PostgresAuditSink(engine=engine, tenant_id=tenant)
    sink.initialize()
    try:
        config = EmbeddingConfig(dimensions=2)
        provider = HTTPProvider(
            config,
            transport=httpx.MockTransport(
                lambda r: (
                    httpx.Response(200, json={"data": []}) if r.method == "GET" else response(r)
                )
            ),
        )
        template = ExecutionContext(tenant_id=tenant, actor_id="fixture")
        c = await EmbeddingClient.afrom_config(
            config,
            provider=provider,
            context=template,
            sink=sink,
            policy=GovernancePolicy(remote_processing_consent=True),
        )
        first = await c.aembed_query("a")
        second = await c.aembed_query("b")
        assert first.provenance.context.parent_run_id == template.run_id
        assert first.provenance.context.run_id != second.provenance.context.run_id
        with engine.connect() as connection:
            rows = connection.execute(
                sa.text("SELECT status FROM chunk_embed_runs WHERE tenant_id=:tenant"),
                {"tenant": tenant},
            ).all()
        assert len(rows) == 3 and all(row[0] == "complete" for row in rows)
    finally:
        engine.dispose()


@pytest.mark.parametrize("upstream_parent", [False, True])
def test_shared_parent_run_item_preserves_record_and_groups_new_outputs(upstream_parent):
    from chunk_embed.provenance import ProvenanceBundle, RunItem

    parent = RunItem(
        id="parent-item",
        run_id="source-run",
        item_id="source",
        status="complete",
        output_ids=("prior-chunks",),
    )
    upstream = ProvenanceBundle(records=(parent,)) if upstream_parent else None
    c = client(response, batch_size=1)
    result = c.embed_documents(
        [
            EmbeddingInput(
                "first",
                input_id="a",
                run_item_id="parent-item",
                chunk_id="chunk-a",
                provenance=upstream,
            ),
            EmbeddingInput(
                "second",
                input_id="b",
                run_item_id="parent-item",
                chunk_id="chunk-b",
                provenance=upstream,
            ),
        ]
    )
    assert [mapping["run_item_id"] for mapping in result.items] == ["parent-item", "parent-item"]
    outputs = [mapping["embedding_id"] for mapping in result.items]
    assert len(set(outputs)) == 2
    run_items = [record for record in result.provenance.records if record.record_type == "run_item"]
    assert len(run_items) == 1
    if upstream_parent:
        assert run_items[0] == parent
    else:
        assert run_items[0].output_ids == tuple(outputs)
        attempts = [
            record.attempt_id
            for record in result.provenance.records
            if record.record_type == "external_service_call" and record.status == "intent"
        ]
        assert set(run_items[0].attempt_ids) == set(attempts)


def test_input_validation_failure_returns_execution_provenance_without_disclosure():
    from chunk_embed.provenance import ExecutionContext

    context = ExecutionContext(run_id="invalid-input-run", ingestion_id="intake")
    c = client(response)
    with pytest.raises(ValidationFailure) as caught:
        c.embed_documents([""], context=context)
    assert caught.value.provenance.context.run_id == "invalid-input-run"
    assert caught.value.provenance.status == "failed"
    assert not caught.value.provenance.external_service_calls
