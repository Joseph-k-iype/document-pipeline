"""Fenced run context, provider admission and protected artifact capture."""

from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .capture import CaptureError, CaptureSession, plain
from .contracts import uid
from .provenance import ProvenanceGraph


class BudgetExhausted(RuntimeError):
    code = "budget_exhausted"


class UncertainEffect(RuntimeError):
    pass


@dataclass(frozen=True)
class ExecutionPolicy:
    revision: str = "local-v1"
    remote_processing_consent: bool = False
    allowed_models: tuple[str, ...] = ()
    allowed_providers: tuple[str, ...] = ()
    authorizer: Callable[..., bool] | None = None
    cost_estimator: Callable[[dict], float] | None = None
    # Caller supplies conservative per-attempt monetary reservation; never infer tokens.
    attributes: dict[str, Any] = field(default_factory=dict)


async def invoke(function, *args, **kwargs):
    if inspect.iscoroutinefunction(function):
        return await function(*args, **kwargs)
    value = await asyncio.to_thread(function, *args, **kwargs)
    return await value if inspect.isawaitable(value) else value


class StepContext:
    def __init__(
        self,
        orchestrator,
        run_id,
        tenant_id,
        owner,
        fence,
        *,
        step_id="controller",
        recipe_id=None,
        attempt_id=None,
    ):
        self.orchestrator, self.run_id, self.tenant_id = orchestrator, run_id, tenant_id
        self.owner, self.fence = owner, fence
        self.idempotency_key: str | None = None
        self.step_id, self.recipe_id, self.attempt_id = step_id, recipe_id, attempt_id or uid()
        self.session = CaptureSession(
            orchestrator.artifact_store, orchestrator.config.capture, tenant_id=tenant_id
        )

    @property
    def sdk_context(self):
        from uuid import NAMESPACE_URL, uuid5

        from chunk_embed.provenance import ExecutionContext

        captured = self.state().get("context", {})
        return ExecutionContext(
            run_id=str(uuid5(NAMESPACE_URL, self.run_id + ":" + self.attempt_id)),
            operation_id=self.step_id + ":" + (self.recipe_id or "controller"),
            attempt_id=self.attempt_id,
            tenant_id=self.tenant_id,
            parent_run_id=self.run_id,
            policy_ref=self.orchestrator.policy.revision,
            ingestion_id=captured.get("ingestion_id") or self.run_id,
            actor_id=captured.get("actor_id"),
            workspace_id=captured.get("workspace_id"),
            corpus_id=captured.get("corpus_id"),
            source_refs=tuple(captured.get("source_refs", ())),
        )

    def authorize(self, action, target):
        self.orchestrator._authorize(action, target, self.tenant_id)
        return True

    def state(self):
        return self.orchestrator.run_store.get(self.run_id, self.tenant_id)

    def mutate(self, callback):
        return self.orchestrator.run_store.update(
            self.run_id, self.tenant_id, callback, owner=self.owner, fence=self.fence
        )

    def graph(self, callback):
        def update(state):
            graph = ProvenanceGraph._for_mutation(self.run_id, self.tenant_id, state["provenance"])
            callback(graph)
            state["provenance"] = graph.data

        return self.mutate(update)

    def record(self, id, kind, **facts):
        self.graph(lambda graph: graph.record(id, kind, **facts))
        return id

    def edge(self, parent, child, relation):
        self.graph(lambda graph: graph.edge(parent, child, relation))

    def remaining_seconds(self):
        state = self.state()
        if state.get("cancelled"):
            from .stores import RunCancelled

            raise RunCancelled("Run cancelled")
        deadline = state["deadline_at"]
        if state.get("batch_id"):
            parent = self.orchestrator.run_store.get(state["batch_id"], self.tenant_id)
            if parent.get("cancelled"):
                from .stores import RunCancelled

                raise RunCancelled("Batch cancelled")
            deadline = min(deadline, parent["deadline_at"])
        remaining = deadline - time.time()
        if remaining <= 0:
            raise BudgetExhausted("Operation deadline exhausted")
        return remaining

    async def capture(self, kind, payload, **metadata):
        record = None
        try:
            record = await asyncio.to_thread(
                self.session.capture,
                kind,
                payload,
                step_id=self.step_id,
                attempt_id=self.attempt_id,
                **metadata,
            )
        except CaptureError as error:
            record = getattr(error, "capture_record", None)
            raise
        finally:
            if record is not None:
                item = plain(record)

                def persist(state):
                    state["captures"].append(item)
                    graph = ProvenanceGraph._for_mutation(
                        self.run_id, self.tenant_id, state["provenance"]
                    )
                    graph.record(
                        item["id"],
                        "capture",
                        kind=kind,
                        status=item["status"],
                        step_id=self.step_id,
                        attempt_id=self.attempt_id,
                    )
                    graph.edge(self.attempt_id, item["id"], "captured_by")
                    observation_id = metadata.get("tool_call_id") or metadata.get(
                        "provider_attempt_id"
                    )
                    if observation_id:
                        graph.edge(observation_id, item["id"], "captured_as")
                    ref = item.get("artifact")
                    if ref:
                        graph.record(
                            ref["id"],
                            "artifact",
                            sha256=ref["sha256"],
                            kind=kind,
                            size_bytes=ref["size_bytes"],
                            redacted=ref["redacted"],
                        )
                        graph.edge(item["id"], ref["id"], "retained_as")
                    if item["status"] != "retained":
                        graph.gap("capture:" + item["id"])
                    state["provenance"] = graph.data

                self.mutate(persist)
        return record

    async def before_attempt(self, info):
        self.authorize("provider_attempt", self.run_id)
        if self.orchestrator.attempt_authorizer is not None:
            if await invoke(self.orchestrator.attempt_authorizer, info) is not True:
                raise PermissionError("Current host attempt policy denied provider execution")
        self.remaining_seconds()
        policy = self.orchestrator.policy
        model, provider = info.get("model"), info.get("provider")
        if info.get("remote", True) and (
            not policy.remote_processing_consent
            or model not in policy.allowed_models
            or provider not in policy.allowed_providers
        ):
            raise PermissionError("Provider/model is not allowed by current processing policy")
        reservation = None
        if self.orchestrator.config.budget.max_spend is not None:
            import math

            reservation = policy.cost_estimator(info) if policy.cost_estimator else None
            if (
                not isinstance(reservation, (int, float))
                or isinstance(reservation, bool)
                or not math.isfinite(reservation)
                or reservation < 0
            ):
                raise BudgetExhausted("A finite conservative monetary reservation is required")

        def reserve(state):
            if state["provider_attempts"] >= state["budget"]["max_provider_attempts"]:
                raise BudgetExhausted("Provider attempt budget exhausted")
            if time.time() >= state["deadline_at"]:
                raise BudgetExhausted("Operation deadline exhausted")
            if reservation is not None:
                if state.get("reserved_spend", 0) + reservation > state["budget"]["max_spend"]:
                    raise BudgetExhausted("Monetary reservation budget exhausted")
                state["reserved_spend"] = state.get("reserved_spend", 0) + reservation
            state["provider_attempts"] += 1

        state = self.state()
        parent = state.get("batch_id")
        if parent:
            # Parent reservations are conservative if child admission subsequently fails.
            self.orchestrator.run_store.update(parent, self.tenant_id, reserve)
        self.mutate(reserve)
        call_id = uid()
        self.mutate(
            lambda s: s.setdefault("provider_captures", {}).update(
                {call_id: {"request": False, "response": False}}
            )
        )
        self.record(
            call_id,
            "provider_attempt",
            step_id=self.step_id,
            attempt_id=self.attempt_id,
            model=str(model)[:256] if model else None,
            provider=str(provider)[:256] if provider else None,
            status="started",
            reservation=reservation,
        )
        self.edge(self.attempt_id, call_id, "invoked")
        return call_id

    async def after_attempt(self, attempt_id, *, response=None, error=None):
        outcome_id = uid()
        self.record(
            outcome_id,
            "provider_outcome",
            provider_attempt_id=attempt_id,
            status="complete"
            if error is None
            else "unknown"
            if error.get("outcome") == "unknown"
            else "failed",
            error_type=error.get("type") if error else None,
        )
        self.edge(attempt_id, outcome_id, "observed_outcome")
        self.edge(outcome_id, self.attempt_id, "informed")
        captures = self.state().get("provider_captures", {}).get(attempt_id, {})
        for kind in ("request", "response"):
            if not captures.get(kind):
                record = {
                    "id": uid(),
                    "kind": kind,
                    "status": "unavailable",
                    "artifact": None,
                    "provider_attempt_id": attempt_id,
                    "attempt_id": self.attempt_id,
                    "step_id": self.step_id,
                }
                self.mutate(lambda s, item=record: s["captures"].append(item))
                self.graph(lambda graph, item=record: graph.gap("capture:" + item["id"]))
                if self.session.required(kind):
                    raise CaptureError(f"Required provider capture unavailable: {kind}")


