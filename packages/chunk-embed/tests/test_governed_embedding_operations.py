import asyncio
import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from chunk_embed import EmbeddingClient, EmbeddingInput, ExecutionContext, GovernancePolicy
from chunk_embed.audit import MemoryAuditSink
from chunk_embed.errors import GovernanceError, ValidationFailure
from postgres_test_support import postgres_test_url


class Provider:
    def __init__(self):
        self.calls = []

    async def aembed(self, texts, *, purpose, **kwargs):
        self.calls.append((tuple(texts), purpose))
        return {
            "model": "fixture",
            "data": [{"index": i, "embedding": [1.0, float(i + 1)]} for i in range(len(texts))],
        }


def client(*, policy=None, **kwargs):
    return EmbeddingClient(
        {"provider": "gateway", "base_url": "http://fixture/v1", "model": "fixture"},
        provider=Provider(),
        policy=policy,
        **kwargs,
    )


def test_host_consent_resolves_omitted_policy_without_relaxing_explicit_restrictions():
    host = GovernancePolicy(remote_processing_consent=True)
    implicit = client()
    result = implicit.operation(["Source"], host_policy=host).execute()
    assert result.dimensions == 2
    for policy in (
        GovernancePolicy(),
        GovernancePolicy(remote_processing_consent=True, allowed_models=("other",)),
        GovernancePolicy(remote_processing_consent=True, allowed_providers=("openrouter",)),
    ):
        explicit = client(policy=policy)
        with pytest.raises(GovernanceError) as failure:
            explicit.operation(["Source"], host_policy=host).execute()
        assert failure.value.provenance is not None
        assert explicit.provider.calls == []


def test_trusted_host_classification_is_the_value_checked_against_sdk_restrictions():
    c = client(
        policy=GovernancePolicy(
            remote_processing_consent=True,
            allowed_classifications=("internal",),
        )
    )
    result = c.operation(
        ["Source"],
        host_policy=GovernancePolicy(
            remote_processing_consent=True,
            classification="internal",
        ),
    ).execute()
    assert result.dimensions == 2


def test_configured_classification_cannot_relabel_the_trusted_hosts_source():
    c = client(
        policy=GovernancePolicy(
            remote_processing_consent=True,
            classification="public",
            allowed_classifications=("public",),
        )
    )
    with pytest.raises(GovernanceError):
        c.operation(
            ["Source"],
            host_policy=GovernancePolicy(
                remote_processing_consent=True,
                classification="restricted",
            ),
        ).execute()
    assert c.provider.calls == []


def test_host_and_sdk_authorizers_receive_exact_query_inputs_at_each_phase():
    observed = []

    def authorize(**kwargs):
        observed.append((kwargs["purpose"], kwargs["phase"], kwargs["inputs"][0].chunk_id))
        return True

    c = client(policy=GovernancePolicy(remote_processing_consent=True, authorizer=authorize))
    item = EmbeddingInput("Question?", chunk_id="query-source", source_version_id="v1")
    result = c.operation(
        [item],
        purpose="query",
        host_policy=GovernancePolicy(remote_processing_consent=True, authorizer=authorize),
        context=ExecutionContext(tenant_id="trusted", workspace_id="w"),
    ).execute()
    assert c.provider.calls == [(("Question?",), "query")]
    assert result.items[0]["chunk_id"] == "query-source"
    assert result.items[0]["source_version_id"] == "v1"
    assert {phase for _, phase, _ in observed} >= {"admit", "attempt", "accept"}
    assert all(purpose == "query" and chunk == "query-source" for purpose, _, chunk in observed)
    envelope = result.as_envelope()
    assert envelope["provenance"]["context"]["workspace_id"] == "w"
    assert envelope["representation_fingerprint"]
    assert "api_key" not in envelope["resolved_config"]


def test_reuse_is_current_consumer_proof_without_an_external_call():
    c = client(policy=GovernancePolicy(remote_processing_consent=True))
    produced = c.operation(["Source"], context=ExecutionContext(tenant_id="t")).execute()
    consumer = c.operation(["Source"], context=ExecutionContext(tenant_id="t"))
    consumer.authorize()
    proof = consumer.record_reuse("accepted-1", producer_provenance=produced.provenance)
    assert len(c.provider.calls) == 1
    assert proof.context.run_id != produced.provenance.context.run_id
    assert proof.external_service_calls == produced.provenance.external_service_calls
    assert any(e.event_type == "cache.reused" for e in proof.events)
    assert any(e.parent_id == "accepted-1" and e.relation == "reused_by" for e in proof.edges)


