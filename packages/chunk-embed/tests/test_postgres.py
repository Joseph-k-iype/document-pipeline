import pytest
from chunk_embed.audit import AuditSession
from chunk_embed.errors import AuditPersistenceError, GovernanceError
from chunk_embed.postgres import PostgresAuditSink
from chunk_embed.provenance import AuditEvent, ExecutionContext, ProvenanceBundle
from postgres_test_support import postgres_test_url

sa = pytest.importorskip("sqlalchemy")


@pytest.fixture
def sink():
    engine = sa.create_engine(postgres_test_url())
    value = PostgresAuditSink(
        engine=engine,
        tenant_id="t",
        authorize=lambda tenant, action, subject: action in {"read_lineage", "read_audit"},
    )
    assert sa.inspect(engine).get_table_names() == []
    value.initialize()
    yield value
    engine.dispose()


def test_append_is_idempotent_tenant_bound_and_protected_reads_need_authorization(sink):
    session = AuditSession(context=ExecutionContext(tenant_id="t"), sink=sink)
    session.event("intent", subject_id="section")
    session.checkpoint()
    session.checkpoint()
    assert len(sink.history(run_id=session.context.run_id)) == 1
    assert sink.lineage("section")["events"][0]["event_type"] == "intent"
    with pytest.raises(GovernanceError):
        sink.append(ProvenanceBundle(context=ExecutionContext(tenant_id="other")))
    with pytest.raises(GovernanceError):
        sink.history(include_source_metadata=True)


def test_conflicting_event_rolls_back_every_write(sink):
    ctx = ExecutionContext(tenant_id="t")
    event = AuditEvent(id="stable", event_type="intent", run_id=ctx.run_id)
    sink.append(ProvenanceBundle(context=ctx, events=(event,)))
    changed = event.model_copy(update={"event_type": "changed"})
    new_event = AuditEvent(id="new", event_type="new", run_id=ctx.run_id)
    with pytest.raises(AuditPersistenceError):
        sink.append(ProvenanceBundle(context=ctx, events=(new_event, changed)))
    assert [item["id"] for item in sink.history()] == ["stable"]


def test_persisted_terminal_run_cannot_reopen(sink):
    session = AuditSession(context=ExecutionContext(tenant_id="t"), sink=sink)
    bundle = session.finish()
    assert bundle.durability == "persisted"
    with pytest.raises(AuditPersistenceError):
        sink.append(bundle.model_copy(update={"status": "running"}))


def test_same_fingerprint_can_be_reused_across_runs_without_record_conflicts(sink):
    from chunk_embed.provenance import section_fingerprint

    for _ in range(2):
        session = AuditSession(context=ExecutionContext(tenant_id="t"), sink=sink)
        session.record(section_fingerprint("v", [("block", 0, 1, "a")]))
        session.finish()


def test_reads_are_paginated_tenant_isolated_and_metadata_requires_host_callback(sink):
    from chunk_embed.provenance import DataSource

    a = AuditSession(context=ExecutionContext(tenant_id="t"), sink=sink)
    a.record(DataSource(id="source", kind="s3", display_name="Protected name"))
    a.event("one", subject_id="source")
    a.event("two", subject_id="source")
    a.finish()
    assert len(sink.history(limit=1)) == 1
    assert sink.history(offset=1, limit=1)[0]["event_type"] == "two"
    assert sink.lineage("source")["records"] == [{"id": "source", "record_type": "data_source"}]
    other = PostgresAuditSink(engine=sink.engine, tenant_id="other")
    with pytest.raises(GovernanceError, match="authorization"):
        other.history()
    with pytest.raises(GovernanceError):
        other.lineage("source")
    other = PostgresAuditSink(
        engine=sink.engine,
        tenant_id="other",
        authorize=lambda tenant, action, subject: action in {"read_lineage", "read_audit"},
    )
    assert other.lineage("source")["records"] == []
    protected = PostgresAuditSink(
        engine=sink.engine,
        tenant_id="t",
        authorize=lambda tenant, action, subject: tenant == "t" and subject == "source",
    )
    assert (
        protected.lineage("source", include_source_metadata=True)["records"][0]["display_name"]
        == "Protected name"
    )


def test_nonterminal_run_allows_attempt_changes_but_preserves_ingestion_actor_identity(sink):
    context = ExecutionContext(tenant_id="t", actor_id="actor")
    sink.append(ProvenanceBundle(context=context))
    continued = context.model_copy(update={"attempt_id": "next", "operation_id": "other"})
    sink.append(ProvenanceBundle(context=continued))
    changed = context.model_copy(update={"actor_id": "different"})
    with pytest.raises(AuditPersistenceError):
        sink.append(ProvenanceBundle(context=changed))


