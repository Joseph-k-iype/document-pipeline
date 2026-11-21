"""Real PostgreSQL checkpoint contracts and statement-count regression evidence."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
from chunk_embed.audit import AuditSession
from chunk_embed.postgres import PostgresAuditSink as ChunkSink
from chunk_embed.provenance import ExecutionContext
from monitoring_audit import AuditContext, AuditRecord
from monitoring_audit.errors import AuditPersistenceError
from monitoring_audit.postgres import PostgresAuditSink

sa = pytest.importorskip("sqlalchemy")


@contextmanager
def statements(engine):
    captured = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        captured.append(statement)

    sa.event.listen(engine, "before_cursor_execute", capture)
    try:
        yield captured
    finally:
        sa.event.remove(engine, "before_cursor_execute", capture)


def audit_records(count):
    return [
        AuditRecord(
            event_name="processing.completed",
            action="process",
            context=AuditContext(tenant_id="tenant-a"),
        )
        for _ in range(count)
    ]


def test_neutral_growing_and_unchanged_snapshots_are_batched(postgres_engine):
    sink = PostgresAuditSink(postgres_engine, tenant_id="tenant-a")
    sink.initialize()
    rows = audit_records(500)
    with statements(postgres_engine) as initial:
        sink.append(rows[:250])
    with statements(postgres_engine) as growing:
        sink.append(rows)
    with statements(postgres_engine) as unchanged:
        sink.append(rows)
    assert len(initial) < 25
    assert len(growing) < 25
    assert len(unchanged) < 25
    assert not any(s.lstrip().upper().startswith(("INSERT", "UPDATE")) for s in unchanged)


def test_chunk_checkpoint_growing_snapshot_is_batched(postgres_engine):
    sink = ChunkSink(engine=postgres_engine, tenant_id="tenant-a")
    sink.initialize()
    session = AuditSession(context=ExecutionContext(tenant_id="tenant-a"), sink=sink)
    for _ in range(250):
        session.event("processing.completed")
    with statements(postgres_engine) as initial:
        session.checkpoint()
    for _ in range(250):
        session.event("processing.completed")
    with statements(postgres_engine) as growing:
        session.checkpoint()
    # The first persisted checkpoint updates the returned durability marker.
    session.checkpoint()
    with statements(postgres_engine) as unchanged:
        session.checkpoint()
    assert len(initial) < 40
    assert len(growing) < 40
    assert len(unchanged) < 40
    assert not any(s.lstrip().upper().startswith(("INSERT", "UPDATE")) for s in unchanged)


def test_neutral_atomic_conflicts_rollback_retry_and_concurrency(postgres_engine):
    sink = PostgresAuditSink(postgres_engine, tenant_id="tenant-a")
    sink.initialize()
    rows = audit_records(500)
    with postgres_engine.connect() as conn:
        transaction = conn.begin()
        sink.append_in_transaction(conn, rows)
        transaction.rollback()
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(sink.append, [rows, list(reversed(rows)), rows[100:] + rows[:100]]))
    with pytest.raises(AuditPersistenceError):
        sink.append([*audit_records(1), rows[-1].model_copy(update={"outcome": "failure"})])
    with pytest.raises(AuditPersistenceError):
        sink.append([rows[0], rows[0].model_copy(update={"outcome": "failure"})])
    sink.append([rows[0], rows[0]])
    with postgres_engine.connect() as conn:
        assert conn.scalar(sa.select(sa.func.count()).select_from(sink.table)) == 500


def test_conflict_after_batch_boundary_rolls_back_savepoint(postgres_engine):
    sink = PostgresAuditSink(postgres_engine, tenant_id="tenant-a")
    sink.initialize()
    rows = sorted(audit_records(1100), key=lambda row: row.event_id)
    sink.append([rows[-1]])
    with postgres_engine.begin() as conn:
        with pytest.raises(AuditPersistenceError):
            sink.append_in_transaction(
                conn, [*rows[:-1], rows[-1].model_copy(update={"outcome": "failure"})]
            )
        assert conn.scalar(sa.select(sa.func.count()).select_from(sink.table)) == 1
        sink.append_in_transaction(conn, rows)
    with postgres_engine.connect() as conn:
        assert conn.scalar(sa.select(sa.func.count()).select_from(sink.table)) == 1100


def test_batch_parameter_and_byte_bounds_on_public_append(postgres_engine, monkeypatch):
    from monitoring_audit import persistence

    sink = PostgresAuditSink(postgres_engine, tenant_id="tenant-a")
    sink.initialize()
    rows = audit_records(30)
    monkeypatch.setattr(persistence, "MAX_PARAMETERS", 50)
    with statements(postgres_engine) as parameter_limited:
        sink.append(rows)
    assert len([s for s in parameter_limited if s.startswith("INSERT")]) == 6
    monkeypatch.setattr(persistence, "MAX_PARAMETERS", 12000)
    monkeypatch.setattr(persistence, "MAX_BATCH_BYTES", 1000)
    with statements(postgres_engine) as byte_limited:
        sink.append(audit_records(30))
    assert len([s for s in byte_limited if s.startswith("INSERT")]) > 6


def test_chunk_terminal_imported_evidence_and_tenant_boundary(postgres_engine):
    from chunk_embed.errors import AuditPersistenceError as ChunkPersistenceError
    from chunk_embed.errors import GovernanceError
    from chunk_embed.provenance import ProvenanceBundle

    sink = ChunkSink(engine=postgres_engine, tenant_id="tenant-a")
    sink.initialize()
    producer = AuditSession(context=ExecutionContext(tenant_id="tenant-a"), sink=sink)
    producer.event("processing.completed")
    historical = producer.finish()
    sink.append(historical)
    with pytest.raises(ChunkPersistenceError):
        sink.append(historical.model_copy(update={"status": "running"}))
    consumer = AuditSession(context=ExecutionContext(tenant_id="tenant-a"), sink=sink)
    consumer.import_provenance(historical)
    consumer.event("processing.completed")
    consumer.checkpoint()
    with postgres_engine.connect() as conn:
        original = (
            conn.execute(
                sa.select(sink._events).where(sink._events.c.id == historical.events[0].id)
            )
            .mappings()
            .one()
        )
        assert original["run_id"] == producer.context.run_id
    forged = historical.events[0].model_copy(update={"event_type": "forged"})
    with pytest.raises(GovernanceError):
        sink.append(ProvenanceBundle(context=consumer.context, events=(forged,)))
    other = ChunkSink(engine=postgres_engine, tenant_id="tenant-b")
    with pytest.raises(GovernanceError):
        other.append(
            ProvenanceBundle(
                context=ExecutionContext(tenant_id="tenant-b"), events=historical.events
            )
        )


def test_runtime_checkpoint_batches_preserve_update_evidence_and_host_rollback(postgres_url):
    from chunk_embed.provenance import DataSource, ProvenanceBundle

    from knowledge_docs.identity import digest, identifier
    from knowledge_docs.runtime.chunk_embedding import persist_bundle
    from knowledge_docs.runtime.ledger import Ledger, events, links, records

    ledger = Ledger(postgres_url)
    context = ExecutionContext(tenant_id="tenant-a")
    bundle = ProvenanceBundle(
        context=context,
        records=tuple(
            DataSource(id=f"source-{i}", kind="upload", tenant_id="tenant-a") for i in range(250)
        ),
    )
    with ledger.engine.connect() as conn:
        transaction = conn.begin()
        persist_bundle(ledger, conn, bundle, tenant="tenant-a", actor="actor-a")
        transaction.rollback()
    with ledger.engine.begin() as conn:
        with statements(ledger.engine) as initial:
            manifest = persist_bundle(ledger, conn, bundle, tenant="tenant-a", actor="actor-a")
        assert len(initial) < 40
        stored = conn.execute(sa.select(records)).mappings().all()
        assert len(stored) == 251
        updates = conn.execute(sa.select(events)).mappings().all()
        assert len(updates) == 251
        for row in stored:
            evidence = next(event for event in updates if event["aggregate_id"] == row["id"])
            assert evidence["event_type"] == row["kind"] + ".updated"
            assert evidence["actor"] == "actor-a"
            assert evidence["created_at"] == row["updated_at"]
            assert evidence["payload"] == {"revision": 1, "payload_digest": digest(row["payload"])}
        manifest_id = identifier("provenance-manifest", manifest)
        assert (
            conn.execute(
                sa.select(links).where(
                    links.c.parent == context.run_id,
                    links.c.child == manifest_id,
                    links.c.relation == "derived_from",
                )
            ).first()
            is not None
        )
    with ledger.engine.begin() as conn:
        with statements(ledger.engine) as unchanged:
            persist_bundle(ledger, conn, bundle, tenant="tenant-a", actor="actor-b")
        assert len(unchanged) < 30
        assert not any(s.startswith(("INSERT", "UPDATE")) for s in unchanged)
        assert conn.scalar(sa.select(sa.func.count()).select_from(events)) == 251
    ledger.engine.dispose()
    ledger._guard_engine.dispose()


def test_runtime_import_preserves_producer_payload_and_consumer_history(postgres_url):
    from chunk_embed.provenance import AuditEvent, ProvenanceBundle

    from knowledge_docs.runtime.chunk_embedding import persist_bundle
    from knowledge_docs.runtime.ledger import Ledger, events

    ledger = Ledger(postgres_url)
    producer = AuditEvent(event_type="processing.completed", run_id="original-producer")
    consumer = ExecutionContext(tenant_id="tenant-a", run_id="consumer")
    bundle = ProvenanceBundle(context=consumer, events=(producer,))
    with ledger.engine.begin() as conn:
        persist_bundle(ledger, conn, bundle, tenant="tenant-a", actor="actor-a")
        row = (
            conn.execute(sa.select(events).where(events.c.event_id == producer.id)).mappings().one()
        )
        assert row["aggregate_id"] == consumer.run_id
        assert row["payload"] == producer.model_dump(mode="json")
        assert row["payload"]["run_id"] == "original-producer"
    ledger.engine.dispose()
    ledger._guard_engine.dispose()


def test_runtime_concurrent_overlapping_snapshots_and_atomic_conflict(postgres_url):
    from chunk_embed.provenance import DataSource, ProvenanceBundle

    from knowledge_docs.errors import ConflictError
    from knowledge_docs.runtime.chunk_embedding import persist_bundle
    from knowledge_docs.runtime.ledger import Ledger, events, records

    ledger = Ledger(postgres_url)
    context = ExecutionContext(tenant_id="tenant-a")
    sources = tuple(DataSource(id=f"source-{i:03d}", kind="upload") for i in range(200))
    first = ProvenanceBundle(context=context, records=sources[:150])
    second = ProvenanceBundle(context=context, records=sources[50:])

    def append(bundle):
        with ledger.engine.begin() as conn:
            persist_bundle(ledger, conn, bundle, tenant="tenant-a", actor="actor-a")

    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(append, [first, second, first]))
    with ledger.engine.begin() as conn:
        assert conn.scalar(sa.select(sa.func.count()).select_from(records)) == 202
        assert conn.scalar(sa.select(sa.func.count()).select_from(events)) == 202
        conflicting = ProvenanceBundle(
            context=context,
            records=(
                DataSource(id="new", kind="upload"),
                sources[-1].model_copy(update={"kind": "s3"}),
            ),
        )
        with pytest.raises(ConflictError):
            persist_bundle(ledger, conn, conflicting, tenant="tenant-a", actor="actor-a")
        assert conn.scalar(sa.select(sa.func.count()).select_from(records)) == 202
        assert conn.scalar(sa.select(sa.func.count()).select_from(events)) == 202
    ledger.engine.dispose()
    ledger._guard_engine.dispose()


@pytest.mark.parametrize("custom_serializer", [False, True])
def test_public_append_bounds_effective_json_bind_bytes(
    postgres_url, monkeypatch, custom_serializer
):
    import json

    from monitoring_audit import persistence
    from psycopg.adapt import PyFormat

    # Legal extra JSON whitespace deliberately makes configured encoding larger.
    def expanded_json(value):
        return json.dumps(value, ensure_ascii=True).replace(",", "," + " " * 200)

    options = {"json_serializer": expanded_json} if custom_serializer else {}
    engine = sa.create_engine(postgres_url, **options)
    sink = PostgresAuditSink(engine, tenant_id="tenant-a")
    sink.initialize()
    monkeypatch.setattr(persistence, "MAX_BATCH_BYTES", 40_000)
    rows = [
        row.model_copy(update={"attributes": {"label": "🚀" * 700}}) for row in audit_records(12)
    ]
    captured = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        if not statement.startswith("INSERT INTO ma_audit_events"):
            return
        driver = conn.connection.driver_connection
        row_bytes = {}
        for name, value in parameters.items():
            if value is None:
                size = 0
            else:
                dumper = driver.adapters.get_dumper(type(value), PyFormat.AUTO)(type(value), driver)
                size = len(dumper.dump(value))
            identity = name.rsplit("_m", 1)[-1]
            row_bytes[identity] = row_bytes.get(identity, 0) + size
        captured.append(row_bytes)

    sa.event.listen(engine, "before_cursor_execute", capture)
    try:
        sink.append(rows)
    finally:
        sa.event.remove(engine, "before_cursor_execute", capture)
        engine.dispose()
    assert captured
    assert all(size < persistence.MAX_BATCH_BYTES for batch in captured for size in batch.values())
    assert all(sum(batch.values()) <= persistence.MAX_BATCH_BYTES for batch in captured)
