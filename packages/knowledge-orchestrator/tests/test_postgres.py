"""PostgreSQL integration uses a new safe fixture schema for every test."""

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from knowledge_orchestrator.stores import FenceLost, PostgresRunStore, RunCancelled


@pytest.fixture
def store(postgres_engine):
    instance = PostgresRunStore(postgres_engine)
    instance.initialize()
    instance.create("run", "tenant", {"plan_id": "plan", "source_sha256": "sha", "attempts": 0})
    return instance


def test_constructor_does_not_connect_and_rejects_other_dialects():
    engine = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
    assert PostgresRunStore(engine).durable is True
    for name in ("sqlite", "mysql"):
        with pytest.raises(ValueError, match="PostgreSQL"):
            PostgresRunStore(SimpleNamespace(dialect=SimpleNamespace(name=name)))
    for value in ("runs; DROP TABLE runs", "public.runs", "", "x" * 64):
        with pytest.raises(ValueError, match="identifier"):
            PostgresRunStore(engine, table_name=value)
        with pytest.raises(ValueError, match="identifier"):
            PostgresRunStore(engine, schema=value)


def test_initialization_is_explicit_and_uses_custom_table(postgres_engine):
    from sqlalchemy import inspect

    store = PostgresRunStore(postgres_engine, table_name="custom_runs")
    assert inspect(postgres_engine).get_table_names() == []
    store.initialize()
    store.initialize()
    assert inspect(postgres_engine).get_table_names() == ["custom_runs"]
    assert inspect(postgres_engine).get_indexes("custom_runs")[0]["column_names"] == [
        "tenant_id",
        "updated_at",
    ]


def test_duplicate_create_concurrent_with_conflicts_and_tenant_isolation(store):
    state = {"plan_id": "plan", "source_sha256": "sha", "attempts": 99}
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(lambda _: store.create("run", "tenant", state), range(10)))
    assert all(item["attempts"] == 0 for item in results)
    with pytest.raises(ValueError):
        store.create("run", "tenant", {**state, "source_sha256": "changed"})
    for operation in (
        lambda: store.get("run", "other"),
        lambda: store.cancel("run", "other"),
        lambda: store.claim("run", "other", "owner"),
    ):
        with pytest.raises(KeyError):
            operation()
    store.create("run", "other", {"plan_id": "other-plan", "source_sha256": "sha"})
    assert store.get("run", "tenant")["plan_id"] == "plan"
    assert store.get("run", "other")["plan_id"] == "other-plan"


def test_row_locked_provider_counter_is_shared_across_store_instances(store):
    def increment(_):
        other = PostgresRunStore(store.engine)

        def consume(state):
            state["attempts"] += 1

        other.update("run", "tenant", consume)

    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(increment, range(100)))
    assert store.get("run", "tenant")["attempts"] == 100
    assert store.get("run", "tenant")["_revision"] == 100


def test_callback_exception_and_reserved_field_changes_rollback(store):
    before = store.get("run", "tenant")

    def fail(state):
        state["attempts"] = 20
        raise RuntimeError("rollback")

    with pytest.raises(RuntimeError, match="rollback"):
        store.update("run", "tenant", fail)
    with pytest.raises(ValueError, match="reserved"):
        store.update("run", "tenant", lambda state: state.update(tenant_id="other"))
    assert store.get("run", "tenant") == before
    changed = store.update("run", "tenant", lambda state: {**state, "attempts": 1})
    assert changed["attempts"] == 1
    changed["attempts"] = 99
    assert store.get("run", "tenant")["attempts"] == 1


def test_lease_renewal_expiry_and_cancel_are_fenced_across_instances(store, monkeypatch):
    from knowledge_orchestrator.stores import LeaseBusy

    clock = [100.0]
    monkeypatch.setattr("knowledge_orchestrator.stores.time.time", lambda: clock[0])
    fresh = PostgresRunStore(store.engine)
    first = store.claim("run", "tenant", "worker-a", lease_seconds=10)
    clock[0] = 105
    fresh.renew("run", "tenant", "worker-a", first, lease_seconds=10)
    clock[0] = 111
    with pytest.raises(LeaseBusy):
        fresh.claim("run", "tenant", "worker-b")
    clock[0] = 116
    second = fresh.claim("run", "tenant", "worker-b")
    assert second > first
    with pytest.raises(FenceLost):
        store.update(
            "run", "tenant", lambda state: state.update(attempts=9), owner="worker-a", fence=first
        )
    store.release("run", "tenant", "worker-a", first)
    assert fresh.get("run", "tenant")["_owner"] == "worker-b"
    store.cancel("run", "tenant")

    def forbidden(state):
        pytest.fail("cancelled callback executed")

    with pytest.raises((FenceLost, RunCancelled)):
        fresh.update("run", "tenant", forbidden, owner="worker-b", fence=second)
    with pytest.raises(RunCancelled):
        fresh.claim("run", "tenant", "worker-c")
    assert fresh.get("run", "tenant")["cancelled"] is True


def test_fresh_engine_and_store_preserve_committed_run_state(store):
    from sqlalchemy import create_engine

    store.update("run", "tenant", lambda state: state.update(result_ref="artifact-sha"))
    engine = create_engine(store.engine.url)
    try:
        reopened = PostgresRunStore(engine)
        assert reopened.get("run", "tenant")["result_ref"] == "artifact-sha"
    finally:
        engine.dispose()


def test_migration_schema_is_usable_without_runtime_initialization(postgres_engine):
    from pathlib import Path

    migration = Path(__file__).resolve().parents[1] / "migrations" / "001_run_state.sql"
    with postgres_engine.begin() as connection:
        connection.exec_driver_sql(migration.read_text())
    store = PostgresRunStore(postgres_engine)
    store.create("run", "tenant", {"plan_id": "p", "source_sha256": "s"})
    fence = store.claim("run", "tenant", "worker")
    state = store.update(
        "run", "tenant", lambda state: state.update(attempts=1), owner="worker", fence=fence
    )
    assert state["attempts"] == 1
