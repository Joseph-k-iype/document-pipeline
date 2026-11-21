"""Shared observations compose without changing historical extraction snapshots."""

from chunk_embed import provenance as p
from entity_extract.metadata import MetadataBundle


def host(identity, kind="answer"):
    return p.LineageReference(scope="host", namespace="host-app", kind=kind, identity=identity)


def test_shared_observations_round_trip_with_mixed_record_versions():
    from entity_extract.metadata import KGRun

    records = (
        KGRun(id="kg", strategy="llm_joint"),
        p.UserFeedback(id="feedback", targets=(host("answer"),), signal="flag", flag_code="wrong"),
        p.RunIssue(
            id="issue",
            stage="extract",
            code="support.missing",
            severity="warning",
            targets=(host("answer"),),
            occurrence_refs=(host("attempt", "attempt"),),
        ),
        p.StoreKeyMap(
            id="mapping", target=host("answer"), store_ref="graph", namespace="candidates", key="42"
        ),
    )
    bundle = MetadataBundle(records=records)
    assert bundle.schema_version == "1.2"
    assert MetadataBundle.model_validate_json(bundle.model_dump_json()).records == records
    assert [r.schema_version for r in bundle.records] == ["1.0", "1.2", "1.2", "1.2"]


def test_historical_extraction_payloads_keep_their_wire_shape():
    from entity_extract.metadata import LegacyRunIssue, LegacyStoreKeyMap, LegacyUserFeedback

    records = (
        LegacyRunIssue(id="old-issue", code="missing", stage="extract", affected_refs=("answer",)),
        LegacyUserFeedback(
            id="old-feedback",
            target_ref="answer",
            target_version="v1",
            feedback_actor_ref="reviewer",
            category="evidence",
        ),
        LegacyStoreKeyMap(
            id="old-mapping",
            object_id="answer",
            object_version="v1",
            store_ref="graph",
            namespace="n",
            key_ref="42",
            storage_version="v1",
            receipt_ref="receipt",
        ),
    )
    payload = {
        "schema_version": "1.0",
        "records": [r.model_dump(mode="json") for r in records],
        "edges": [],
    }
    restored = MetadataBundle.model_validate(payload)
    assert restored.model_dump(mode="json") == payload
    assert tuple(type(r) for r in restored.records) == (
        LegacyRunIssue,
        LegacyUserFeedback,
        LegacyStoreKeyMap,
    )


def test_canonical_names_are_identical_to_the_upstream_contracts_and_explicit_issue_projection():
    from entity_extract.metadata import RunIssue, StoreKeyMap, UserFeedback, legacy_projection

    assert (RunIssue, StoreKeyMap, UserFeedback) == (p.RunIssue, p.StoreKeyMap, p.UserFeedback)
    issue = p.RunIssue(
        id="issue",
        stage="extract",
        code="missing",
        severity="warning",
        targets=(host("answer"),),
        occurrence_refs=(host("attempt", "attempt"),),
    )
    projected = legacy_projection(issue)
    assert projected.record_type == "run_issue" and projected.id == issue.id
    assert projected.affected_refs == (host("answer").node_id,)
    assert issue.record_type == "_run_issue" and issue.schema_version == "1.2"


def test_source_to_extraction_preserves_upstream_shared_observations_and_edges():
    from types import SimpleNamespace

    from chunk_embed import ChunkDocument
    from chunk_embed.audit import AuditSession
    from entity_extract import ExtractionClient
    from test_client import Provider

    producer = AuditSession(p.ExecutionContext(tenant_id="t"))
    feedback = p.UserFeedback(
        id="feedback", tenant_id="t", targets=(host("answer"),), signal="flag", flag_code="wrong"
    )
    producer.record_related(feedback)
    upstream = producer.finish()
    source = SimpleNamespace(
        document=ChunkDocument.from_document("Alice works at Acme."), provenance=upstream
    )
    result = ExtractionClient({"strategy": "llm_joint"}, provider=Provider()).extract(
        source, context=p.ExecutionContext(tenant_id="t")
    )
    assert feedback in result.metadata.records
    assert set(upstream.edges) <= set(result.metadata.edges)
    assert result.metadata.schema_version == "1.2"
    assert result.provenance.context.run_id != upstream.context.run_id


