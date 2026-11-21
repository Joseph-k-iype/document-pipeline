from datetime import UTC, datetime

import pytest
from chunk_embed import provenance as p
from chunk_embed.audit import AuditSession, MemoryAuditSink
from chunk_embed.errors import ConflictError
from postgres_test_support import postgres_test_url


def host(identity, kind="answer"):
    return p.LineageReference(scope="host", namespace="host-app", kind=kind, identity=identity)


def test_interaction_feedback_and_store_mapping_form_explicit_lineage():
    session = AuditSession(p.ExecutionContext(tenant_id="t"))
    source, answer = host("source", "document"), host("answer")
    turn = p.Interaction(
        id="turn",
        session_ref="session",
        role="assistant",
        occurred_at=datetime.now(UTC),
        consumed=(source,),
        produced=(answer,),
        tenant_id="t",
    )
    feedback = p.UserFeedback(
        id="feedback",
        targets=(answer,),
        signal="rating",
        rating_value=4,
        rating_scheme_ref="five-stars-v1",
        interaction_ref=p.LineageReference(identity="turn", kind="interaction"),
    )
    mapping = p.StoreKeyMap(
        id="mapping",
        target=answer,
        store_ref="search-index",
        namespace="answers",
        key="answer-42",
        storage_version="v3",
    )
    session.record_related(feedback, mapping, turn)
    bundle = session.finish()
    assert bundle.schema_version == "1.2"
    assert p.ProvenanceBundle.model_validate_json(bundle.model_dump_json()) == bundle
    assert bundle.interactions == (turn,)
    assert bundle.user_feedback == (feedback,)
    assert bundle.store_key_maps == (mapping,)
    edges = {(e.parent_id, e.child_id, e.relation) for e in bundle.edges}
    assert (source.node_id, "turn", "consumed_by") in edges
    assert ("turn", answer.node_id, "produced") in edges
    assert (answer.node_id, "feedback", "feedback_on") in edges
    assert (answer.node_id, "mapping", "mapped_to") in edges
    assert ("turn", "feedback", "feedback_on") in edges


def test_related_attachment_rejects_dangling_reference_without_partial_mutation():
    session = AuditSession()
    before = session.bundle
    valid = p.StoreKeyMap(target=host("a"), store_ref="s", namespace="n", key="k")
    invalid = p.UserFeedback(
        targets=(p.LineageReference(identity="invented", kind="section"),),
        signal="flag",
        flag_code="bad-reading-order",
    )
    with pytest.raises(ValueError, match="reference"):
        session.record_related(valid, invalid)
    assert session.bundle is before


def test_auxiliary_records_cannot_cross_tenant_or_change_existing_identity():
    session = AuditSession(p.ExecutionContext(tenant_id="t"))
    record = p.StoreKeyMap(id="map", target=host("a"), store_ref="s", namespace="n", key="k")
    session.record_related(record)
    before = session.bundle
    with pytest.raises(ConflictError):
        session.record_related(record.model_copy(update={"key": "changed"}))
    assert session.bundle is before
    with pytest.raises(Exception) as error:
        session.record_related(record.model_copy(update={"id": "foreign", "tenant_id": "other"}))
    assert error.value.code == "policy_denied"
    assert session.bundle is before


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf")])
def test_ratings_reject_nonfinite_values(value):
    with pytest.raises(ValueError):
        p.UserFeedback(
            targets=(host("a"),), signal="rating", rating_value=value, rating_scheme_ref="s"
        )


def test_numeric_ratings_need_a_scheme_and_corrections_need_a_reference():
    with pytest.raises(ValueError):
        p.UserFeedback(targets=(host("a"),), signal="rating", rating_value=1)
    with pytest.raises(ValueError):
        p.UserFeedback(targets=(host("a"),), signal="correction")
    p.UserFeedback(
        targets=(host("a"),), signal="correction", correction_ref=host("fix", "artifact")
    )


@pytest.mark.parametrize(
    "key",
    [
        "https://u:password@example.test/file",
        "https://example.test/file?X-Amz-Signature=abc",
        "s3://bucket/file?token=abc",
        "Bearer abc",
    ],
)
def test_store_keys_reject_credentials_and_signed_access_urls(key):
    with pytest.raises(ValueError):
        p.StoreKeyMap(target=host("a"), store_ref="s", namespace="n", key=key)


