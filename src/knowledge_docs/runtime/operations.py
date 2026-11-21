"""Durable asynchronous release operations around the shared release builder.

The outer operation lease controls scheduling; the builder owns its independent
lease. No caller lease is installed as the runtime's execution claim.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict
from datetime import UTC, datetime

from sqlalchemy import select

from ..errors import (
    CapabilityUnavailableError,
    ConflictError,
    SecurityPolicyError,
    ValidationFailure,
)
from .claims import ClaimHeartbeat, WorkClaim
from .ledger import outbox, records
from .security import Principal


class ReleaseOperations:
    kind = "release_operation"

    def __init__(self, runtime):
        self.runtime = runtime
        self.ledger = runtime.ledger
        self.queue_kind = runtime.queue_kind + ":releases"

    def _principal(self, principal):
        principal = Principal.model_validate(principal)
        host = getattr(self.runtime, "host_policy", None)
        if host and hasattr(host, "resolve_principal"):
            current = host.resolve_principal(principal)
            if (current.tenant_id, current.actor_id) != (principal.tenant_id, principal.actor_id):
                raise SecurityPolicyError("Host identity refresh changed the operation subject")
            principal = current
        principal.require_role("operator")
        return principal

    def _get(self, id, principal):
        row = self.ledger.get(self.kind, id, tenant=principal.tenant_id)
        if row is None:
            raise ConflictError("Release operation is unavailable")
        return row

    def _payload(self, id, release_id, principal, *, corpus_id="default", previous=None):
        return {
            "id": id,
            "release_id": release_id,
            "corpus_id": corpus_id,
            "state": "queued",
            "cancel_requested": False,
            "principal": principal.model_dump(),
            "created_at": datetime.now(UTC).isoformat(),
            "attempt": previous["payload"]["attempt"] + 1 if previous else 1,
            "parent_operation_id": previous["id"] if previous else None,
        }

    def _enqueue(self, id, tenant, *, conn=None, actor_id=None):
        queue, payload = self.queue_kind, {"operation_id": id}
        if self.runtime.settings.orchestrator == "temporal":
            if actor_id is None:
                operation = self.ledger.get(self.kind, id, tenant=tenant)
                if operation is None:
                    raise ConflictError("Release operation is unavailable")
                actor_id = operation["payload"]["principal"]["actor_id"]
            queue = self.runtime.scheduler.queue_kind
            payload = self.runtime.scheduler.dispatch_payload(
                id,
                tenant,
                actor_id,
                workflow_kind="release",
            )
        if conn is None:
            self.ledger.enqueue(id, tenant, queue, payload)
        else:
            self.ledger._enqueue_record(conn, id, tenant, queue, payload)

    def submit_release(self, request, principal):
        principal = self._principal(principal)
        corpus = request.get("corpus_id", "default")
        id = "release-operation_" + uuid.uuid4().hex
        with self.ledger.corpus_guard(principal.tenant_id, corpus, exclusive=True):
            release_id = self.runtime._prepare_release(request, principal)
            # Manifest preparation may leave a recoverable building release.
            # An accepted operation and its dispatch always commit together.
            with self.ledger._write_transaction() as conn:
                self.ledger._put_record(
                    conn,
                    self.kind,
                    id,
                    self._payload(id, release_id, principal, corpus_id=corpus),
                    tenant=principal.tenant_id,
                    expected_revision=0,
                    parents=[release_id],
                    actor=principal.actor_id,
                )
                self._enqueue(id, principal.tenant_id, conn=conn, actor_id=principal.actor_id)
        return self.status(id, principal)

    def status(self, id, principal):
        principal = self._principal(principal)
        row = self._get(id, principal)
        value = row["payload"]
        result = {
            key: value[key]
            for key in (
                "id",
                "release_id",
                "state",
                "attempt",
                "parent_operation_id",
                "cancel_requested",
                "resumed_by",
                "error",
            )
            if key in value
        }
        result["revision"] = row["revision"]
        release = self.ledger.get("release", value["release_id"], tenant=principal.tenant_id)
        if release:
            result["release_state"] = release["payload"]["state"]
        return result

    def resume(self, id, principal, *, expected_revision=None):
        principal = self._principal(principal)
        previous = self._get(id, principal)
        if expected_revision is not None and previous["revision"] != expected_revision:
            raise ConflictError("Operation revision changed")
        if previous["payload"].get("resumed_by"):
            return self.status(previous["payload"]["resumed_by"], principal)
        if previous["payload"]["state"] not in ("failed", "cancelled"):
            raise ConflictError("Only failed or cancelled operations can be resumed")
        release = self.ledger.get(
            "release", previous["payload"]["release_id"], tenant=principal.tenant_id
        )
        if not release or release["payload"]["state"] == "aborted":
            raise ConflictError("Aborted release requires a new manifest")
        next_id = "release-operation_" + uuid.uuid4().hex
        payload = self._payload(
            next_id,
            previous["payload"]["release_id"],
            principal,
            corpus_id=previous["payload"]["corpus_id"],
            previous=previous,
        )
        # Persist both the new attempt and the predecessor link atomically. A
        # losing concurrent resume never leaves an executable orphan operation.
        with self.ledger._write_transaction() as conn:
            self.ledger._put_record(
                conn,
                self.kind,
                id,
                {**previous["payload"], "resumed_by": next_id},
                tenant=principal.tenant_id,
                expected_revision=previous["revision"],
                actor=principal.actor_id,
            )
            self.ledger._put_record(
                conn,
                self.kind,
                next_id,
                payload,
                tenant=principal.tenant_id,
                expected_revision=0,
                parents=[id, payload["release_id"]],
                actor=principal.actor_id,
            )
            self._enqueue(next_id, principal.tenant_id, conn=conn, actor_id=principal.actor_id)
        return self.status(next_id, principal)

    def cancel(self, id, principal, *, expected_revision=None):
        principal = self._principal(principal)
        row = self._get(id, principal)
        if expected_revision is not None and row["revision"] != expected_revision:
            raise ConflictError("Operation revision changed")
        if row["payload"]["state"] in ("complete", "cancelled"):
            return self.status(id, principal)
        value = {**row["payload"], "cancel_requested": True, "state": "cancelled"}
        self.ledger.put(
            self.kind,
            id,
            value,
            tenant=principal.tenant_id,
            expected_revision=row["revision"],
            actor=principal.actor_id,
        )
        # This is the immutable fence captured by this operation attempt. Never
        # discover/cancel whatever owner happens to hold the release claim now.
        captured = value.get("builder_claim")
        if captured:
            self._retire_builder(WorkClaim.from_row(captured), cancelled=True)
        return self.status(id, principal)

    def _retire_builder(self, claim, *, cancelled=False):
        try:
            # The operation owns cancellation history. Requeue the fixed build
            # identity so an explicit new operation can resume sealed work under
            # a higher fence while the previous worker remains unable to accept.
            self.ledger.retry(claim.id, claim.owner, claim.fence, delay=0)
        except ConflictError:
            pass

    def _stage_state(self, id, principal, state, *, builder=None, stage=None):
        """CAS lifecycle metadata without reviving a cancelled/resumed attempt."""
        for _ in range(3):
            row = self._get(id, principal)
            value = row["payload"]
            if (
                value.get("cancel_requested")
                or value.get("resumed_by")
                or value["state"] == "cancelled"
            ):
                raise ConflictError("Release operation was cancelled or superseded")
            if value["state"] == "complete":
                return
            payload = {**value, "state": state}
            if builder is not None:
                payload["builder_claim"] = asdict(builder)
            if stage is not None:
                payload["stage"] = stage
            if state == "failed":
                payload["error"] = {
                    "code": "release_operation_failed",
                    "message": "Release phase interrupted; inspect checkpoints before resuming",
                }
            try:
                self.ledger.put(
                    self.kind,
                    id,
                    payload,
                    tenant=principal.tenant_id,
                    expected_revision=row["revision"],
                    actor=principal.actor_id,
                )
                return
            except ConflictError:
                continue
        raise ConflictError("Release operation changed during its stage transition")

    def run_stage(self, request, principal):
        """Run one Temporal phase using the manifest captured by this operation.

        Workflow history contains only an operation reference. Live identity,
        cancellation and the captured manifest are resolved on the worker, while
        the existing release builder retains its independent fenced claim.
        """
        from .releases import RESOURCES
        from .stages import StageReceipt, StageRequest

        value = StageRequest.model_validate(request)
        principal = Principal.model_validate(principal)
        if value.tenant_id != principal.tenant_id or value.actor_id != principal.actor_id:
            raise SecurityPolicyError("Release operation identity does not match its partition")
        operation = self._get(value.operation_id, principal)
        captured = operation["payload"]["principal"]
        if (captured["tenant_id"], captured["actor_id"]) != (
            principal.tenant_id,
            principal.actor_id,
        ):
            raise SecurityPolicyError("Release operation belongs to another captured subject")
        if value.stage not in RESOURCES or value.resource_class != RESOURCES[value.stage]:
            raise ValidationFailure("Release operation phase belongs to another resource class")
        prior_check = getattr(self.runtime._execution, "operation_check", None)
        prior_callback = getattr(self.runtime._execution, "on_claim", None)
        bindings: list[WorkClaim] = []

        def check():
            self._principal(principal)
            row = self._get(value.operation_id, principal)
            if (
                row["payload"].get("cancel_requested")
                or row["payload"].get("resumed_by")
                or row["payload"]["state"] == "cancelled"
            ):
                if bindings:
                    self._retire_builder(bindings[0])
                raise ConflictError("Release operation was cancelled or superseded")
            if prior_check:
                prior_check()

        def on_claim(claim):
            bindings.append(claim)
            check()
            self._stage_state(
                value.operation_id, principal, "running", builder=claim, stage=value.stage
            )
            if prior_callback:
                prior_callback(claim)

        try:
            check()
            self._stage_state(value.operation_id, principal, "running", stage=value.stage)
            self.runtime._execution.operation_check = check
            self.runtime._execution.on_claim = on_claim
            stage_request = value.model_copy(
                update={"operation_id": operation["payload"]["release_id"]}
            )
            receipt = StageReceipt.model_validate(
                self.runtime.run_release_stage(stage_request, principal)
            )
            check()
            self._stage_state(
                value.operation_id,
                principal,
                "complete" if value.stage == "release_accept" else "running",
                stage=value.stage,
            )
            return receipt.model_copy(update={"operation_id": value.operation_id}).model_dump(
                mode="json"
            )
        except Exception:
            try:
                self._stage_state(value.operation_id, principal, "failed", stage=value.stage)
            except ConflictError:
                pass
            raise
        finally:
            self.runtime._execution.operation_check = prior_check
            self.runtime._execution.on_claim = prior_callback

    def _cancel_stage(self, request):
        """Worker cancellation of its already-resolved captured operation."""
        for _ in range(3):
            row = self.ledger.get(self.kind, request.operation_id, tenant=request.tenant_id)
            if not row or row["payload"]["state"] in ("complete", "cancelled", "failed"):
                return
            try:
                self.ledger.put(
                    self.kind,
                    request.operation_id,
                    {**row["payload"], "state": "cancelled", "cancel_requested": True},
                    tenant=request.tenant_id,
                    expected_revision=row["revision"],
                    actor="worker",
                )
                if row["payload"].get("builder_claim"):
                    self._retire_builder(WorkClaim.from_row(row["payload"]["builder_claim"]))
                return
            except ConflictError:
                continue
        raise ConflictError("Release operation changed while cancelling its worker")

    def _check_attempt(self, id, outer, captured):
        try:
            self.ledger.assert_claim(outer)
            row = self.ledger.get(self.kind, id, tenant=outer.tenant_id)
            if (
                not row
                or row["payload"].get("cancel_requested")
                or row["payload"]["state"] != "running"
            ):
                raise ConflictError("Release operation was cancelled or superseded")
        except ConflictError:
            if captured:
                current = self.ledger.get(self.kind, id, tenant=outer.tenant_id)
                self._retire_builder(
                    captured[0],
                    cancelled=bool(current and current["payload"].get("cancel_requested")),
                )
            raise

    def _commit_operation(self, claim, state, *, error=None, binding=None):
        row = self.ledger.get(self.kind, claim.id, tenant=claim.tenant_id)
        if row is None:
            raise ConflictError("Release operation is unavailable")
        payload = dict(row["payload"])
        if payload.get("cancel_requested"):
            state = "cancelled"
        payload["state"] = state
        if binding is not None:
            payload["builder_claim"] = asdict(binding)
        if state == "running":
            payload["active_claim"] = asdict(claim)
        if error:
            payload["error"] = error
        self.ledger.commit_claim(
            claim,
            records=[
                dict(
                    kind=self.kind, id=claim.id, payload=payload, expected_revision=row["revision"]
                )
            ],
            terminal_state=state if state in ("complete", "failed", "cancelled") else None,
        )

    def _repair(self):
        self.ledger.expire_claims(queue_kind=self.queue_kind)
        with self.ledger.engine.connect() as conn:
            exhausted = (
                conn.execute(
                    select(records)
                    .join(
                        outbox,
                        (outbox.c.id == records.c.id) & (outbox.c.tenant == records.c.tenant),
                    )
                    .where(
                        records.c.kind == self.kind,
                        outbox.c.kind == self.queue_kind,
                        outbox.c.state == "failed",
                        records.c.payload["state"].as_string().in_(["queued", "running"]),
                    )
                    .limit(100)
                )
                .mappings()
                .all()
            )
        for row in exhausted:
            try:
                self.ledger.put(
                    self.kind,
                    row["id"],
                    {
                        **row["payload"],
                        "state": "failed",
                        "error": {
                            "code": "attempts_exhausted",
                            "message": "Release operation attempts exhausted",
                        },
                    },
                    tenant=row["tenant"],
                    expected_revision=row["revision"],
                )
                if row["payload"].get("builder_claim"):
                    self._retire_builder(WorkClaim.from_row(row["payload"]["builder_claim"]))
            except ConflictError:
                pass
        # Queue repair is bounded and filters before LIMIT; completed historical
        # operations cannot hide new capture-to-outbox interruptions.
        with self.ledger.engine.connect() as conn:
            rows = (
                conn.execute(
                    select(records.c.id, records.c.tenant)
                    .where(
                        records.c.kind == self.kind,
                        records.c.payload["state"].as_string() == "queued",
                    )
                    .order_by(records.c.updated_at, records.c.id)
                    .limit(100)
                )
                .mappings()
                .all()
            )
        for row in rows:
            self._enqueue(row["id"], row["tenant"])

    def run_pending(self, *, limit=1):
        if self.runtime.settings.orchestrator != "local":
            raise CapabilityUnavailableError(
                "Temporal release operations require the dispatch relay and resource workers"
            )
        if not 1 <= limit <= 1:
            raise ValueError("Release pump admits one operation at a time")
        self._repair()
        owner = uuid.uuid4().hex
        claims = self.ledger.claim(owner, limit=1, lease_seconds=60, kind=self.queue_kind)
        results = []
        for row in claims:
            outer = WorkClaim.from_row(row)
            operation = self.ledger.get(self.kind, outer.id, tenant=outer.tenant_id)
            if operation is None:
                self.ledger.commit_claim(outer, records=[], terminal_state="failed")
                continue
            captured: list[WorkClaim] = []
            previous_callback = getattr(self.runtime._execution, "on_claim", None)
            previous_check = getattr(self.runtime._execution, "operation_check", None)

            def on_claim(builder, outer=outer, captured=captured):
                captured.append(builder)
                try:
                    self._check_attempt(outer.id, outer, captured)
                    self._commit_operation(outer, "running", binding=builder)
                except ConflictError:
                    self._retire_builder(builder)
                    raise

            with ClaimHeartbeat(self.ledger, outer, lease_seconds=60, max_duration=7200):
                try:
                    if operation["payload"].get("cancel_requested"):
                        self._commit_operation(outer, "cancelled")
                    else:
                        principal = self._principal(operation["payload"]["principal"])
                        self._commit_operation(outer, "running")
                        self.runtime._execution.on_claim = on_claim
                        self.runtime._execution.operation_check = (
                            lambda outer=outer, captured=captured: self._check_attempt(
                                outer.id, outer, captured
                            )
                        )
                        self.runtime.resume_release(operation["payload"]["release_id"], principal)
                        self._check_attempt(outer.id, outer, captured)
                        self._commit_operation(outer, "complete")
                except Exception:
                    try:
                        self._commit_operation(
                            outer,
                            "failed",
                            error={
                                "code": "release_operation_failed",
                                "message": "Release construction interrupted; inspect the release checkpoints before resuming",
                            },
                        )
                    except ConflictError:
                        pass
                finally:
                    self.runtime._execution.on_claim = previous_callback
                    self.runtime._execution.operation_check = previous_check
            current = self.ledger.get(self.kind, outer.id, tenant=outer.tenant_id)
            if current:
                results.append(
                    {
                        "id": outer.id,
                        "release_id": current["payload"]["release_id"],
                        "state": current["payload"]["state"],
                    }
                )
        return results
