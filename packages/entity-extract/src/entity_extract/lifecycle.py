"""Host-authorized lifecycle snapshots with independent audit executions."""

from dataclasses import dataclass

from chunk_embed.audit import AuditSession
from chunk_embed.provenance import ExecutionContext, RelatedMetadataRecord

from .errors import SecurityPolicyError, ValidationFailure
from .metadata import MetadataBundle, metadata_references
from .storage import revision


@dataclass(frozen=True)
class LifecycleResult:
    metadata: MetadataBundle
    provenance: object

    @property
    def records(self):
        return self.metadata.records


class LifecycleClient:
    def __init__(self, store, *, authorize=None, monitor=None, sink=None):
        self.store, self.authorize, self.monitor, self.sink = store, authorize, monitor, sink

    def record(self, record, *, context=None, provenance=None):
        record = MetadataBundle.model_validate(
            {"records": [record.model_dump(mode="json")]}
        ).records[0]
        context = context or ExecutionContext(
            tenant_id=self.store.tenant_id, actor_id=record.actor_ref
        )
        session = AuditSession(context, sink=self.sink)
        try:
            if (
                self.authorize is None
                or self.authorize("record_" + record.record_type, record) is not True
            ):
                raise SecurityPolicyError("Lifecycle write requires explicit host authority")
            for reference in metadata_references(record):
                if self.authorize("record_reference", reference) is not True:
                    raise SecurityPolicyError("Lifecycle reference access denied")
            if record.tenant_id != context.tenant_id:
                raise SecurityPolicyError("Lifecycle record crosses trusted tenant")
            if record.run_id is not None and record.run_id != context.run_id:
                raise ValidationFailure("Lifecycle snapshot belongs to a different execution")
            if record.record_type == "approval" and record.revision > 1:
                previous = self.store.get(record.logical_id)
                if (
                    previous is None
                    or previous.target_digest != record.target_digest
                    or previous.target_ref != record.target_ref
                ):
                    raise ValidationFailure("Approval revision changes its bound target")
            record = record.model_copy(
                update={"run_id": context.run_id, "operation_id": context.operation_id}
            )
            if isinstance(record, RelatedMetadataRecord):
                if provenance is not None:
                    session.import_provenance(provenance)
                ancestors = []
                predecessor = record.supersedes_id
                seen = {record.id}
                while predecessor:
                    if predecessor in seen:
                        raise ValidationFailure("Metadata supersession contains a cycle")
                    if len(seen) >= 1024:
                        raise ValidationFailure("Metadata supersession exceeds lifecycle budget")
                    seen.add(predecessor)
                    previous = self.store.get(predecessor)
                    if previous is None:
                        raise ValidationFailure("Metadata supersession predecessor is missing")
                    if self.authorize("record_" + previous.record_type, previous) is not True:
                        raise SecurityPolicyError("Lifecycle predecessor access denied")
                    for reference in metadata_references(previous):
                        if self.authorize("record_reference", reference) is not True:
                            raise SecurityPolicyError(
                                "Lifecycle predecessor reference access denied"
                            )
                    ancestors.append(previous)
                    predecessor = getattr(previous, "supersedes_id", None)
                session.record_related(*reversed(ancestors), record)
            session.event(
                "lifecycle.intent",
                subject_id=record.id,
                details={"record_type": record.record_type},
            )
            session.checkpoint()
            self.store.put(record, expected_revision=revision(record) - 1)
            session.event("lifecycle.recorded", subject_id=record.id)
            return LifecycleResult(
                MetadataBundle(records=(record,), edges=session.bundle.edges),
                session.finish(output_ids=[record.id]),
            )
        except BaseException as exc:
            session.fail(exc)
            raise
