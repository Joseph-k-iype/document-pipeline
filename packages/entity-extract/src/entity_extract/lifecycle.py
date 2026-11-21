"""Host-authorized lifecycle snapshots with independent audit executions."""

from dataclasses import dataclass

from chunk_embed.audit import AuditSession
from chunk_embed.provenance import ExecutionContext

from .errors import SecurityPolicyError, ValidationFailure
from .metadata import MetadataBundle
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

    def record(self, record, *, context=None):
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
            session.event(
                "lifecycle.intent",
                subject_id=record.id,
                details={"record_type": record.record_type},
            )
            session.checkpoint()
            self.store.put(record, expected_revision=revision(record) - 1)
            session.event("lifecycle.recorded", subject_id=record.id)
            return LifecycleResult(
                MetadataBundle(records=(record,)), session.finish(output_ids=[record.id])
            )
        except BaseException as exc:
            session.fail(exc)
            raise