def test_resolution_appends_history_and_rejects_supersession_cycles():
    session = AuditSession()
    occurrence = session.event("attempt.failed")
    issue = p.RunIssue(
        id="initial",
        issue_id="issue",
        stage="parse",
        code="engine_failed",
        severity="error",
        targets=(p.LineageReference(identity=session.context.operation_id, kind="operation"),),
        occurrence_refs=(p.LineageReference(identity=occurrence.id, kind="event"),),
    )
    session.record_related(issue)
    accepted = session.event("attempt.accepted")
    resolved = issue.model_copy(
        update={
            "id": "resolution",
            "state": "recovered",
            "supersedes_id": issue.id,
            "resolution_refs": (p.LineageReference(identity=accepted.id, kind="event"),),
        }
    )
    session.record_related(resolved)
    assert [i.state for i in session.bundle.run_issues] == ["open", "recovered"]
    cyclic = issue.model_copy(update={"id": "cycle-a", "supersedes_id": "cycle-b"})
    other = issue.model_copy(update={"id": "cycle-b", "supersedes_id": "cycle-a"})
    before = session.bundle
    with pytest.raises(ValueError, match="cycle"):
        session.record_related(cyclic, other)
    assert session.bundle is before


def test_host_attachment_creates_new_run_and_preserves_incompleteness():
    from chunk_embed.metadata import attach_metadata

    producer = AuditSession(p.ExecutionContext(tenant_id="t"))
    producer._update(completeness="partial", missing_source_ids=("missing",))
    original = producer.finish()
    feedback = p.UserFeedback(targets=(host("answer"),), signal="flag", flag_code="wrong")
    sink = MemoryAuditSink()
    attached = attach_metadata(original, feedback, sink=sink)
    assert attached.context.run_id != original.context.run_id
    assert attached.context.parent_run_id == original.context.run_id
    assert original.status == "complete"
    assert attached.completeness == "partial"
    assert attached.missing_source_ids == ("missing",)
    assert attached.user_feedback == (feedback,)
    assert sink.bundles[-1].status == "complete"


def test_terminal_failure_records_one_content_free_issue():
    session = AuditSession()
    error = RuntimeError("private source and password=secret")
    session.fail(error)
    session.fail(error)
    assert len(session.bundle.run_issues) == 1
    assert session.bundle.run_issues[0].code == "RuntimeError"
    assert "private source" not in session.bundle.model_dump_json()
    assert session.bundle.run_issues[0].record_type == "_run_issue"


def test_optional_openlineage_summary_omits_physical_keys_and_messages():
    from chunk_embed.exporters import to_openlineage_events

    session = AuditSession()
    session.record_related(
        p.StoreKeyMap(
            target=host("a"),
            store_ref="s",
            namespace="n",
            key="protected-object-key",
        )
    )
    bundle = session.finish()
    ordinary = to_openlineage_events(bundle)
    detailed = to_openlineage_events(bundle, include_metadata_summary=True)
    assert "documentParserMetadata" not in str(ordinary)
    assert "documentParserMetadata" in str(detailed)
    assert "protected-object-key" not in str(detailed)


def test_persisted_mapping_requires_authorization_for_embedded_target_references(tmp_path):
    sa = pytest.importorskip("sqlalchemy")
    from chunk_embed.postgres import PostgresAuditSink

    engine = sa.create_engine(postgres_test_url("" + str(tmp_path / "audit.db")))
    allowed = {"mapping"}
    sink = PostgresAuditSink(
        engine=engine,
        tenant_id="t",
        authorize=lambda tenant, action, subject: subject in allowed,
    )
    sink.initialize()
    session = AuditSession(p.ExecutionContext(tenant_id="t"), sink=sink)
    target = host("protected-answer")
    session.record_related(
        p.StoreKeyMap(
            id="mapping",
            target=target,
            store_ref="search",
            namespace="answers",
            key="protected-key",
        )
    )
    session.finish()
    hidden = sink.lineage("mapping", include_source_metadata=True)
    assert "protected-key" not in str(hidden)
    assert "protected-answer" not in str(hidden)
    allowed.add(target.node_id)
    visible = sink.lineage("mapping", include_source_metadata=True)
    assert any(record.get("key") == "protected-key" for record in visible["records"])
    engine.dispose()


def test_related_record_cannot_authenticate_its_own_sdk_execution_reference():
    session = AuditSession()
    before = session.bundle
    feedback = p.UserFeedback(
        operation_id="never-executed",
        targets=(p.LineageReference(identity="never-executed", kind="operation"),),
        signal="flag",
        flag_code="wrong",
    )
    with pytest.raises(ValueError, match="reference"):
        session.record_related(feedback)
    assert session.bundle is before


def test_terminal_issue_is_not_duplicated_when_audit_persistence_is_retried():
    class UnavailableSink:
        durable = True

        def append(self, bundle):
            raise RuntimeError("unavailable")

    session = AuditSession(sink=UnavailableSink())
    error = RuntimeError("private payload")
    session.fail(error)
    first = session.bundle
    session.fail(error)
    assert session.bundle.run_issues == first.run_issues
    assert session.bundle.events == first.events
    assert session.bundle.status == "failed"
    assert session.bundle.durability == "partial"


