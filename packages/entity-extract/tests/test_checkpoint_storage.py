import pytest
from chunk_embed.provenance import ExecutionContext
from entity_extract import ExtractionClient
from test_client import Provider


@pytest.mark.parametrize("backend", ["memory", "postgres", "ledger"])
def test_completed_windows_survive_new_client_and_storage_adapter(backend, postgres_url):
    from entity_extract.checkpoints import (
        LedgerCheckpointStore,
        MemoryCheckpointStore,
        PostgresCheckpointStore,
    )
    from sqlalchemy import create_engine

    from knowledge_docs.runtime.ledger import Ledger

    engine = create_engine(postgres_url)
    ledger = Ledger(postgres_url) if backend == "ledger" else None
    memory = MemoryCheckpointStore(tenant_id="t")

    def store():
        if backend == "memory":
            return memory
        if backend == "postgres":
            value = PostgresCheckpointStore(engine=engine, tenant_id="t")
            value.initialize()
            return value
        return LedgerCheckpointStore(
            ledger, tenant_id="t", actor="actor", authorize=lambda *args: True
        )

    first = ExtractionClient(provider=Provider(), checkpoint_store=store()).extract(
        "Alice works at Acme.", context=ExecutionContext(tenant_id="t")
    )
    provider = Provider()
    second = ExtractionClient(provider=provider, checkpoint_store=store()).extract(
        "Alice works at Acme.", context=ExecutionContext(tenant_id="t")
    )
    assert provider.stages == []
    assert second.id == first.id
    assert second.assessments == first.assessments
    assert second.provenance.context.run_id != first.provenance.context.run_id
    engine.dispose()


@pytest.mark.parametrize("backend", ["memory", "postgres", "ledger"])
def test_checkpoint_acceptance_returns_first_winner_rejects_identity_drift_and_rechecks_reads(
    backend, postgres_url
):
    from entity_extract.checkpoints import (
        AcceptedWindow,
        LedgerCheckpointStore,
        MemoryCheckpointStore,
        PostgresCheckpointStore,
    )
    from entity_extract.errors import ConflictError, SecurityPolicyError
    from sqlalchemy import create_engine

    from knowledge_docs.runtime.ledger import Ledger

    allowed = True

    def authorize(*args):
        return allowed

    engine = create_engine(postgres_url)
    if backend == "memory":
        store = MemoryCheckpointStore(tenant_id="t", authorize=authorize)
    elif backend == "postgres":
        store = PostgresCheckpointStore(engine=engine, tenant_id="t", authorize=authorize)
        store.initialize()
    else:
        store = LedgerCheckpointStore(
            Ledger(postgres_url), tenant_id="t", actor="actor", authorize=authorize
        )
    result = ExtractionClient(
        {"strategy": "llm_joint"}, provider=Provider(), checkpoint_store=store
    ).extract("Alice works at Acme.", context=ExecutionContext(tenant_id="t"))
    key = result.coverage[0].window_id
    original = store.load(key)
    competing = {
        **original,
        "payload_sha256": None,
        "actions": [{"stage": "competing-attempt", "state": "accepted"}],
    }
    assert store.accept(key, competing) == original
    changed_input = {**original, "payload_sha256": None, "source_digest": "f" * 64}
    with pytest.raises(ConflictError):
        store.accept(key, changed_input)
    assert (
        AcceptedWindow.model_validate(store.load(key)).payload_sha256 == original["payload_sha256"]
    )
    allowed = False
    with pytest.raises(SecurityPolicyError):
        store.load(key)
    engine.dispose()


def test_checkpoint_host_claim_is_rechecked_on_read_and_accept(postgres_url):
    from entity_extract.checkpoints import LedgerCheckpointStore
    from entity_extract.errors import ConflictError

    from knowledge_docs.runtime.ledger import Ledger

    clock = [100.0]
    ledger = Ledger(postgres_url, clock=lambda: clock[0])
    claim = ledger.acquire_claim(
        "extract", tenant="t", kind="fixture", owner="owner", lease_seconds=10
    )
    store = LedgerCheckpointStore(
        ledger, tenant_id="t", actor="actor", authorize=lambda *args: True, claim=claim
    )
    result = ExtractionClient(
        {"strategy": "llm_joint"}, provider=Provider(), checkpoint_store=store
    ).extract("Alice works at Acme.", context=ExecutionContext(tenant_id="t"))
    key = result.coverage[0].window_id
    saved = store.load(key)
    clock[0] += 20
    with pytest.raises(ConflictError):
        store.load(key)
    with pytest.raises(ConflictError):
        store.accept(key, saved)


def test_concurrent_postgres_window_acceptance_has_one_immutable_winner(postgres_url):
    from concurrent.futures import ThreadPoolExecutor

    from entity_extract.checkpoints import MemoryCheckpointStore, PostgresCheckpointStore
    from sqlalchemy import create_engine

    engine = create_engine(postgres_url)
    store = PostgresCheckpointStore(engine=engine, tenant_id="t")
    store.initialize()
    source_store = MemoryCheckpointStore(tenant_id="t")
    result = ExtractionClient(
        {"strategy": "llm_joint"}, provider=Provider(), checkpoint_store=source_store
    ).extract("Alice works at Acme.", context=ExecutionContext(tenant_id="t"))
    key = result.coverage[0].window_id
    original = source_store.load(key)
    variants = [
        {
            **original,
            "payload_sha256": None,
            "actions": [{"stage": "producer-" + str(index), "state": "accepted"}],
        }
        for index in range(2)
    ]
    with ThreadPoolExecutor(max_workers=2) as pool:
        winners = list(pool.map(lambda value: store.accept(key, value), variants))
    assert winners[0] == winners[1] == store.load(key)
    engine.dispose()