def test_reuse_links_each_ordered_current_input_to_the_accepted_batch():
    c = client(policy=GovernancePolicy(remote_processing_consent=True))
    operation = c.operation(
        [
            EmbeddingInput("Same", input_id="first", chunk_id="c1"),
            EmbeddingInput("Same", input_id="second", chunk_id="c2"),
        ]
    )
    proof = operation.record_reuse("accepted-batch")
    assert [(item.item_id, item.ordinal) for item in proof.run_items] == [
        ("first", 0),
        ("second", 1),
    ]
    assert all(item.output_ids == ("accepted-batch",) for item in proof.run_items)
    assert {edge.parent_id for edge in proof.edges if edge.relation == "consumed_from"} == {
        "c1",
        "c2",
    }
    assert c.provider.calls == []


def test_operation_snapshots_input_associations_and_accepts_frozen_provenance():
    from chunk_embed.provenance import DataSource, ProvenanceBundle

    c = client(policy=GovernancePolicy(remote_processing_consent=True))
    spans = [{"block_id": "original", "start": 0, "end": 4}]
    proof = ProvenanceBundle(records=(DataSource(id="source", kind="fixture"),))
    values = [EmbeddingInput("Text", spans=spans, provenance=proof)]
    operation = c.operation(values)
    values.clear()
    spans[0]["block_id"] = "mutated"
    result = operation.execute()
    assert result.items[0]["spans"][0]["block_id"] == "original"
    assert result.provenance.data_sources[0].id == "source"


def test_result_envelope_serializes_typed_source_spans_without_sharing_mutable_items():
    from chunk_embed import SourceSpan

    c = client(policy=GovernancePolicy(remote_processing_consent=True))
    result = c.operation(
        [
            EmbeddingInput(
                "Text",
                spans=(SourceSpan(block_id="b", start=0, end=4),),
                refs=("evidence",),
            )
        ]
    ).execute()
    envelope = result.as_envelope()
    assert json.loads(json.dumps(envelope))["items"][0]["spans"][0]["block_id"] == "b"
    envelope["items"][0]["input_id"] = "changed"
    assert result.items[0]["input_id"] != "changed"


def test_revoked_reuse_returns_collected_proof_and_does_not_claim_success():
    permitted = True
    sink = MemoryAuditSink()
    c = client(
        policy=GovernancePolicy(
            remote_processing_consent=True, authorizer=lambda **kwargs: permitted
        ),
        sink=sink,
    )
    produced = c.operation(["Source"]).execute()
    permitted = False
    with pytest.raises(GovernanceError) as failure:
        c.operation(["Source"]).record_reuse("accepted-1", producer_provenance=produced.provenance)
    assert failure.value.provenance.status == "failed"
    assert len(c.provider.calls) == 1
    assert not any(e.event_type == "cache.reused" for e in failure.value.provenance.events)


def test_reuse_preserves_unknown_history_and_rejects_cross_tenant_producer():
    c = client(policy=GovernancePolicy(remote_processing_consent=True))
    proof = c.operation(["Source"], context=ExecutionContext(tenant_id="t")).record_reuse(
        "legacy-output"
    )
    assert proof.completeness == "partial"
    assert not proof.external_service_calls
    produced = c.operation(["Source"], context=ExecutionContext(tenant_id="other")).execute()
    with pytest.raises(GovernanceError):
        c.operation(["Source"], context=ExecutionContext(tenant_id="t")).record_reuse(
            "foreign", producer_provenance=produced.provenance
        )


def test_reuse_imports_input_and_producer_history_atomically():
    from chunk_embed.embeddings import EmbeddingInput
    from chunk_embed.errors import ConflictError
    from chunk_embed.provenance import AuditEvent, DataSource, ProvenanceBundle

    event = AuditEvent(id="same-event", run_id="producer", event_type="original")
    inputs = ProvenanceBundle(
        records=(DataSource(id="unaccepted-source", kind="file"),), events=(event,)
    )
    producer = ProvenanceBundle(events=(event.model_copy(update={"event_type": "changed"}),))
    sink = MemoryAuditSink()
    c = client(policy=GovernancePolicy(remote_processing_consent=True), sink=sink)
    with pytest.raises(ConflictError) as failure:
        c.operation([EmbeddingInput("Source", provenance=inputs)]).record_reuse(
            "host-output", producer_provenance=producer
        )
    assert failure.value.provenance.status == "failed"
    assert not failure.value.provenance.data_sources
    assert all(e.id != event.id for e in failure.value.provenance.events)
    assert not sink.bundles[-1].data_sources