def test_authorized_serialization_rechecks_typed_reference_permissions():
    import pytest
    from entity_extract.errors import SecurityPolicyError

    allowed = True
    feedback = p.UserFeedback(
        targets=(host("protected-answer"),), signal="flag", flag_code="wrong", tenant_id="t"
    )
    bundle = MetadataBundle(records=(feedback,))

    def authorize(action, target):
        return allowed or not isinstance(target, p.LineageReference)

    assert (
        bundle.authorized_dump(context=p.ExecutionContext(tenant_id="t"), authorize=authorize)[
            "records"
        ][0]["id"]
        == feedback.id
    )
    allowed = False
    with pytest.raises(SecurityPolicyError):
        bundle.authorized_dump(context=p.ExecutionContext(tenant_id="t"), authorize=authorize)


def test_lifecycle_shared_feedback_preserves_supersession_and_has_its_own_execution():
    from entity_extract.lifecycle import LifecycleClient
    from entity_extract.storage import MemoryMetadataStore

    store = MemoryMetadataStore(tenant_id="t")
    client = LifecycleClient(store, authorize=lambda *args: True)
    first = client.record(
        p.UserFeedback(
            id="feedback-1",
            tenant_id="t",
            targets=(host("answer"),),
            signal="flag",
            flag_code="wrong",
        )
    )
    second = client.record(
        p.UserFeedback(
            id="feedback-2",
            supersedes_id="feedback-1",
            tenant_id="t",
            targets=(host("answer"),),
            signal="flag",
            flag_code="resolved",
        )
    )
    assert second.records[0].supersedes_id == first.records[0].id
    assert second.records[0].run_id == second.provenance.context.run_id
    assert second.provenance.context.run_id != first.provenance.context.run_id
    assert store.get("feedback-1") == first.records[0]
    assert any(
        e.relation == "superseded_by" and e.parent_id == "feedback-1" and e.child_id == "feedback-2"
        for e in second.metadata.edges
    )


def test_lifecycle_shared_observations_validate_evidence_before_storage_and_recheck_references():
    import pytest
    from entity_extract.errors import SecurityPolicyError
    from entity_extract.lifecycle import LifecycleClient
    from entity_extract.storage import MemoryMetadataStore

    store = MemoryMetadataStore(tenant_id="t")
    client = LifecycleClient(
        store, authorize=lambda action, target: not isinstance(target, p.LineageReference)
    )
    denied = p.UserFeedback(
        id="denied", tenant_id="t", targets=(host("answer"),), signal="flag", flag_code="wrong"
    )
    with pytest.raises(SecurityPolicyError):
        client.record(denied)
    assert store.get("denied") is None
    client = LifecycleClient(store, authorize=lambda *args: True)
    dangling = p.UserFeedback(
        id="dangling",
        tenant_id="t",
        targets=(p.LineageReference(kind="section", identity="missing-section"),),
        signal="flag",
        flag_code="wrong",
    )
    with pytest.raises(ValueError, match="reference"):
        client.record(dangling)
    assert store.get("dangling") is None


def test_lifecycle_resolves_sdk_references_against_supplied_producer_evidence():
    import pytest
    from chunk_embed.audit import AuditSession
    from entity_extract.lifecycle import LifecycleClient
    from entity_extract.storage import MemoryMetadataStore

    producer = AuditSession(p.ExecutionContext(tenant_id="t"))
    producer.record(
        p.SourceRecord(
            id="source",
            source_id="file",
            logical_record_id="file",
            record_version_id="v1",
            kind="file",
            tenant_id="t",
        )
    )
    evidence = producer.finish()
    store = MemoryMetadataStore(tenant_id="t")
    client = LifecycleClient(store, authorize=lambda *args: True)
    feedback = p.UserFeedback(
        id="feedback",
        tenant_id="t",
        targets=(p.LineageReference(kind="source_record", identity="source", version="v1"),),
        signal="flag",
        flag_code="wrong",
    )
    result = client.record(feedback, provenance=evidence)
    assert result.records[0].targets == feedback.targets
    assert result.provenance.context.run_id != producer.context.run_id
    mismatched = feedback.model_copy(
        update={
            "id": "bad-version",
            "targets": (p.LineageReference(kind="source_record", identity="source", version="v2"),),
        }
    )
    with pytest.raises(ValueError, match="version"):
        client.record(mismatched, provenance=evidence)
    assert store.get("bad-version") is None


