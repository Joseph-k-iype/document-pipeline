"""Approved writer/plan-store/coordinator seams, including actual PostgreSQL."""

import pytest
from entity_extract import ExtractionClient
from entity_extract.graphs.memory import MemoryGraph
from postgres_test_support import postgres_test_url
from test_client import Provider


def test_plan_is_accepted_before_apply_and_a_fresh_client_recovers_lost_ack():
    from entity_extract.materialization import MemoryWritePlanStore
    from entity_extract.writing import recover_write

    store = MemoryWritePlanStore(tenant_id="local")
    graph = MemoryGraph("restart")
    client = ExtractionClient({"strategy": "llm_joint"}, provider=Provider(), graph=graph)
    result = client.extract("Alice works at Acme.")
    apply = graph.apply
    observed = []

    def lost_ack(mutation):
        # A process can recover from the persisted exact plan before graph dispatch.
        plan = store.get(observed[0])
        assert plan.manifest.mutations[0] == mutation
        apply(mutation)
        raise OSError("injected lost acknowledgement")

    def accepted(action, plan):
        if action == "write":
            observed.append(plan.id)
        return True

    store.authorize = accepted
    graph.apply = lost_ack
    with pytest.raises(OSError) as failure:
        client.write(result, plan_store=store)
    assert failure.value.plan_id == observed[0]
    assert failure.value.manifest == store.get(observed[0]).manifest
    graph.apply = apply
    fresh = ExtractionClient(graph=graph)
    receipt = recover_write(
        fresh,
        observed[0],
        plan_store=store,
        context=result.provenance.context.model_copy(update={"run_id": "recovery-run"}),
    )
    assert len(receipt.receipts) == 1
    assert receipt.plan_id == observed[0]
    assert graph.head()["revision"] == 1


@pytest.fixture(params=["memory", "postgres", "ledger"])
def plan_store(request):
    from entity_extract.materialization import (
        LedgerWritePlanStore,
        MemoryWritePlanStore,
        PostgresWritePlanStore,
    )

    if request.param == "memory":
        return MemoryWritePlanStore(tenant_id="local")
    if request.param == "postgres":
        from sqlalchemy import create_engine

        value = PostgresWritePlanStore(
            engine=create_engine(postgres_test_url("write-plans")), tenant_id="local"
        )
    else:
        from knowledge_docs.runtime.ledger import Ledger

        value = LedgerWritePlanStore(
            Ledger(postgres_test_url("write-plans")),
            tenant_id="local",
            actor="operator",
            authorize=lambda *args: True,
        )
    value.initialize()
    return value


def test_protected_store_replay_conflict_and_metadata_failure_recovery(plan_store):
    from chunk_embed.provenance import ExecutionContext
    from entity_extract.errors import ConflictError
    from entity_extract.storage import MemoryMetadataStore
    from entity_extract.writing import recover_write

    class BrokenMetadata(MemoryMetadataStore):
        def put_bundle(self, *args, **kwargs):
            raise OSError("injected metadata outage")

    graph = MemoryGraph("metadata-outage")
    client = ExtractionClient({"strategy": "llm_joint"}, provider=Provider(), graph=graph)
    result = client.extract("Alice works at Acme.")
    original = graph.apply

    def apply_then_break_metadata(mutation):
        receipt = original(mutation)
        client.metadata_store = BrokenMetadata(tenant_id="local")
        return receipt

    graph.apply = apply_then_break_metadata
    with pytest.raises(OSError) as failure:
        client.write(result, plan_store=plan_store)
    assert len(failure.value.receipts) == 1
    plan = plan_store.get(failure.value.plan_id)
    assert plan_store.accept(plan) == plan
    with pytest.raises(ConflictError):
        plan_store.accept(plan.model_copy(update={"allow_partial": True}))
    graph.apply = original
    from entity_extract.materialization import LedgerWritePlanStore, PostgresWritePlanStore

    recovery_store = plan_store
    if isinstance(plan_store, PostgresWritePlanStore):
        recovery_store = PostgresWritePlanStore(engine=plan_store.engine, tenant_id="local")
    elif isinstance(plan_store, LedgerWritePlanStore):
        recovery_store = LedgerWritePlanStore(
            plan_store.ledger, tenant_id="local", actor="operator", authorize=lambda *args: True
        )
    recovered = recover_write(
        ExtractionClient(graph=graph),
        plan.id,
        plan_store=recovery_store,
        context=ExecutionContext(tenant_id="local"),
    )
    assert recovered.receipts[0]["revision"] == 1
    assert graph.head()["revision"] == 1
    assert recovered.plan_durable is plan_store.durable


