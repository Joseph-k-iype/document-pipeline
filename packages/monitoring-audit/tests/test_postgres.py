from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from monitoring_audit.contracts import AuditContext, AuditRecord
from monitoring_audit.errors import AuditAuthorizationError, AuditPersistenceError
from monitoring_audit.postgres import PostgresAuditSink
from postgres_test_support import postgres_test_url

sa = pytest.importorskip("sqlalchemy")
create_engine, inspect = sa.create_engine, sa.inspect


def record(tenant="tenant-a", **kwargs):
    return AuditRecord(
        event_name="processing.completed",
        action="process",
        context=AuditContext(tenant_id=tenant),
        **kwargs,
    )


@pytest.fixture
def sink():
    engine = create_engine(postgres_test_url())
    instance = PostgresAuditSink(engine, tenant_id="tenant-a", authorize=lambda *args: True)
    assert inspect(engine).get_table_names() == []
    assert instance.durable is True
    instance.initialize()
    return instance


def test_stage_joins_host_transaction_and_rolls_back(sink):
    original = record()
    with sink.engine.connect() as connection:
        transaction = connection.begin()
        assert sink.append_in_transaction(connection, [original]) is None
        transaction.rollback()
    assert sink.history(context=AuditContext(tenant_id="tenant-a"))["records"] == []


def test_append_idempotence_and_conflicting_batch_is_atomic(sink):
    original = record()
    sink.append([original, original])
    with pytest.raises(AuditPersistenceError):
        sink.append([record(), original.model_copy(update={"outcome": "failure"})])
    records = sink.history(
        context=AuditContext(tenant_id="tenant-a"), event_name="processing.completed"
    )["records"]
    assert records == [original]
    with pytest.raises(AuditPersistenceError):
        sink.append([record("tenant-b")])


def test_authorized_keyset_history_is_tenant_bound_and_audits_access(sink):
    records = [record() for _ in range(3)]
    sink.append(records)
    context = AuditContext(tenant_id="tenant-a", actor_id="reader")
    first = sink.history(context=context, event_name="processing.completed", limit=2)
    second = sink.history(
        context=context, event_name="processing.completed", limit=2, cursor=first["cursor"]
    )
    assert first["records"] + second["records"] == records
    assert second["cursor"] is None
    assert len(sink.history(context=context, event_name="audit.history")["records"]) == 2
    with pytest.raises(AuditAuthorizationError):
        sink.history(context=AuditContext(tenant_id="tenant-b"))
    sink.authorize = lambda *args: False
    with pytest.raises(AuditAuthorizationError):
        sink.history(context=context)
    sink.authorize = lambda *args: True
    denied = sink.history(context=context, event_name="audit.history", outcome="denied")["records"]
    assert len(denied) == 2


def test_history_requires_authorizer_and_rejects_bad_cursor(sink):
    sink.authorize = None
    with pytest.raises(AuditAuthorizationError):
        sink.history(context=AuditContext(tenant_id="tenant-a"))
    sink.authorize = lambda *args: True
    with pytest.raises(AuditPersistenceError):
        sink.history(context=AuditContext(tenant_id="tenant-a"), cursor="not-a-cursor")


@pytest.mark.integration
def test_real_postgres_concurrent_idempotency_conflicts_and_host_rollback():
    tenant = f"test-{uuid4()}"
    sink = PostgresAuditSink(
        db_url=postgres_test_url(), tenant_id=tenant, authorize=lambda *args: True
    )
    sink.initialize()
    assert sink.durable
    original = record(tenant)
    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(lambda _: sink.append([original]), range(16)))
    assert sink.history(context=AuditContext(tenant_id=tenant), event_name="processing.completed")[
        "records"
    ] == [original]
    with pytest.raises(AuditPersistenceError):
        sink.append([record(tenant), original.model_copy(update={"outcome": "failure"})])
    staged = record(tenant)
    with sink.engine.connect() as connection:
        transaction = connection.begin()
        sink.append_in_transaction(connection, [staged])
        transaction.rollback()
    assert sink.history(context=AuditContext(tenant_id=tenant), event_name="processing.completed")[
        "records"
    ] == [original]