def test_lifecycle_shared_issue_and_mapping_preserve_immutable_supersession_evidence():
    import pytest
    from entity_extract.lifecycle import LifecycleClient
    from entity_extract.storage import MemoryMetadataStore

    store = MemoryMetadataStore(tenant_id="t")
    client = LifecycleClient(store, authorize=lambda *args: True)
    issue = p.RunIssue(
        id="issue-1",
        issue_id="stable-issue",
        tenant_id="t",
        stage="extract",
        code="timeout",
        severity="error",
        targets=(host("answer"),),
        occurrence_refs=(host("attempt-1", "attempt"),),
    )
    first = client.record(issue)
    recovered = client.record(
        p.RunIssue(
            id="issue-2",
            issue_id="stable-issue",
            supersedes_id="issue-1",
            tenant_id="t",
            stage="extract",
            code="timeout",
            severity="error",
            state="recovered",
            targets=issue.targets,
            occurrence_refs=issue.occurrence_refs,
            resolution_refs=(host("attempt-2", "attempt"),),
        )
    )
    assert recovered.records[0].issue_id == first.records[0].issue_id
    assert store.get("issue-1").state == "open"
    assert recovered.records[0].resolution_refs[0].identity == "attempt-2"
    mapping = p.StoreKeyMap(
        id="mapping-1",
        tenant_id="t",
        target=host("answer"),
        store_ref="graph",
        namespace="candidate",
        key="42",
    )
    client.record(mapping)
    changed_target = mapping.model_copy(
        update={"id": "mapping-2", "supersedes_id": "mapping-1", "target": host("different-answer")}
    )
    with pytest.raises(ValueError, match="different entity version"):
        client.record(changed_target)
    assert store.get("mapping-2") is None


def test_authorized_serialization_does_not_expose_denied_lineage_neighbors():
    import pytest
    from entity_extract.errors import SecurityPolicyError

    bundle = MetadataBundle(
        edges=(
            p.ProvenanceEdge(
                parent_id="private-source", child_id="output", relation="derived_from"
            ),
        )
    )
    with pytest.raises(SecurityPolicyError):
        bundle.authorized_dump(
            context=p.ExecutionContext(tenant_id="t"),
            authorize=lambda action, target: getattr(target, "identity", None) != "private-source",
        )


def test_identical_bytes_in_distinct_logical_documents_have_distinct_synthetic_source_records():
    from chunk_embed import ChunkDocument
    from entity_extract import ExtractionClient
    from entity_extract.storage import MemoryMetadataStore
    from test_client import Provider

    original = ChunkDocument.from_text("Alice works at Acme.")
    documents = [
        ChunkDocument.model_validate(
            {
                **original.model_dump(),
                "document_id": name,
                "generation_id": name + "-generation",
                "source": {**original.source.model_dump(), "document_id": name},
            }
        )
        for name in ("document-a", "document-b")
    ]
    store = MemoryMetadataStore(tenant_id="t")
    client = ExtractionClient({"strategy": "llm_joint"}, provider=Provider(), metadata_store=store)
    results = [
        client.extract(document, context=p.ExecutionContext(tenant_id="t"))
        for document in documents
    ]
    sources = [
        next(r for r in result.metadata.records if r.record_type == "source_record")
        for result in results
    ]
    assert len({r.id for r in sources}) == 2
    assert {r.logical_record_id for r in sources} == {"document-a", "document-b"}
    assert len({r.record_version_id for r in sources}) == 1
    assert store.get(sources[0].id) == sources[0]
    assert store.get(sources[1].id) == sources[1]