def test_cross_run_lineage_accepts_only_previously_persisted_same_tenant_events(sink):
    original = AuditSession(context=ExecutionContext(tenant_id="t"), sink=sink)
    accepted = original.event("original", subject_id="upstream")
    original.finish()
    context = ExecutionContext(tenant_id="t")
    current = AuditEvent(event_type="current", run_id=context.run_id)
    sink.append(ProvenanceBundle(context=context, events=(accepted, current)))
    assert sink.history(run_id=context.run_id)[0]["event_type"] == "current"
    forged = AuditEvent(event_type="forged", run_id="invented-upstream-run")
    with pytest.raises(GovernanceError):
        sink.append(ProvenanceBundle(context=context, events=(forged,)))
    with pytest.raises(GovernanceError):
        sink.append(
            ProvenanceBundle(
                context=context, events=(accepted.model_copy(update={"event_type": "tampered"}),)
            )
        )
    other = PostgresAuditSink(engine=sink.engine, tenant_id="other")
    with pytest.raises(GovernanceError):
        other.append(
            ProvenanceBundle(context=ExecutionContext(tenant_id="other"), events=(accepted,))
        )


def test_authorizing_lineage_root_does_not_authorize_adjacent_source_metadata(sink):
    from chunk_embed.provenance import DataSource

    session = AuditSession(context=ExecutionContext(tenant_id="t"), sink=sink)
    session.record(DataSource(id="allowed", kind="s3", display_name="Allowed"))
    session.record(DataSource(id="denied", kind="s3", display_name="Secret adjacent name"))
    session.edge("allowed", "denied", "derived_from")
    session.finish()
    protected = PostgresAuditSink(
        engine=sink.engine,
        tenant_id="t",
        authorize=lambda tenant, action, subject: subject == "allowed",
    )
    result = protected.lineage("allowed", include_source_metadata=True)
    assert result["records"][0]["display_name"] == "Allowed"
    assert len(result["records"]) == 1
    assert result["edges"] == []
    assert result["authorization_limited"]
    summary = protected.lineage("allowed")
    assert summary["records"] == [{"id": "allowed", "record_type": "data_source"}]
    assert summary["edges"] == []


def test_real_postgres_when_explicitly_configured():
    url = postgres_test_url()
    if not url:
        pytest.skip("set CHUNK_EMBED_TEST_POSTGRES_URL for a disposable PostgreSQL test database")
    from uuid import uuid4

    tenant = "test-" + str(uuid4())
    value = PostgresAuditSink(
        db_url=url,
        tenant_id=tenant,
        authorize=lambda tenant, action, subject: action == "read_audit",
    )
    value.initialize()
    session = AuditSession(context=ExecutionContext(tenant_id=tenant), sink=value)
    session.event("integration.intent")
    session.checkpoint()
    session.checkpoint()
    assert len(value.history(run_id=session.context.run_id)) == 1
    bundle = session.finish()
    assert bundle.durability == "persisted"
    value.append(bundle)
    assert len(value.history(run_id=session.context.run_id)) == 1
    with pytest.raises(AuditPersistenceError):
        value.append(bundle.model_copy(update={"status": "running"}))
    assert (
        PostgresAuditSink(
            db_url=url, tenant_id="other-" + tenant, authorize=lambda *args: True
        ).history()
        == []
    )
    from uuid import uuid4

    ctx = ExecutionContext(tenant_id=tenant)
    event = AuditEvent(id=str(uuid4()), event_type="stable", run_id=ctx.run_id)
    value.append(ProvenanceBundle(context=ctx, events=(event,)))
    extra = AuditEvent(id=str(uuid4()), event_type="rollback", run_id=ctx.run_id)
    with pytest.raises(AuditPersistenceError):
        value.append(
            ProvenanceBundle(
                context=ctx, events=(extra, event.model_copy(update={"event_type": "conflict"}))
            )
        )
    assert [row["event_type"] for row in value.history(run_id=ctx.run_id)] == ["stable"]
    continued = ExecutionContext(tenant_id=tenant)
    value.append(ProvenanceBundle(context=continued, events=(event,)))
    with pytest.raises(GovernanceError):
        value.append(ProvenanceBundle(context=continued, events=(extra,)))
    value.engine.dispose()
