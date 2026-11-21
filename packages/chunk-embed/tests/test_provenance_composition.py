"""Acceptance rules for imported evidence, through the shared audit interface."""

import pytest
from chunk_embed.audit import AuditSession, MemoryAuditSink
from chunk_embed.errors import ConflictError, GovernanceError, ValidationFailure
from chunk_embed.provenance import AuditEvent, DataSource, ExecutionContext, ProvenanceBundle


@pytest.mark.parametrize(
    ("current", "incoming", "expected"),
    [
        ("complete", "complete", "complete"),
        ("complete", "unknown", "unknown"),
        ("unknown", "complete", "unknown"),
        ("unknown", "unknown", "unknown"),
        ("partial", "complete", "partial"),
        ("complete", "partial", "partial"),
        ("partial", "unknown", "partial"),
        ("unknown", "partial", "partial"),
        ("partial", "partial", "partial"),
    ],
)
def test_composition_cannot_upgrade_incomplete_evidence(current, incoming, expected):
    session = AuditSession(bundle=ProvenanceBundle(completeness=current))
    session.import_provenance(ProvenanceBundle(completeness=incoming))
    assert session.bundle.completeness == expected


def test_import_retains_producer_evidence_without_adopting_execution_or_durability():
    consumer = ExecutionContext(tenant_id="tenant", run_id="consumer", ingestion_id="current")
    session = AuditSession(consumer)
    producer = ExecutionContext(tenant_id="tenant", run_id="producer", ingestion_id="original")
    event = AuditEvent(id="original-event", event_type="captured", run_id="producer")
    record = DataSource(id="source", kind="file", created_at=None, tenant_id="tenant")
    upstream = ProvenanceBundle(
        context=producer,
        records=(record,),
        events=(event,),
        completeness="partial",
        missing_source_ids=("missing-a",),
        status="complete",
        durability="persisted",
        output_ids=("upstream-output",),
    )
    session.import_provenance(upstream, upstream)
    assert session.bundle.context == consumer
    assert session.bundle.events == (event,)
    assert session.bundle.records == (record,)
    assert session.bundle.status == "running"
    assert session.bundle.durability == "returned_only"
    assert session.bundle.output_ids == ()
    assert session.bundle.missing_source_ids == ("missing-a",)


@pytest.mark.parametrize("conflict_kind", ["event", "record"])
def test_entire_multi_bundle_import_is_atomic_on_immutable_identity_conflict(conflict_kind):
    sink = MemoryAuditSink()
    session = AuditSession(sink=sink)
    event = session.event("original")
    record = DataSource(id="stable-source", kind="file", created_at=None)
    session.record(record)
    before = session.bundle
    first = ProvenanceBundle(records=(DataSource(id="new-source", kind="file"),))
    conflicting = ProvenanceBundle(
        events=(event.model_copy(update={"event_type": "changed"}),)
        if conflict_kind == "event"
        else (),
        records=(record.model_copy(update={"kind": "database"}),)
        if conflict_kind == "record"
        else (),
    )
    with pytest.raises(ConflictError) as failure:
        session.import_provenance(first, conflicting)
    assert session.bundle is before
    assert failure.value.provenance is before
    assert sink.bundles == []


@pytest.mark.parametrize("scope_location", ["context", "record"])
def test_cross_tenant_import_rejects_the_whole_batch(scope_location):
    session = AuditSession(ExecutionContext(tenant_id="consumer"))
    before = session.bundle
    foreign = ProvenanceBundle(
        context=ExecutionContext(tenant_id="other" if scope_location == "context" else None),
        records=(DataSource(kind="file", tenant_id="other"),) if scope_location == "record" else (),
    )
    with pytest.raises(GovernanceError):
        session.import_provenance(ProvenanceBundle(), foreign)
    assert session.bundle is before


def test_missing_sources_are_stable_and_cannot_be_cleared_by_later_complete_evidence():
    session = AuditSession()
    session.import_provenance(
        ProvenanceBundle(missing_source_ids=("a", "b")),
        ProvenanceBundle(completeness="partial", missing_source_ids=("b", "c")),
    )
    session.import_provenance(ProvenanceBundle(completeness="complete"))
    assert session.bundle.completeness == "partial"
    assert session.bundle.missing_source_ids == ("a", "b", "c")


def test_conflicting_identities_inside_one_bundle_are_not_silently_deduplicated():
    event = AuditEvent(id="duplicate", event_type="first", run_id="producer")
    upstream = ProvenanceBundle(events=(event, event.model_copy(update={"event_type": "second"})))
    session = AuditSession()
    before = session.bundle
    with pytest.raises(ConflictError):
        session.import_provenance(upstream)
    assert session.bundle is before


def test_import_into_terminal_session_is_rejected():
    session = AuditSession()
    before = session.finish()
    with pytest.raises(ValueError, match="terminal"):
        session.import_provenance(ProvenanceBundle())
    assert session.bundle is before


@pytest.mark.parametrize("nonfinite", [float("nan"), float("inf"), -float("inf")])
def test_invalid_metadata_is_not_sanitized_into_an_existing_event_identity(nonfinite):
    event = AuditEvent(
        id="same-event", event_type="observed", run_id="producer", details={"score": None}
    )
    session = AuditSession(bundle=ProvenanceBundle(events=(event,)))
    before = session.bundle
    invalid = ProvenanceBundle(events=(event.model_copy(update={"details": {"score": nonfinite}}),))
    with pytest.raises(ValidationFailure):
        session.import_provenance(invalid)
    assert session.bundle is before
