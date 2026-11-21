"""Reference validation and atomic attachment of host and processing observations."""

from .composition import compose_provenance
from .provenance import (
    ArtifactVersion,
    DocumentSection,
    Interaction,
    ProvenanceBundle,
    ProvenanceEdge,
    RelatedMetadataRecord,
    RunIssue,
    RunItem,
    SectionFingerprint,
    SourceObject,
    SourceRecord,
    StoreKeyMap,
    UserFeedback,
)


def references(record):
    if isinstance(record, UserFeedback):
        return (
            *record.targets,
            *(r for r in (record.interaction_ref, record.comment_ref, record.correction_ref) if r),
        )
    if isinstance(record, Interaction):
        return (
            *record.consumed,
            *record.produced,
            *(r for r in (record.reply_to, record.message_ref) if r),
        )
    if isinstance(record, RunIssue):
        return (*record.targets, *record.occurrence_refs, *record.resolution_refs)
    if isinstance(record, StoreKeyMap):
        return (record.target, *((record.receipt_ref,) if record.receipt_ref else ()))
    return ()


def related_edges(record):
    values: list[tuple[str, str, str]] = []
    if isinstance(record, UserFeedback):
        values.extend((r.node_id, record.id, "feedback_on") for r in record.targets)
        if record.interaction_ref:
            values.append((record.interaction_ref.node_id, record.id, "feedback_on"))
        for reference in (record.comment_ref, record.correction_ref):
            if reference:
                values.append((reference.node_id, record.id, "supports_feedback"))
    elif isinstance(record, Interaction):
        values.extend((r.node_id, record.id, "consumed_by") for r in record.consumed)
        values.extend((record.id, r.node_id, "produced") for r in record.produced)
        if record.reply_to:
            values.append((record.reply_to.node_id, record.id, "replied_with"))
        if record.message_ref:
            values.append((record.message_ref.node_id, record.id, "represents_turn"))
    elif isinstance(record, RunIssue):
        values.extend((r.node_id, record.id, "issue_on") for r in record.targets)
        values.extend((r.node_id, record.id, "reported_issue") for r in record.occurrence_refs)
        values.extend((record.id, r.node_id, "resolved_by") for r in record.resolution_refs)
    elif isinstance(record, StoreKeyMap):
        values.append((record.target.node_id, record.id, "mapped_to"))
        if record.receipt_ref:
            values.append((record.receipt_ref.node_id, record.id, "observed_mapping"))
    if record.supersedes_id:
        values.append((record.supersedes_id, record.id, "superseded_by"))
    return tuple(ProvenanceEdge(parent_id=a, child_id=b, relation=r) for a, b, r in values)


def _directory(bundle):
    kinds: dict[str, set[str]] = {}
    versions: dict[str, set[str]] = {}

    def add(identity, kind, *revisions):
        if identity:
            kinds.setdefault(identity, set()).add(kind)
            versions.setdefault(identity, set()).update(v for v in revisions if v)

    context = bundle.context
    add(context.run_id, "run")
    add(context.operation_id, "operation")
    add(context.attempt_id, "attempt")
    for event in bundle.events:
        add(event.id, "event")
        add(event.run_id, "run")
        add(event.operation_id, "operation")
        add(event.attempt_id, "attempt")
    records = {r.id: r for r in bundle.records}
    aliases = {
        "document_section": "section",
        "artifact_version": "artifact",
        "user_feedback": "feedback",
        "_run_issue": "issue",
        "external_service_call": "service_call",
    }
    for record in bundle.records:
        add(record.id, "record")
        add(record.id, aliases.get(record.record_type, record.record_type))
        # Host observations are consumers of execution evidence, not producers
        # of it. Their own fields must not authenticate a dangling SDK target.
        if not isinstance(record, RelatedMetadataRecord):
            add(record.run_id, "run")
            add(record.operation_id, "operation")
            add(record.attempt_id, "attempt")
        if isinstance(record, SourceRecord):
            add(record.id, "source_record", record.record_version_id, record.upstream_revision)
        if isinstance(record, SourceObject):
            add(
                record.id,
                "source_object",
                record.version,
                record.source_version_id,
                record.upstream_revision,
            )
        if isinstance(record, ArtifactVersion):
            add(
                record.id,
                "artifact",
                record.content_sha256,
                record.storage_version,
                record.source_version_id,
            )
            add(record.logical_artifact_id, "document", record.source_version_id)
        if isinstance(record, DocumentSection):
            add(record.id, "section", record.document_generation_id, record.source_version_id)
            add(
                record.document_id,
                "document",
                record.document_generation_id,
                record.source_version_id,
            )
            add(record.document_generation_id, "document", record.source_version_id)
            for identity in record.block_ids:
                add(identity, "block", record.document_generation_id, record.source_version_id)
        if isinstance(record, SectionFingerprint):
            for span in record.spans:
                add(span.block_id, "block", record.source_version_id)
        if isinstance(record, RunItem):
            for identity in record.output_ids:
                add(identity, "output")
    for edge in bundle.edges:
        parent = records.get(edge.parent_id)
        child = records.get(edge.child_id)
        if edge.relation == "enveloped_as" and isinstance(child, ArtifactVersion):
            add(
                edge.parent_id,
                "document" if child.artifact_kind == "parsed" else "output",
                child.source_version_id,
            )
        if edge.relation == "fingerprints" and isinstance(parent, SectionFingerprint):
            add(edge.child_id, "chunk", parent.source_version_id)
        if edge.relation == "sliced_as" and "block" in kinds.get(edge.parent_id, ()):
            add(edge.child_id, "chunk")
    for edge in bundle.edges:
        if edge.relation == "embedded_as" and "chunk" in kinds.get(edge.parent_id, ()):
            add(edge.child_id, "embedding")
    return kinds, versions