class AttemptObserver:
    """Binds the provider observer API without conflating SDK attempt and step identities."""

    def __init__(self, context):
        self.context = context

    async def before_attempt(self, info):
        return await self.context.before_attempt(info)

    async def after_attempt(self, attempt_id, *, response=None, error=None):
        return await self.context.after_attempt(attempt_id, response=response, error=error)

    async def capture(self, attempt_id, kind, payload):
        if kind.startswith("tool."):
            self.context.record(
                attempt_id,
                "tool_call",
                step_id=self.context.step_id,
                step_attempt_id=self.context.attempt_id,
            )
            self.context.edge(attempt_id, self.context.attempt_id, "informed")
            await self.context.capture(kind, payload, tool_call_id=attempt_id)
        else:
            await self.context.capture(kind, payload, provider_attempt_id=attempt_id)
        family = kind.split(".", 1)[0]
        if family in {"request", "response"}:
            self.context.mutate(
                lambda s: (
                    s.setdefault("provider_captures", {})
                    .setdefault(attempt_id, {})
                    .update({family: True})
                )
            )
        if kind == "response.normalized" and isinstance(payload, dict):
            usage = payload.get("usage") or {}
            if isinstance(usage, dict):
                import math

                valid = {
                    str(k): float(v)
                    for k, v in usage.items()
                    if type(v) in (int, float) and math.isfinite(v) and v >= 0
                }
                if valid:

                    def add(state):
                        for k, v in valid.items():
                            state["usage"][k] = state["usage"].get(k, 0) + v

                    self.context.mutate(add)

    def remaining_seconds(self):
        return self.context.remaining_seconds()
