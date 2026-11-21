import pytest
from chunk_embed.audit import AuditSession, MemoryAuditSink
from chunk_embed.errors import AuditPersistenceError, GovernanceError
from chunk_embed.provenance import ExecutionContext


def test_returned_audit_preserves_causal_edges_and_failure_without_raw_error():
    session = AuditSession()
    intent = session.event("embedding.requested", subject_id="batch")
    session.event("embedding.accepted", subject_id="receipt", parents=[intent.id])
    error = RuntimeError("password=private raw request")
    session.fail(error)
    assert error.provenance is session.bundle
    assert session.bundle.status == "failed"
    assert session.bundle.edges[0].parent_id == intent.id
    assert "private" not in session.bundle.model_dump_json()


def test_checkpoint_uses_explicit_sink_and_reports_memory_as_not_durable():
    sink = MemoryAuditSink()
    session = AuditSession(sink=sink)
    session.event("intent")
    session.checkpoint()
    assert len(sink.history(run_id=session.context.run_id)) == 1
    bundle = session.finish(output_ids=["output"])
    assert bundle.durability == "returned_only"
    assert bundle.output_ids == ("output",)


def test_durable_requirement_fails_before_operation_and_partial_failure_preserves_bundle():
    with pytest.raises(GovernanceError):
        AuditSession(require_durable=True)

    class BrokenSink:
        durable = True

        def append(self, bundle):
            raise OSError("credential=secret")

    session = AuditSession(sink=BrokenSink())
    session.event("intent")
    with pytest.raises(AuditPersistenceError) as caught:
        session.checkpoint()
    assert caught.value.provenance.durability == "partial"
    original = RuntimeError("original")
    session.fail(original)
    assert original.provenance.durability == "partial"
    assert original.provenance.status == "failed"
    assert "secret" not in original.provenance.model_dump_json()


def test_audit_rejects_secret_details_and_terminal_reopening():
    session = AuditSession(context=ExecutionContext(tenant_id="t"))
    with pytest.raises(ValueError):
        session.event("call", details={"api_key": "secret"})
    with pytest.raises(ValueError):
        session.event("call", details={"text": "raw content"})
    session.finish()
    with pytest.raises(ValueError):
        session.event("new")


def test_failed_final_acceptance_never_claims_complete():
    class RejectedAcceptance:
        durable = True

        def append(self, bundle):
            if bundle.status == "complete":
                raise OSError("unavailable")

    session = AuditSession(sink=RejectedAcceptance())
    with pytest.raises(AuditPersistenceError) as caught:
        session.finish()
    session.fail(caught.value)
    assert caught.value.provenance.status == "failed"


def test_cancellation_has_distinct_terminal_state_and_audit_event():
    import asyncio

    session = AuditSession()
    error = asyncio.CancelledError()
    session.fail(error)
    assert session.bundle.status == "cancelled"
    assert session.bundle.events[-1].event_type == "operation.cancelled"
    assert error.provenance == session.bundle