def test_postgres_coordination_does_not_starve_a_single_connection_pool():
    from entity_extract.materialization import PostgresWritePlanStore
    from sqlalchemy import create_engine

    engine = create_engine(
        postgres_test_url("one-pool-slot"), pool_size=1, max_overflow=0, pool_timeout=1
    )
    store = PostgresWritePlanStore(engine=engine, tenant_id="local")
    store.initialize()
    graph = MemoryGraph("small-pool")
    client = ExtractionClient({"strategy": "llm_joint"}, provider=Provider(), graph=graph)
    result = client.extract("Alice works at Acme.")
    assert client.write(result, plan_store=store).receipts[0]["revision"] == 1


class TwoClaims(Provider):
    async def complete_json(self, *args, **kwargs):
        reply = await super().complete_json(*args, **kwargs)
        first = reply.content["assertions"][0]
        reply.content["assertions"].append(
            {**first, "predicate_uri": "urn:knowledge-docs:open:property:employed-by"}
        )
        return reply


@pytest.mark.asyncio
async def test_two_namespace_writers_receive_contiguous_noninterleaved_batches(plan_store):
    import asyncio

    from chunk_embed.provenance import ExecutionContext

    graph = MemoryGraph("two-writers")
    graph.maximum_assertions_per_operation = 1
    clients = [
        ExtractionClient({"strategy": "llm_joint"}, provider=TwoClaims(), graph=graph)
        for _ in range(2)
    ]
    results = [
        await client.aextract(
            "Alice works at Acme.", context=ExecutionContext(tenant_id="local", actor_id=str(i))
        )
        for i, client in enumerate(clients)
    ]
    outcomes = await asyncio.gather(
        *(
            client.awrite(result, plan_store=plan_store)
            for client, result in zip(clients, results, strict=True)
        )
    )
    revisions = sorted(tuple(r["revision"] for r in outcome.receipts) for outcome in outcomes)
    assert revisions == [(1, 2), (3, 4)]


def test_unfinished_plan_reserves_namespace_until_the_same_plan_resumes(plan_store):
    from chunk_embed.provenance import ExecutionContext
    from entity_extract.errors import ConflictError
    from entity_extract.writing import recover_write

    graph = MemoryGraph("pending-reservation")
    graph.maximum_assertions_per_operation = 1
    client = ExtractionClient({"strategy": "llm_joint"}, provider=TwoClaims(), graph=graph)
    first = client.extract("Alice works at Acme.")
    other = client.extract(
        "Alice works at Acme.", context=ExecutionContext(tenant_id="local", actor_id="other")
    )
    original = graph.apply

    def fail_second(mutation):
        if mutation.expected_revision == 1:
            raise OSError("injected process failure between batches")
        return original(mutation)

    graph.apply = fail_second
    with pytest.raises(OSError) as failure:
        client.write(first, plan_store=plan_store)
    graph.apply = original
    with pytest.raises(ConflictError, match="unfinished"):
        ExtractionClient(graph=graph).write(other, plan_store=plan_store)
    assert graph.head()["revision"] == 1
    recovered = recover_write(
        ExtractionClient(graph=graph),
        failure.value.plan_id,
        plan_store=plan_store,
        context=ExecutionContext(tenant_id="local"),
    )
    assert [r["revision"] for r in recovered.receipts] == [1, 2]
    assert [r["revision"] for r in client.write(other, plan_store=plan_store).receipts] == [3, 4]