def test_signed_access_urls_are_rejected_in_references_and_turn_metadata():
    signed = "https://objects.example/item?X-Amz-Signature=secret"
    with pytest.raises(ValueError):
        host(signed, "artifact")
    with pytest.raises(ValueError):
        p.Interaction(session_ref=signed, role="user", occurred_at=datetime.now(UTC))


def test_host_attachment_binds_explicit_context_to_producer_run():
    from chunk_embed import attach_metadata

    original = AuditSession(p.ExecutionContext(tenant_id="t")).finish()
    context = p.ExecutionContext(tenant_id="t")
    record = p.StoreKeyMap(target=host("a"), store_ref="s", namespace="n", key="k")
    result = attach_metadata(original, record, context=context)
    assert result.context.parent_run_id == original.context.run_id
    assert result.context.run_id == context.run_id
    with pytest.raises(ValueError, match="parent"):
        attach_metadata(original, record, context=context.model_copy(update={"parent_run_id": "x"}))


def test_sdk_source_reference_versions_require_known_upstream_evidence():
    session = AuditSession()
    source = p.SourceRecord(
        id="row", source_id="dataset", logical_record_id="42", record_version_id="snapshot-7"
    )
    session.record(source)
    reference = p.LineageReference(identity="row", kind="source_record", version="snapshot-7")
    mapping = p.StoreKeyMap(target=reference, store_ref="s", namespace="n", key="k")
    session.record_related(mapping)
    before = session.bundle
    with pytest.raises(ValueError, match="version"):
        session.record_related(
            mapping.model_copy(
                update={"id": "bad", "target": reference.model_copy(update={"version": "unknown"})}
            )
        )
    assert session.bundle is before


def test_issues_require_occurrence_evidence():
    with pytest.raises(ValueError):
        p.RunIssue(stage="host", code="bad", severity="warning", targets=(host("a"),))


def test_one_to_many_mappings_preserve_mixed_versions_and_import_idempotence():
    session = AuditSession()
    source = p.SourceRecord(
        id="row", source_id="dataset", logical_record_id="42", record_version_id="snapshot-7"
    )
    session.record(source)
    target = p.LineageReference(identity=source.id, kind="source_record", version="snapshot-7")
    maps = tuple(
        p.StoreKeyMap(target=target, store_ref=store, namespace="n", key="42", storage_version="v9")
        for store in ("index", "warehouse")
    )
    session.record_related(*maps)
    original = session.finish()
    consumer = AuditSession()
    consumer.import_provenance(original, original)
    consumer.record_related(*maps)
    attached = consumer.finish()
    assert len(attached.store_key_maps) == 2
    assert attached.source_records[0].schema_version == "1.1"
    assert attached.schema_version == "1.2"
    assert p.ProvenanceBundle.model_validate_json(attached.model_dump_json()) == attached
    assert {m.target.version for m in attached.store_key_maps} == {"snapshot-7"}
    assert {m.storage_version for m in attached.store_key_maps} == {"v9"}


def test_cancellation_creates_one_content_free_issue_with_actual_occurrence():
    from asyncio import CancelledError

    session = AuditSession()
    session.fail(CancelledError("private text"))
    session.fail(CancelledError("private text"))
    assert session.bundle.status == "cancelled"
    assert len(session.bundle.run_issues) == 1
    issue = session.bundle.run_issues[0]
    assert issue.occurrence_refs[0].identity == session.bundle.events[0].id
    assert session.bundle.events[0].event_type == "operation.cancelled"
    assert "private text" not in session.bundle.model_dump_json()


@pytest.mark.parametrize(
    "fields",
    [
        {"annotations": {"download_url": "https://objects.example/item?X-Amz-Signature=secret"}},
        {"policy_refs": ("https://objects.example/item?X-Amz-Signature=secret",)},
        {"annotations": {"refs": [{"uri": "https://objects.example/item?sig=secret"}]}},
    ],
)
def test_signed_urls_cannot_hide_in_new_record_containers(fields):
    with pytest.raises(ValueError):
        p.StoreKeyMap(target=host("a"), store_ref="s", namespace="n", key="k", **fields)


@pytest.mark.parametrize("field", ["comment_ref", "correction_ref"])
def test_feedback_text_references_identify_protected_artifacts(field):
    with pytest.raises(ValueError, match="artifact"):
        p.UserFeedback(
            targets=(host("answer"),), signal="flag", flag_code="wrong", **{field: host("text")}
        )