def validate_related(bundle):
    """Validate only auxiliary invariants; legacy stage graphs may still be assembling."""
    kinds, versions = _directory(bundle)
    records = {r.id: r for r in bundle.records}
    edges = set(bundle.edges)
    for record in bundle.records:
        if not isinstance(record, RelatedMetadataRecord):
            continue
        for reference in references(record):
            if reference.scope == "sdk":
                if reference.kind not in kinds.get(reference.identity, ()):
                    raise ValueError("Dangling or incorrectly typed SDK lineage reference")
                if reference.version is not None and reference.version not in versions.get(
                    reference.identity, ()
                ):
                    raise ValueError("SDK lineage reference version does not match known evidence")
        if not set(related_edges(record)) <= edges:
            raise ValueError("Related metadata is missing its declared lineage relationships")
        seen, current = {record.id}, record
        while current.supersedes_id:
            previous = records.get(current.supersedes_id)
            if previous is None or type(previous) is not type(record):
                raise ValueError("Supersession reference must identify the same record kind")
            if previous.id in seen:
                raise ValueError("Metadata supersession contains a cycle")
            if (
                isinstance(record, RunIssue)
                and isinstance(previous, RunIssue)
                and previous.issue_id != record.issue_id
            ):
                raise ValueError("Issue resolution belongs to a different issue")
            if (
                isinstance(record, StoreKeyMap)
                and isinstance(previous, StoreKeyMap)
                and previous.target != record.target
            ):
                raise ValueError("Mapping supersession belongs to a different entity version")
            seen.add(previous.id)
            current = previous
        if (
            isinstance(record, Interaction)
            and record.reply_to
            and record.reply_to.node_id == record.id
        ):
            raise ValueError("An interaction cannot reply to itself")


def compose_related(consumer, records):
    if any(not isinstance(record, RelatedMetadataRecord) for record in records):
        raise ValueError(
            "record_related accepts feedback, interactions, issues and storage mappings"
        )
    incoming = ProvenanceBundle(
        context=consumer.context, records=tuple(records), completeness="complete"
    )
    candidate = compose_provenance(consumer, incoming)
    identities = {record.id for record in records}
    edges = dict.fromkeys(candidate.edges)
    for record in candidate.records:
        if record.id in identities:
            edges.update(dict.fromkeys(related_edges(record)))
            edges[
                ProvenanceEdge(
                    parent_id=consumer.context.operation_id, child_id=record.id, relation="observed"
                )
            ] = None
    candidate = ProvenanceBundle.model_validate(
        {
            **candidate.model_dump(),
            "edges": tuple(edges),
        }
    )
    validate_related(candidate)
    return candidate


def attach_metadata(bundle, *records, context=None, sink=None):
    """Append explicit host observations in a fresh run, without performing host actions."""
    from .audit import AuditSession
    from .client import child_context

    bundle = ProvenanceBundle.model_validate(bundle.model_dump())
    execution = context or child_context(bundle.context)
    if execution.run_id == bundle.context.run_id:
        raise ValueError("Metadata attachment requires a new consumer run")
    if execution.tenant_id != bundle.context.tenant_id:
        raise ValueError("Metadata attachment crosses tenant scope")
    if execution.parent_run_id not in (None, bundle.context.run_id):
        raise ValueError("Metadata attachment parent must be the producer run")
    execution = execution.model_copy(update={"parent_run_id": bundle.context.run_id})
    session = AuditSession(execution, sink=sink)
    # Validate imports and additions together before any persistence.
    session.import_provenance(bundle)
    session.record_related(*records)
    session.event("metadata.attached", details={"record_count": len(records)})
    return session.finish(output_ids=[record.id for record in records])
