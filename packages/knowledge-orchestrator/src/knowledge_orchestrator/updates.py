"""Source-event planning and staging over the existing fenced run state machine."""

from __future__ import annotations

import asyncio
import contextlib
from uuid import uuid4

from pydantic import Field

from .contracts import Contract, RunContext, digest
from .dependencies import DependencyIndex, DependencyRecord
from .stores import RunCancelled


class UpdateAction(Contract):
    target: str
    action: str
    reason: str


class UpdatePlan(Contract):
    id: str
    event: dict
    config_pin: str
    dependency_revision: int
    baseline_update_id: str | None = None
    previous_run_id: str | None = None
    actions: tuple[UpdateAction, ...]
    affected: tuple[str, ...] = ()
    impact_complete: bool = True
    unknown_work: bool = True
    context: dict


class UpdateReport(Contract):
    update_id: str
    document_id: str
    state: str
    reason: str
    run_id: str | None = None
    refined_plan: dict = Field(default_factory=dict)
    reused_from: str | None = None
    provider_attempts: int = 0
    durability: str = "memory"
    affected: tuple[str, ...] = ()


def source_reference(event):
    return f"source:{event.document_id}:{event.version}"


class UpdateCoordinator:
    def __init__(self, orchestrator, sources, *, dependencies=None, withdrawal_handler=None):
        self.orchestrator, self.sources = orchestrator, sources
        self.dependencies = dependencies or DependencyIndex(sources.store)
        self.withdrawal_handler = withdrawal_handler
        if sources.store.durable and not orchestrator.run_store.durable:
            raise ValueError("Durable source dispatch requires durable orchestration state")
        if orchestrator.config.capture.mode != "full":
            raise ValueError("Source updates require full replayable processing capture")

    def _event(self, value):
        from knowledge_sources import SourceChangeEvent

        return SourceChangeEvent.model_validate(value)

    def _pin(self, tenant_id):
        return self.orchestrator.plan(b"", tenant_id=tenant_id).id

    def _current(self, event, context):
        self.orchestrator._authorize("source.update", event.document_id, context.tenant_id)
        registration = self.sources.registration(event.source_id, context=context)
        if (
            event.tenant_id != context.tenant_id
            or event.workspace_id != context.workspace_id
            or event.corpus_id != context.corpus_id
        ):
            raise PermissionError("Source event scope mismatch")
        if registration.revision != event.registration_revision or not registration.enabled:
            raise ValueError("Source registration changed after capture")
        with self.sources.store.transaction(context.tenant_id, event.source_id) as tx:
            row = tx.get("event", f"{event.sequence:020d}")
            current = tx.get("inventory", event.key)
        if not row or row["event"] != event.model_dump(mode="json"):
            raise ValueError("Source event is not an authoritative captured change")
        if (
            not current
            or current["document_id"] != event.document_id
            or current["version"] != event.version
        ):
            raise ValueError("Source update plan is stale; preview the current source head")
        return current

    def plan(self, event, *, context, max_nodes=1000):
        event = self._event(event)
        self._current(event, context)
        with self.sources.store.transaction(context.tenant_id, event.source_id) as tx:
            baseline = tx.get("staged", event.document_id)
        pin = self._pin(context.tenant_id)
        if baseline and baseline["version"] == event.version and baseline["config_pin"] == pin:
            accepted = self.orchestrator.run_store.get(
                "update:" + baseline["update_id"], context.tenant_id
            )
            previous_plan = UpdatePlan.model_validate(accepted["update_plan"])
            if previous_plan.context == context.model_dump(mode="json"):
                return previous_plan
        previous_ref = (
            baseline["source_reference"]
            if baseline
            else f"source:{event.document_id}:{max(1, event.version - 1)}"
        )
        impact = self.dependencies.impact(
            previous_ref, tenant_id=context.tenant_id, max_nodes=max_nodes
        )
        reuse = bool(
            baseline
            and baseline.get("dependencies_complete")
            and baseline["config_pin"] == pin
            and not event.content_changed
        )
        withdraw = event.action in ("deleted", "revoked")
        actions = [
            UpdateAction(
                target=event.document_id,
                action="withdraw" if withdraw else "reuse" if reuse else "recompute",
                reason="confirmed_source_withdrawal"
                if withdraw
                else "matching_content_and_producer"
                if reuse
                else "source_or_processing_changed",
            )
        ]
        actions.extend(
            UpdateAction(
                target=r.id,
                action="withdraw" if withdraw else "recompute",
                reason="upstream_dependency_changed",
            )
            for r in impact.records
        )
        identity = digest(
            [
                event.id,
                pin,
                impact.model_dump(mode="json"),
                max_nodes,
                baseline,
                context.model_dump(mode="json"),
            ]
        )
        plan = UpdatePlan(
            id=identity,
            event=event.model_dump(mode="json"),
            config_pin=pin,
            dependency_revision=impact.revision,
            baseline_update_id=baseline["update_id"] if baseline else None,
            previous_run_id=baseline["run_id"] if baseline else None,
            actions=tuple(actions),
            affected=tuple(r.id for r in impact.records),
            impact_complete=impact.complete,
            unknown_work=not reuse and not withdraw,
            context=context.model_dump(mode="json"),
        )
        self.orchestrator.run_store.create(
            "update:" + plan.id,
            context.tenant_id,
            {
                "plan_id": plan.id,
                "source_sha256": event.artifact.sha256 if event.artifact else digest(event.id),
                "update_plan": plan.model_dump(mode="json"),
                "attempt": 0,
            },
        )
        return plan

    def report(self, plan_id, *, context):
        state = self.orchestrator.run_store.get("update:" + plan_id, context.tenant_id)
        event = self._event(state["update_plan"]["event"])
        self.sources.registration(event.source_id, context=context)
        self.orchestrator._authorize("read_update", event.document_id, context.tenant_id)
        if state.get("cancelled"):
            return UpdateReport(
                update_id=plan_id,
                document_id=event.document_id,
                state="cancelled",
                reason="cancelled",
            )
        return (
            UpdateReport.model_validate(state["update_report"])
            if state.get("update_report")
            else None
        )

    async def execute(self, plan, *, context):
        plan = UpdatePlan.model_validate(plan)
        event = self._event(plan.event)
        stored = self.orchestrator.run_store.get("update:" + plan.id, context.tenant_id)
        if stored["update_plan"] != plan.model_dump(
            mode="json"
        ) or plan.context != context.model_dump(mode="json"):
            raise ValueError("Update plan or execution context differs from captured preview")
        existing = self.report(plan.id, context=context)
        if existing:
            return existing
        self._current(event, context)
        with self.sources.store.transaction(context.tenant_id, event.source_id) as tx:
            staged = tx.get("staged", event.document_id)
        accepting_recovery = staged and staged["update_id"] == plan.id
        if self._pin(context.tenant_id) != plan.config_pin or (
            not accepting_recovery
            and not stored.get("processing_started")
            and self.dependencies.revision(context.tenant_id) != plan.dependency_revision
        ):
            raise ValueError("Processing configuration or dependencies changed; preview again")
        owner = uuid4().hex
        update_id = "update:" + plan.id
        fence = self.orchestrator.run_store.claim(update_id, context.tenant_id, owner)

        def mutate(callback):
            return self.orchestrator.run_store.update(
                update_id, context.tenant_id, callback, owner=owner, fence=fence
            )

        async def heartbeat():
            while True:
                await asyncio.sleep(10)
                self.orchestrator.run_store.renew(update_id, context.tenant_id, owner, fence)

        pulse = asyncio.create_task(heartbeat())
        try:
            if not plan.impact_complete:
                result = UpdateReport(
                    update_id=plan.id,
                    document_id=event.document_id,
                    state="blocked",
                    reason="dependency_impact_incomplete",
                    affected=plan.affected,
                )
            elif event.action in ("deleted", "revoked"):
                if self.withdrawal_handler is None:
                    result = UpdateReport(
                        update_id=plan.id,
                        document_id=event.document_id,
                        state="blocked",
                        reason="withdrawal_handler_required",
                        affected=plan.affected,
                    )
                else:
                    from .context import invoke

                    receipt = await invoke(self.withdrawal_handler, event, context=context)
                    if not isinstance(receipt, dict) or receipt.get("serving_denied") is not True:
                        raise ValueError("Withdrawal requires acknowledged serving denial")
                    result = UpdateReport(
                        update_id=plan.id,
                        document_id=event.document_id,
                        state="withdrawn",
                        reason="serving_denied",
                        affected=plan.affected,
                    )
            else:
                data = self.sources.artifact_store.read(event.artifact, tenant_id=context.tenant_id)
                run_id = "source-processing:" + plan.id + ":" + str(stored["attempt"])
                mutate(lambda s: s.update(processing_started=run_id))
                annotations = {
                    "source_update": True,
                    "logical_document_id": event.document_id,
                    "source_media_type": event.media_type or "application/octet-stream",
                    "source_record": event.source_record().model_dump(mode="json"),
                    "previous_update_run": plan.previous_run_id,
                }
                run_context = RunContext(
                    actor_id=context.actor_id,
                    workspace_id=context.workspace_id,
                    corpus_id=context.corpus_id,
                    ingestion_id=event.id,
                    source_refs=("source-document:" + event.document_id,),
                    annotations=annotations,
                )
                self.orchestrator.start(
                    data, run_id=run_id, tenant_id=context.tenant_id, context=run_context
                )
                if plan.actions[0].action == "reuse" and plan.previous_run_id:
                    self.orchestrator._authorize(
                        "reuse_source", event.document_id, context.tenant_id
                    )
                    previous = self.orchestrator.run_store.get(
                        plan.previous_run_id, context.tenant_id
                    )

                    # Only exact input/configuration keys hit. Acceptance records new
                    # consumer lineage; original producer artifacts remain immutable.
                    def seed(state):
                        if not state.get("update_seeded"):
                            state.update(checkpoints=previous["checkpoints"], update_seeded=True)

                    self.orchestrator.run_store.update(run_id, context.tenant_id, seed)
                refined = stored.get("refined_plan", {})
                while True:
                    self._current(event, context)
                    state = self.orchestrator.run_store.get(run_id, context.tenant_id)
                    if state.get("report"):
                        break
                    if (
                        self.orchestrator.next_resource(run_id, tenant_id=context.tenant_id)
                        == "model"
                        and not refined
                    ):
                        refined = {
                            "source_sha256": event.artifact.sha256,
                            "accepted_inputs": state["outputs"],
                            "configuration": plan.config_pin,
                            "state": "ready_for_model",
                            "unknown_reuse": True,
                        }
                        mutate(lambda s, refined=refined: s.update(refined_plan=refined))
                    await self.orchestrator.aadvance(run_id, tenant_id=context.tenant_id)
                report = self.orchestrator.get_report(run_id, tenant_id=context.tenant_id)
                refined = refined or {
                    "source_sha256": event.artifact.sha256,
                    "state": "native_complete",
                    "accepted_inputs": state["outputs"],
                }
                mutate(lambda s: s.update(refined_plan=refined))
                valid = (
                    report.execution_status == "complete"
                    and report.selected is not None
                    and report.capture_status == "complete"
                )
                result = UpdateReport(
                    update_id=plan.id,
                    document_id=event.document_id,
                    run_id=run_id,
                    state="staged" if valid else "failed",
                    reason="ready_for_review" if valid else report.stopping_reason,
                    refined_plan=refined,
                    reused_from=plan.baseline_update_id
                    if plan.actions[0].action == "reuse"
                    else None,
                    provider_attempts=report.provider_attempts,
                    durability=report.durability,
                    affected=plan.affected,
                )
                if valid:
                    self._current(event, context)
                    records = []
                    for port, ref in report.selected.outputs.items():
                        step = next(
                            step
                            for step in self.orchestrator.config.workflow.steps
                            if step.id == port.split(".", 1)[0]
                        )
                        records.append(
                            DependencyRecord(
                                id=digest([run_id, port, ref.sha256]),
                                tenant_id=context.tenant_id,
                                entity_id=event.document_id + ":" + port,
                                version=ref.sha256,
                                kind=port,
                                inputs=(source_reference(event),),
                                producer_pin=plan.config_pin,
                                dependencies_complete=self.orchestrator.registry.get(
                                    step.plugin
                                ).dependencies_complete,
                            )
                        )
                    self.dependencies.record_many(
                        records,
                        tenant_id=context.tenant_id,
                        expected_revision=plan.dependency_revision,
                    )
                    with self.sources.store.transaction(context.tenant_id, event.source_id) as tx:
                        current = tx.get("inventory", event.key)
                        if (
                            current["version"] != event.version
                            or current["document_id"] != event.document_id
                        ):
                            raise ValueError("Source head changed before staged acceptance")
                        complete = all(
                            self.orchestrator.registry.get(step.plugin).dependencies_complete
                            for step in self.orchestrator.config.workflow.steps
                        )
                        tx.put(
                            "staged",
                            event.document_id,
                            {
                                "update_id": plan.id,
                                "source_reference": source_reference(event),
                                "run_id": run_id,
                                "config_pin": plan.config_pin,
                                "version": event.version,
                                "dependencies_complete": complete,
                            },
                        )
            mutate(lambda s: s.update(update_report=result.model_dump(mode="json")))
            return result
        finally:
            pulse.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await pulse
            self.orchestrator.run_store.release(update_id, context.tenant_id, owner, fence)

    def cancel(self, plan_id, *, context):
        state = self.orchestrator.run_store.get("update:" + plan_id, context.tenant_id)
        event = self._event(state["update_plan"]["event"])
        self._current(event, context)
        self.orchestrator._authorize("cancel_update", event.document_id, context.tenant_id)
        self.orchestrator.run_store.cancel("update:" + plan_id, context.tenant_id)
        run_id = "source-processing:" + plan_id + ":" + str(state["attempt"])
        with contextlib.suppress(KeyError):
            self.orchestrator.run_store.cancel(run_id, context.tenant_id)

    async def resume(self, plan_id, *, context):
        state = self.orchestrator.run_store.get("update:" + plan_id, context.tenant_id)
        if state.get("cancelled"):
            raise RunCancelled("Cancelled updates cannot resume")
        plan = UpdatePlan.model_validate(state["update_plan"])
        if state.get("update_report", {}).get("state") in ("failed", "blocked"):
            self.orchestrator.run_store.update(
                "update:" + plan_id,
                context.tenant_id,
                lambda s: s.update(update_report=None, attempt=s["attempt"] + 1),
            )
        return await self.execute(plan, context=context)