def test_permission_loss_after_apply_keeps_observed_receipt_and_applied_metadata():
    from entity_extract.client import ExtractionPolicy
    from entity_extract.errors import SecurityPolicyError
    from entity_extract.materialization import MemoryWritePlanStore

    state = {"allowed": True}
    graph = MemoryGraph("post-write-denial")
    original = graph.apply

    def commit_then_revoke(mutation):
        receipt = original(mutation)
        state["allowed"] = False
        return receipt

    graph.apply = commit_then_revoke
    policy = ExtractionPolicy(
        authorizer=lambda **kw: state["allowed"] or kw["phase"] != "graph_write"
    )
    client = ExtractionClient(
        {"strategy": "llm_joint"}, provider=Provider(), graph=graph, policy=policy
    )
    result = client.extract("Alice works at Acme.")
    store = MemoryWritePlanStore(tenant_id="local")
    with pytest.raises(SecurityPolicyError) as failure:
        client.write(result, plan_store=store)
    assert graph.head()["revision"] == 1
    assert failure.value.receipts[0]["revision"] == 1
    deltas = [r for r in failure.value.metadata.records if r.record_type == "_kg_delta"]
    assert [r.state for r in deltas] == ["proposed", "applied"]


def test_recovery_rechecks_revoked_target_bound_approval():
    from chunk_embed.provenance import ExecutionContext
    from entity_extract.client import ExtractionPolicy
    from entity_extract.errors import SecurityPolicyError
    from entity_extract.materialization import MemoryWritePlanStore
    from entity_extract.writing import recover_write

    permitted = {"approval": True}
    policy = ExtractionPolicy(
        requires_graph_approval=True,
        approval_authorizer=lambda **kw: (
            permitted["approval"] and kw["approval_refs"] == ("approval-v1",)
        ),
    )
    store = MemoryWritePlanStore(tenant_id="local")
    graph = MemoryGraph("approval-revoke")
    client = ExtractionClient(
        {"strategy": "llm_joint"}, provider=Provider(), graph=graph, policy=policy
    )
    result = client.extract("Alice works at Acme.")
    written = client.write(result, plan_store=store, approval_refs=("approval-v1",))
    permitted["approval"] = False
    with pytest.raises(SecurityPolicyError):
        recover_write(
            ExtractionClient(graph=graph, policy=policy),
            written.plan_id,
            plan_store=store,
            context=ExecutionContext(tenant_id="local"),
        )
    assert graph.head()["revision"] == 1


def test_governed_abandonment_reconciles_prefix_and_unblocks_new_writer(plan_store):
    from chunk_embed.provenance import ExecutionContext
    from entity_extract.client import ExtractionPolicy
    from entity_extract.errors import ConflictError, SecurityPolicyError
    from entity_extract.writing import abandon_write, reconcile_write, recover_write

    graph = MemoryGraph("abandoned-prefix")
    graph.maximum_assertions_per_operation = 1
    approval = {"valid": True}
    policy = ExtractionPolicy(
        requires_graph_approval=True,
        approval_authorizer=lambda **kw: approval["valid"],
        authorizer=lambda **kw: (
            kw["phase"] != "graph_plan_abandon" or kw["context"].actor_id == "administrator"
        ),
    )
    client = ExtractionClient(
        {"strategy": "llm_joint"}, provider=TwoClaims(), graph=graph, policy=policy
    )
    result = client.extract("Alice works at Acme.")
    original = graph.apply

    def fail_second(mutation):
        if mutation.expected_revision == 1:
            raise OSError("unacknowledged second batch")
        return original(mutation)

    graph.apply = fail_second
    with pytest.raises(OSError) as failure:
        client.write(result, plan_store=plan_store, approval_refs=("approved-v1",))
    graph.apply = original
    approval["valid"] = False
    plan_id = failure.value.plan_id
    with pytest.raises(SecurityPolicyError):
        abandon_write(
            client,
            plan_id,
            plan_store=plan_store,
            context=ExecutionContext(tenant_id="local", actor_id="ordinary"),
            reason_code="approval_revoked",
        )
    abandoned = abandon_write(
        client,
        plan_id,
        plan_store=plan_store,
        context=ExecutionContext(tenant_id="local", actor_id="administrator"),
        reason_code="approval_revoked",
    )
    assert len(abandoned.observed_receipts) == 1
    assert len(abandoned.unobserved_operation_ids) == 1
    with pytest.raises(ConflictError, match="abandoned"):
        recover_write(
            client, plan_id, plan_store=plan_store, context=ExecutionContext(tenant_id="local")
        )
    later = reconcile_write(
        client, plan_id, plan_store=plan_store, context=ExecutionContext(tenant_id="local")
    )
    assert later.abandonment == abandoned
    assert later.receipts[0]["revision"] == 1
    other_client = ExtractionClient({"strategy": "llm_joint"}, provider=Provider(), graph=graph)
    other = other_client.extract(
        "Alice works at Acme.", context=ExecutionContext(tenant_id="local", actor_id="other")
    )
    assert other_client.write(other, plan_store=plan_store).receipts[0]["revision"] == 2