def test_rejects_empty_tenant_wrong_engine_and_unknown_schema_version(sink):
    from sqlalchemy import insert

    with pytest.raises((ValueError, AuditPersistenceError)):
        PostgresAuditSink(create_engine(postgres_test_url()), tenant_id="")
    other = create_engine(postgres_test_url())
    with other.begin() as connection:
        with pytest.raises(AuditPersistenceError):
            sink.append_in_transaction(connection, [record()])
    with sink.engine.begin() as connection:
        connection.execute(
            insert(sink._versions).values(version=999, installed_at=record().occurred_at)
        )
    with pytest.raises(AuditPersistenceError):
        sink.append([record()])


def test_explicit_schema_initialization_can_join_and_rollback_host_transaction():
    engine = create_engine(postgres_test_url())
    sink = PostgresAuditSink(engine, tenant_id="tenant-a")
    with engine.connect() as connection:
        transaction = connection.begin()
        assert sink.initialize_in_transaction(connection) is None
        assert "ma_audit_events" in inspect(connection).get_table_names()
        transaction.rollback()
    assert inspect(engine).get_table_names() == []


@pytest.mark.integration
def test_real_postgres_preserves_stricter_host_timeout_and_bounds_lock_wait():
    from sqlalchemy import text

    tenant = f"test-{uuid4()}"
    sink = PostgresAuditSink(db_url=postgres_test_url(), tenant_id=tenant, timeout_seconds=0.05)
    sink.initialize()
    with sink.engine.begin() as connection:
        connection.execute(text("SET LOCAL statement_timeout = '25ms'"))
        sink.append_in_transaction(connection, [])
        assert connection.execute(text("SHOW statement_timeout")).scalar_one() == "25ms"
    original = record(tenant)
    with sink.engine.connect() as blocker:
        transaction = blocker.begin()
        sink.append_in_transaction(blocker, [original])
        with pytest.raises(AuditPersistenceError):
            sink.append([original])
        transaction.rollback()
    sink.append([original])


def test_history_cursor_cannot_be_reused_with_different_filters_or_tenant(sink):
    sink.append([record(), record(), record()])
    page = sink.history(
        context=AuditContext(tenant_id="tenant-a"), limit=1, event_name="processing.completed"
    )
    with pytest.raises(AuditPersistenceError, match="cursor"):
        sink.history(
            context=AuditContext(tenant_id="tenant-a"),
            cursor=page["cursor"],
            event_name="different",
        )


def test_standard_postgres_url_uses_packaged_psycopg_driver_without_connecting():
    sink = PostgresAuditSink(
        db_url="postgresql://example:example@127.0.0.1:1/unused", tenant_id="tenant-a"
    )
    assert sink.engine.dialect.driver == "psycopg"
    sink.engine.dispose()


def test_engine_and_url_are_mutually_exclusive(sink):
    with pytest.raises(AuditPersistenceError):
        PostgresAuditSink(sink.engine, db_url=postgres_test_url(), tenant_id="tenant-a")


@pytest.mark.integration
def test_host_transaction_timeout_settings_are_restored_after_audit():
    from sqlalchemy import text

    sink = PostgresAuditSink(
        db_url=postgres_test_url(), tenant_id=f"test-{uuid4()}", timeout_seconds=0.05
    )
    sink.initialize()
    with sink.engine.begin() as connection:
        connection.execute(text("SET LOCAL statement_timeout = '0'"))
        connection.execute(text("SET LOCAL lock_timeout = '0'"))
        sink.append_in_transaction(connection, [])
        assert connection.execute(text("SHOW statement_timeout")).scalar_one() == "0"
        assert connection.execute(text("SHOW lock_timeout")).scalar_one() == "0"