def test_reuse_rejects_producer_capture_mismatch_and_retains_the_evidence():
    from chunk_embed.provenance import ProvenanceBundle, StagedObject

    c = client(policy=GovernancePolicy(remote_processing_consent=True))
    producer = ProvenanceBundle(
        records=(
            StagedObject(
                source_object_id="source",
                expected_sha256="a" * 64,
                actual_sha256="b" * 64,
            ),
        )
    )
    with pytest.raises(GovernanceError) as failure:
        c.operation(["Source"]).record_reuse("accepted", producer_provenance=producer)
    assert failure.value.provenance.staged_objects[0].verification_status == "mismatch"
    assert c.provider.calls == []


def test_operation_identity_covers_host_restrictions_and_requires_query_cardinality():
    c = client()
    first = c.operation(["Source"], host_policy=GovernancePolicy(remote_processing_consent=True))
    second = c.operation(
        ["Source"],
        host_policy=GovernancePolicy(remote_processing_consent=True, allowed_models=("fixture",)),
    )
    assert first.policy_fingerprint != second.policy_fingerprint
    with pytest.raises(ValidationFailure) as failure:
        c.operation(["a", "b"], purpose="query").execute()
    assert failure.value.provenance is not None
    assert c.provider.calls == []


def test_dimension_pinning_is_atomic_and_validates_without_network():
    c = client()
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(c.pin_dimensions, [2, 2])) == [2, 2]
    assert c.capabilities["dimensions"] == 2
    for value in (3, 0, True, "2"):
        with pytest.raises(ValidationFailure):
            c.pin_dimensions(value)
    assert c.provider.calls == []


@pytest.mark.parametrize("sdk_requires,host_requires", [(True, False), (False, True)])
def test_either_authority_can_require_durable_audit_before_disclosure(sdk_requires, host_requires):
    c = client(
        policy=GovernancePolicy(remote_processing_consent=True, require_durable_audit=sdk_requires)
    )
    with pytest.raises(GovernanceError) as failure:
        c.operation(
            ["Source"],
            host_policy=GovernancePolicy(
                remote_processing_consent=True,
                require_durable_audit=host_requires,
            ),
        )
    assert failure.value.provenance.durability == "returned_only"
    assert not c.provider.calls


def test_explicit_host_authorization_stops_a_retry_without_ambient_runtime_context():
    from dataclasses import replace

    from chunk_embed.errors import ProviderError

    permitted = True
    calls = []

    class RetryingProvider:
        async def aembed(self, texts, **kwargs):
            nonlocal permitted
            calls.append(tuple(texts))
            permitted = False
            error = ProviderError("transient", details={"retry_after": "0"})
            error.retryable = True
            raise error

    c = client()
    c.config = replace(c.config, max_attempts=2)
    c.provider = RetryingProvider()
    with pytest.raises(GovernanceError) as failure:
        c.operation(
            ["Source"],
            host_policy=GovernancePolicy(
                remote_processing_consent=True,
                authorizer=lambda **kwargs: permitted,
            ),
        ).execute()
    assert calls == [("Source",)]
    assert failure.value.provenance.status == "failed"
    assert (
        len(
            [
                call
                for call in failure.value.provenance.external_service_calls
                if call.status == "intent"
            ]
        )
        == 1
    )


def test_public_operations_persist_producer_and_current_reuse_with_real_postgres():
    from uuid import uuid4

    from chunk_embed.postgres import PostgresAuditSink

    url = postgres_test_url()
    if not url:
        pytest.skip("set CHUNK_EMBED_TEST_POSTGRES_URL for real PostgreSQL operation checks")
    tenant = "operation-test-" + str(uuid4())
    sink = PostgresAuditSink(db_url=url, tenant_id=tenant, authorize=lambda *args: True)
    sink.initialize()
    try:
        c = client(
            policy=GovernancePolicy(remote_processing_consent=True, require_durable_audit=True),
            sink=sink,
        )
        produced = c.operation(["Source"], context=ExecutionContext(tenant_id=tenant)).execute()
        consumed = c.operation(["Source"], context=ExecutionContext(tenant_id=tenant)).record_reuse(
            "accepted",
            producer_provenance=produced.provenance,
        )
        assert consumed.durability == "persisted"
        history = sink.history(run_id=consumed.context.run_id)
        assert any(event["event_type"] == "cache.reused" for event in history)
        assert not any(event["event_type"] == "external_service_intent" for event in history)
        assert len(c.provider.calls) == 1
    finally:
        sink.engine.dispose()


@pytest.mark.asyncio
async def test_concurrent_operations_return_their_own_outcomes():
    c = client(policy=GovernancePolicy(remote_processing_consent=True))
    first, second = await asyncio.gather(
        c.operation([EmbeddingInput("A", input_id="a")]).aexecute(),
        c.operation([EmbeddingInput("B", input_id="b")]).aexecute(),
    )
    assert first.items[0]["input_id"] == "a"
    assert second.items[0]["input_id"] == "b"
    assert first.provenance.context.run_id != second.provenance.context.run_id