def test_abandoned_unknown_ack_can_still_be_reconciled_after_a_late_receipt():
    from chunk_embed.provenance import ExecutionContext
    from entity_extract.client import ExtractionPolicy
    from entity_extract.errors import ConflictError
    from entity_extract.materialization import MemoryWritePlanStore
    from entity_extract.writing import abandon_write, reconcile_write, recover_write

    store = MemoryWritePlanStore(tenant_id="local")
    graph = MemoryGraph("late-abandoned-ack")
    graph.maximum_assertions_per_operation = 1
    client = ExtractionClient({"strategy": "llm_joint"}, provider=TwoClaims(), graph=graph)
    result = client.extract("Alice works at Acme.")
    original = graph.apply

    def fail_second(mutation):
        if mutation.expected_revision == 1:
            raise OSError("ack remains unknown")
        return original(mutation)

    graph.apply = fail_second
    with pytest.raises(OSError) as failure:
        client.write(result, plan_store=store)
    graph.apply = original
    policy = ExtractionPolicy(authorizer=lambda **kw: True)
    admin = ExtractionClient(graph=graph, policy=policy)
    context = ExecutionContext(tenant_id="local", actor_id="administrator")
    decision = abandon_write(
        admin,
        failure.value.plan_id,
        plan_store=store,
        context=context,
        reason_code="host_cancelled",
    )
    assert len(decision.unobserved_operation_ids) == 1
    plan = store.get(decision.plan_id)
    # An already-dispatched external request can finish later. Its marker remains
    # authoritative; abandonment never fabricated a failed write or deleted data.
    original(plan.manifest.mutations[1])
    observed = reconcile_write(
        admin, decision.plan_id, plan_store=store, context=ExecutionContext(tenant_id="local")
    )
    assert [r["revision"] for r in observed.receipts] == [1, 2]
    assert not observed.unobserved_operation_ids
    with pytest.raises(ConflictError, match="abandoned"):
        recover_write(
            admin, decision.plan_id, plan_store=store, context=ExecutionContext(tenant_id="local")
        )


def test_authorization_is_rechecked_after_audit_checkpoint_before_graph_dispatch():
    from entity_extract.client import ExtractionPolicy
    from entity_extract.errors import SecurityPolicyError

    permitted = {"write": True}
    graph = MemoryGraph("last-admission-check")
    policy = ExtractionPolicy(
        authorizer=lambda **kw: permitted["write"] or kw["phase"] != "graph_write"
    )
    client = ExtractionClient(
        {"strategy": "llm_joint"}, provider=Provider(), graph=graph, policy=policy
    )
    result = client.extract("Alice works at Acme.")

    class RevokingSink:
        durable = False

        def append(self, bundle):
            if any(e.event_type == "graph.intent" for e in bundle.events):
                permitted["write"] = False

    client.sink = RevokingSink()
    with pytest.raises(SecurityPolicyError):
        client.write(result)
    assert graph.head()["revision"] == 0


def test_waiter_cancellation_does_not_orphan_namespace_lock():
    import asyncio

    from entity_extract.materialization import MemoryNamespaceCoordinator, acquire_namespace

    async def scenario():
        coordinator = MemoryNamespaceCoordinator(tenant_id="local", timeout_seconds=1)
        first = coordinator.acquire("cancel-waiter")
        waiting = asyncio.create_task(acquire_namespace(coordinator, "cancel-waiter"))
        await asyncio.sleep(0)
        waiting.cancel()
        first.release()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        final = await acquire_namespace(coordinator, "cancel-waiter")
        final.release()

    asyncio.run(scenario())


def test_stale_host_claim_cannot_accept_plan_or_dispatch_graph_mutation():
    from entity_extract.errors import ConflictError
    from entity_extract.materialization import LedgerWritePlanStore

    from knowledge_docs.runtime.ledger import Ledger

    ledger = Ledger(postgres_test_url("plan-claim-fence"), clock=lambda: 100.0)
    ledger.enqueue("work", "local", "documents", {})
    claim = ledger.claim("worker", lease_seconds=5)[0]
    store = LedgerWritePlanStore(
        ledger, tenant_id="local", actor="worker", authorize=lambda *args: True, claim=claim
    )
    store.initialize()
    graph = MemoryGraph("stale-host-claim")
    client = ExtractionClient({"strategy": "llm_joint"}, provider=Provider(), graph=graph)
    result = client.extract("Alice works at Acme.")
    ledger.clock = lambda: 106.0
    with pytest.raises(ConflictError) as failure:
        client.write(result, plan_store=store)
    assert graph.head()["revision"] == 0
    assert store.get(failure.value.plan_id) is None
    assert failure.value.plan_persisted is False


def test_postgres_waiter_cancellation_releases_acquired_session_lock():
    import asyncio

    from entity_extract.materialization import PostgresNamespaceCoordinator, acquire_namespace
    from sqlalchemy import create_engine

    coordinator = PostgresNamespaceCoordinator(
        engine=create_engine(postgres_test_url("cancel-pg-lock")),
        tenant_id="local",
        timeout_seconds=1,
    )
    coordinator.initialize()

    async def scenario():
        first = await acquire_namespace(coordinator, "cancel-pg")
        waiter = asyncio.create_task(acquire_namespace(coordinator, "cancel-pg"))
        await asyncio.sleep(0.01)
        waiter.cancel()
        await asyncio.to_thread(first.release)
        with pytest.raises(asyncio.CancelledError):
            await waiter
        final = await acquire_namespace(coordinator, "cancel-pg")
        await asyncio.to_thread(final.release)

    asyncio.run(scenario())


@pytest.mark.parametrize("release_before_timeout", [True, False])
def test_repeated_waiter_cancellation_cleans_up_before_namespace_reuse(release_before_timeout):
    import asyncio

    from entity_extract.materialization import MemoryNamespaceCoordinator, acquire_namespace

    async def scenario():
        coordinator = MemoryNamespaceCoordinator(tenant_id="repeated-cancel", timeout_seconds=0.2)
        first = coordinator.acquire("bounded-waiter")
        waiter = asyncio.create_task(acquire_namespace(coordinator, "bounded-waiter"))
        await asyncio.sleep(0.02)
        waiter.cancel()
        await asyncio.sleep(0)
        waiter.cancel()
        await asyncio.sleep(0)
        if release_before_timeout:
            first.release()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        if not release_before_timeout:
            first.release()
        # Let the previously blocked off-thread acquisition finish. Cancellation
        # must release its lease before a subsequent writer needs the namespace.
        await asyncio.sleep(0.05)
        final = await acquire_namespace(coordinator, "bounded-waiter")
        final.release()

    asyncio.run(scenario())


def test_cancelled_writer_releases_namespace_even_when_release_is_queued():
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from entity_extract.materialization import MemoryNamespaceCoordinator, acquire_namespace

    graph = MemoryGraph("cancel-queued-release")
    client = ExtractionClient({"strategy": "llm_joint"}, provider=Provider(), graph=graph)
    result = client.extract("Alice works at Acme.")

    async def scenario():
        executor = ThreadPoolExecutor(max_workers=1)
        loop = asyncio.get_running_loop()
        loop.set_default_executor(executor)
        blocker = Event()
        completed = asyncio.Event()

        class AuditSink:
            durable = False

            def append(self, bundle):
                if bundle.status == "complete":
                    # Occupy the only worker after final audit acceptance so a
                    # lease release has to wait for executor capacity.
                    executor.submit(blocker.wait, 1)
                    loop.call_soon_threadsafe(completed.set)

        client.sink = AuditSink()
        coordinator = MemoryNamespaceCoordinator(tenant_id="local", timeout_seconds=0.2)
        writing = asyncio.create_task(
            client.awrite(result, coordinator=coordinator, namespace="queued-release")
        )
        await asyncio.wait_for(completed.wait(), timeout=1)
        await asyncio.sleep(0.02)
        writing.cancel()
        await asyncio.sleep(0)
        writing.cancel()
        blocker.set()
        with pytest.raises(asyncio.CancelledError):
            await writing
        final = await acquire_namespace(coordinator, "queued-release")
        final.release()
        assert graph.head()["revision"] == 1

    asyncio.run(scenario())
