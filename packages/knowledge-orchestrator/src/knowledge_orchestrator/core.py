"""Portable adaptive controller. Executors advance the same fenced state machine."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from pathlib import Path
from typing import Literal

from monitoring_audit.attempts import AttemptHookError, attempt_scope
from monitoring_audit.monitor import get_monitor

from .capture import CaptureError, CaptureSession, MemoryArtifactStore, encode, plain
from .context import (
    AttemptObserver,
    BudgetExhausted,
    ExecutionPolicy,
    StepContext,
    UncertainEffect,
    invoke,
)
from .contracts import (
    ArtifactRef,
    Candidate,
    Evaluation,
    ExecutionPlan,
    OrchestratorConfig,
    RunContext,
    RunReport,
    digest,
    uid,
)
from .provenance import ProvenanceGraph
from .stores import FenceLost, MemoryRunStore, RunCancelled


def sync(awaitable):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(awaitable)
    awaitable.close()
    raise RuntimeError("Use the asynchronous API inside a running event loop")


class Orchestrator:
    def __init__(
        self,
        config,
        *,
        registry=None,
        evaluator=None,
        evaluator_revision="unversioned",
        planner=None,
        planner_revision="unversioned",
        selector=None,
        run_store=None,
        artifact_store=None,
        policy=None,
        sinks=(),
        monitor=None,
        authorizer=None,
        batch_evaluator=None,
        selector_revision="unversioned",
        batch_evaluator_revision="unversioned",
        sources=None,
        dependencies=None,
        withdrawal_handler=None,
        attempt_authorizer=None,
    ):
        from .adapters import builtin_registry

        self.sources = sources
        self._source_dependencies = dependencies
        self._withdrawal_handler = withdrawal_handler
        self._updates = None
        self.attempt_authorizer = attempt_authorizer

        self.config = OrchestratorConfig.from_config(config)
        self.registry = registry if registry is not None else builtin_registry()
        self.registry.validate(self.config.workflow, required_capture=self.config.capture.required)
        self.evaluator, self.evaluator_revision = evaluator, evaluator_revision
        self.planner, self.planner_revision, self.selector = planner, planner_revision, selector
        self.run_store = run_store if run_store is not None else MemoryRunStore()
        self.artifact_store = (
            artifact_store if artifact_store is not None else MemoryArtifactStore()
        )
        self.policy = policy or ExecutionPolicy()
        self.authorizer = authorizer or self.policy.authorizer
        self.sinks, self.monitor, self.batch_evaluator = tuple(sinks), monitor, batch_evaluator
        self.batch_evaluator_revision = batch_evaluator_revision
        self._component_pins = {}
        for name, component, revision in (
            ("evaluator", evaluator, evaluator_revision),
            ("planner", planner, planner_revision),
            ("selector", selector, selector_revision),
            ("batch_evaluator", batch_evaluator, batch_evaluator_revision),
        ):
            resolved = (
                revision if revision != "unversioned" else getattr(component, "revision", None)
            )
            if component is not None and not resolved and self.run_store.durable:
                raise ValueError(f"Durable {name} requires an explicit stable revision")
            self._component_pins[name] = (
                "default-v1"
                if component is None
                else digest(
                    [name, resolved or uid(), getattr(component, "configuration_digest", "")]
                )
            )
        self._component_pins["sinks"] = digest(
            [
                {
                    "id": getattr(sink, "id", ""),
                    "revision": getattr(sink, "revision", ""),
                    "configuration": getattr(sink, "configuration_digest", ""),
                }
                for sink in self.sinks
            ]
        )
        if any(
            not getattr(sink, "id", None) or not getattr(sink, "revision", None)
            for sink in self.sinks
        ):
            raise ValueError("Staging sinks require stable identity and revision")
        self._live_source: dict[tuple[str, str], bytes] = {}
        self._live_outputs: dict[tuple[str, str], dict] = {}
        self._live_candidates: dict[tuple[str, str, str], dict] = {}
        if self.run_store.durable and (
            not self.artifact_store.durable or self.config.capture.retention_seconds is None
        ):
            raise ValueError(
                "Durable execution requires durable artifacts and explicit capture retention"
            )
        if self.config.budget.max_spend is not None and self.policy.cost_estimator is None:
            raise ValueError("Strict monetary cap requires a conservative cost estimator")
        if self.run_store.durable and self.config.capture.mode != "full":
            raise ValueError("Durable recovery requires captured source and step outputs")
        for recipe in self.config.product.recipes:
            if not set(recipe.parameters) <= {s.id for s in self.config.workflow.steps}:
                raise ValueError("Recipe references an unknown step")

    @classmethod
    def from_config(cls, config, **kwargs):
        return cls(config, **kwargs)

    def _update_coordinator(self):
        if self.sources is None:
            raise ValueError("Source updates require an injected SyncClient")
        if self._updates is None:
            from .updates import UpdateCoordinator

            self._updates = UpdateCoordinator(
                self,
                self.sources,
                dependencies=self._source_dependencies,
                withdrawal_handler=self._withdrawal_handler,
            )
        return self._updates

    def plan_update(self, event, *, context, max_nodes=1000):
        return self._update_coordinator().plan(event, context=context, max_nodes=max_nodes)

    async def aplan_update(self, event, **kwargs):
        return await asyncio.to_thread(self.plan_update, event, **kwargs)

    def execute_update(self, plan, *, context):
        return sync(self.aexecute_update(plan, context=context))

    async def aexecute_update(self, plan, *, context):
        return await self._update_coordinator().execute(plan, context=context)

    def get_update_report(self, plan_id, *, context):
        return self._update_coordinator().report(plan_id, context=context)

    def cancel_update(self, plan_id, *, context):
        return self._update_coordinator().cancel(plan_id, context=context)

    def resume_update(self, plan_id, *, context):
        return sync(self.aresume_update(plan_id, context=context))

    async def aresume_update(self, plan_id, *, context):
        return await self._update_coordinator().resume(plan_id, context=context)

    def _authorize(self, action, target, tenant_id):
        if (
            self.authorizer
            and self.authorizer(action=action, target=target, tenant_id=tenant_id) is not True
        ):
            raise PermissionError("Current host policy denied the operation")

    def inspect_capabilities(self):
        return {
            "plugins": self.registry.inspect_capabilities(),
            "executors": ["local"],
            "durable": self.run_store.durable,
            "capture": self.config.capture.model_dump(mode="json"),
        }

    def _source(self, source):
        limit = self.config.capture.max_artifact_bytes
        if isinstance(source, bytes):
            data = source
        elif isinstance(source, (str, Path)):
            with Path(source).open("rb") as stream:
                data = stream.read(limit + 1)
        elif hasattr(source, "read"):
            position = source.tell() if hasattr(source, "tell") else None
            data = source.read(limit + 1)
            if position is not None and hasattr(source, "seek"):
                source.seek(position)
        else:
            raise TypeError("Source must be bytes, a path or a readable binary stream")
        if not isinstance(data, bytes):
            raise TypeError("Source streams must produce bytes")
        if len(data) > limit:
            raise ValueError("Source exceeds configured artifact bound")
        return data

    def plan(self, source, *, tenant_id="local", context=None):
        self._authorize("read_source", "source", tenant_id)
        data = self._source(source)
        pins = {
            step.plugin: self.registry.get(step.plugin).fingerprint
            for step in self.config.workflow.steps
        }
        pins.update(self._component_pins)
        pins["policy"] = digest(
            [
                self.policy.revision,
                self.policy.remote_processing_consent,
                self.policy.allowed_models,
                self.policy.allowed_providers,
            ]
        )
        config_digest = digest(self.config)
        identity = digest(
            [
                config_digest,
                pins,
                digest(data),
                RunContext.model_validate(context or {}).model_dump(mode="json"),
            ]
        )
        return ExecutionPlan(
            id=identity,
            config=self.config,
            config_digest=config_digest,
            plugin_pins=pins,
            source_sha256=digest(data),
        )

    def start(self, source, *, run_id=None, tenant_id="local", context=None, _batch_id=None):
        data = self._source(source)
        run_context = RunContext.model_validate(context or {})
        plan = self.plan(data, tenant_id=tenant_id, context=run_context)
        run_id = run_id or uid()
        graph = ProvenanceGraph(run_id, tenant_id)
        graph.record(
            run_id,
            "workflow_run",
            actor_id=run_context.actor_id,
            workspace_id=run_context.workspace_id,
            corpus_id=run_context.corpus_id,
            ingestion_id=run_context.ingestion_id or run_id,
            workflow_id=self.config.workflow.id,
            workflow_revision=self.config.workflow.revision,
            product_id=self.config.product.id,
            plan_id=plan.id,
        )
        graph.record(
            plan.id,
            "execution_plan",
            config_digest=plan.config_digest,
            plugin_pins=plan.plugin_pins,
        )
        graph.edge(plan.id, run_id, "executed_as")
        session = CaptureSession(self.artifact_store, self.config.capture, tenant_id=tenant_id)
        source_item = session.capture("source", data)
        config_item = session.capture("configuration", self.config)
        source_ref = plain(source_item.get("artifact"))
        for item in session.manifest:
            graph.record(item["id"], "capture", kind=item["kind"], status=item["status"])
            graph.edge(run_id, item["id"], "captured_by")
            if item.get("artifact"):
                ref = item["artifact"]
                graph.record(
                    ref.id,
                    "artifact",
                    sha256=ref.sha256,
                    kind=ref.kind,
                    size_bytes=ref.size_bytes,
                    redacted=ref.redacted,
                )
                graph.edge(item["id"], ref.id, "retained_as")
            else:
                graph.gap("capture:" + item["id"])
        if self.run_store.durable and source_ref is None:
            raise CaptureError("Durable execution requires source capture acknowledgement")
        state = {
            "context": run_context.model_dump(mode="json"),
            "plan_id": plan.id,
            "plan": plan.model_dump(mode="json"),
            "source_sha256": plan.source_sha256,
            "source_ref": source_ref,
            "configuration_ref": plain(config_item.get("artifact")),
            "created_at": time.time(),
            "deadline_at": time.time() + self.config.budget.deadline_seconds,
            "budget": self.config.budget.model_dump(mode="json"),
            "provider_attempts": 0,
            "usage": {},
            "captures": plain(session.manifest),
            "provenance": graph.data,
            "cursor": 0,
            "active_recipe": self.config.product.recipes[0].id,
            "outputs": {},
            "checkpoints": {},
            "candidates": [],
            "tried": [],
            "phase": "steps",
            "receipts": [],
            "batch_id": _batch_id,
        }
        self.run_store.create(run_id, tenant_id, state)
        self._live_source[tenant_id, run_id] = data
        return run_id

    def _load_source(self, state):
        self._authorize("read_source", state["source_sha256"], state["tenant_id"])
        key = (state["tenant_id"], state["run_id"])
        if state["source_ref"]:
            data = self.load_artifact(state["source_ref"], tenant_id=state["tenant_id"])
        elif key in self._live_source:
            data = self._live_source[key]
        else:
            raise CaptureError("Source capture unavailable for recovery")
        if digest(data) != state["source_sha256"]:
            raise CaptureError("Captured source integrity mismatch")
        return data

    def load_artifact(self, ref, *, tenant_id="local"):
        ref = ArtifactRef.model_validate(ref)
        self._authorize("read_artifact", ref.id, tenant_id)
        return CaptureSession(self.artifact_store, self.config.capture, tenant_id=tenant_id).load(
            ref
        )

    def _outputs(self, state):
        values = dict(self._live_outputs.get((state["tenant_id"], state["run_id"]), {}))
        for key, ref in state["outputs"].items():
            if key not in values:
                artifact = ArtifactRef.model_validate(ref)
                if artifact.redacted:
                    raise CaptureError(
                        "Redacted output cannot be replayed as its original producer"
                    )
                values[key] = self.load_artifact(artifact, tenant_id=state["tenant_id"])
        return values

    def next_resource(self, run_id, *, tenant_id="local"):
        state = self.run_store.get(run_id, tenant_id)
        if state.get("phase") == "sinks":
            return "graph"
        order = self.config.workflow.order()
        if state.get("phase") == "steps" and state["cursor"] < len(order):
            step = next(s for s in self.config.workflow.steps if s.id == order[state["cursor"]])
            return self.registry.get(step.plugin).resource
        return "model" if self.evaluator or self.planner else "native"

    async def _heartbeat(self, run_id, tenant_id, owner, fence):
        while True:
            await asyncio.sleep(10)
            await asyncio.to_thread(self.run_store.renew, run_id, tenant_id, owner, fence)

    async def aadvance(self, run_id, *, tenant_id="local"):
        self._authorize("execute", run_id, tenant_id)
        state = self.run_store.get(run_id, tenant_id)
        if state.get("report") or state.get("cancelled"):
            return {"run_id": run_id, "done": True, "next_resource": "native"}
        if (
            state["plan_id"]
            != self.plan(
                self._load_source(state), tenant_id=tenant_id, context=state.get("context")
            ).id
        ):
            raise ValueError("Resume requires the captured workflow, plugin and policy revisions")
        owner = uid()
        fence = await asyncio.to_thread(self.run_store.claim, run_id, tenant_id, owner)
        state = self.run_store.get(run_id, tenant_id)
        context = StepContext(self, run_id, tenant_id, owner, fence)
        heartbeat = asyncio.create_task(self._heartbeat(run_id, tenant_id, owner, fence))
        try:
            if state.get("report") or state.get("cancelled"):
                return {"run_id": run_id, "done": True, "next_resource": "native"}
            context.remaining_seconds()
            with get_monitor(self.monitor).operation(
                "orchestrator.advance",
                component="orchestrator",
                attributes={"resource": self.next_resource(run_id, tenant_id=tenant_id)},
            ):
                with attempt_scope(AttemptObserver(context)):
                    async with asyncio.timeout(context.remaining_seconds()):
                        if state["phase"] == "steps" and state["cursor"] < len(
                            self.config.workflow.steps
                        ):
                            await self._step(context)
                        elif state["phase"] == "sinks":
                            await self._stage_sinks(context)
                        else:
                            await self._evaluate(context)
        except asyncio.CancelledError:
            parent_id = state.get("batch_id")
            if not parent_id or self.run_store.get(parent_id, tenant_id).get("cancelled"):
                self.cancel(run_id, tenant_id=tenant_id)
            raise
        except (RunCancelled, FenceLost):
            raise
        except (BudgetExhausted, TimeoutError):
            pending = self._pending_effects(context.state())
            self._finish(
                context,
                "uncertain_external_effect" if pending else "budget_exhausted",
                suspended=bool(pending),
            )
        except UncertainEffect:
            self._finish(context, "uncertain_external_effect", suspended=True)
        except (PermissionError, CaptureError, AttemptHookError) as exc:
            cause: BaseException = exc
            while cause.__cause__ is not None:
                cause = cause.__cause__
            reason = (
                "budget_exhausted"
                if isinstance(cause, BudgetExhausted)
                or getattr(exc, "reason_code", None) == "budget_exhausted"
                else "policy_denied"
                if isinstance(cause, PermissionError)
                or getattr(exc, "reason_code", None) == "policy_denied"
                else "capture_or_admission_failed"
            )
            if self._pending_effects(context.state()):
                self._finish(context, "uncertain_external_effect", suspended=True)
            else:
                self._finish(context, reason)
        except Exception as exc:
            context.record(uid(), "run_issue", code=type(exc).__name__, step_id=context.step_id)
            if self._pending_effects(context.state()):
                self._finish(context, "uncertain_external_effect", suspended=True)
            else:
                self._failed_recipe(context, type(exc).__name__)
        finally:
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError, FenceLost, RunCancelled):
                await heartbeat
            with contextlib.suppress(FenceLost):
                self.run_store.release(run_id, tenant_id, owner, fence)
        updated = self.run_store.get(run_id, tenant_id)
        return {
            "run_id": run_id,
            "done": bool(updated.get("report") or updated.get("cancelled")),
            "next_resource": self.next_resource(run_id, tenant_id=tenant_id),
        }

    def advance(self, run_id, **kwargs):
        return sync(self.aadvance(run_id, **kwargs))

    async def _step(self, parent):
        state = parent.state()
        step = next(
            s
            for s in self.config.workflow.steps
            if s.id == self.config.workflow.order()[state["cursor"]]
        )
        plugin = self.registry.get(step.plugin)
        recipe = next(r for r in self.config.product.recipes if r.id == state["active_recipe"])
        context = StepContext(
            self,
            parent.run_id,
            parent.tenant_id,
            parent.owner,
            parent.fence,
            step_id=step.id,
            recipe_id=recipe.id,
        )
        context.record(
            context.attempt_id,
            "step_attempt",
            step_id=step.id,
            recipe_id=recipe.id,
            plugin_id=plugin.id,
            plugin_revision=plugin.revision,
        )
        context.edge(parent.run_id, context.attempt_id, "contains")
        values = self._outputs(state)
        if step.when:
            condition = values.get(step.when.source)
            for path in step.when.path:
                condition = condition.get(path) if isinstance(condition, dict) else None
            if condition != step.when.equals:
                context.record(
                    uid(),
                    "step_outcome",
                    step_id=step.id,
                    status="skipped",
                    attempt_id=context.attempt_id,
                )
                context.mutate(lambda s: s.update(cursor=s["cursor"] + 1))
                return
        inputs = {}
        for port, ref in step.inputs.items():
            if ref == "$source":
                inputs[port] = self._load_source(state)
                if state.get("source_ref"):
                    context.edge(state["source_ref"]["id"], context.attempt_id, "consumed_by")
            elif ref in values:
                inputs[port] = values[ref]
                if ref in state["outputs"]:
                    context.edge(state["outputs"][ref]["id"], context.attempt_id, "consumed_by")
            elif port in step.optional_inputs:
                inputs[port] = None
            else:
                raise ValueError("Required branch input was not produced")
        for port, value in inputs.items():
            if value is not None or port not in step.optional_inputs:
                self.registry.validate_value(plugin.inputs[port], value)
        config = {**step.config, **recipe.parameters.get(step.id, {})}
        key = digest([plugin.fingerprint, config, digest(encode(inputs))])
        cached = state["checkpoints"].get(key)
        if (
            cached
            and plugin.effect == "read"
            and all(not r.get("redacted") for r in cached["outputs"].values())
        ):
            try:
                loaded = {
                    name: self.load_artifact(ref, tenant_id=context.tenant_id)
                    for name, ref in cached["outputs"].items()
                }
            except (FileNotFoundError, KeyError, CaptureError):
                cached = None
            else:
                for ref in cached["outputs"].values():
                    context.edge(ref["id"], context.attempt_id, "reused_by")
                self._accept_step(context, step, key, cached["outputs"], loaded, reused=True)
                return
        await context.capture(
            "step_input", {"inputs": inputs, "resolved_config": config}, plugin_id=plugin.id
        )
        effect_id = digest([context.run_id, recipe.id, step.id, key])
        context.idempotency_key = effect_id
        pending = state.get("effects", {}).get(effect_id)
        if pending and pending.get("state") == "accepted":
            output = {
                name: self.load_artifact(ref, tenant_id=context.tenant_id)
                for name, ref in pending["outputs"].items()
            }
        elif pending and plugin.effect != "read":
            if plugin.reconcile is None:
                raise UncertainEffect("External step has no reconciliation contract")
            output = await invoke(plugin.reconcile, inputs, context, config)
            if output is None and plugin.effect == "external":
                raise UncertainEffect("External effect remains uncertain")
        else:
            output = None
        if output is None:
            if plugin.effect != "read":

                def intent(s):
                    s.setdefault("effects", {})[effect_id] = {"state": "intent", "step_id": step.id}

                context.record(effect_id, "effect_intent", step_id=step.id, effect=plugin.effect)
                context.mutate(intent)
            with attempt_scope(AttemptObserver(context)):
                output = await invoke(plugin.execute, inputs, context, config)
        if not isinstance(output, dict) or set(output) != set(plugin.outputs):
            raise ValueError("Plugin output does not match declared ports")
        refs = {}
        for port, value in output.items():
            capture = await context.capture("step_output", value, port=port)
            if capture.get("artifact"):
                refs[port] = plain(capture["artifact"])
                context.edge(context.attempt_id, refs[port]["id"], "produced")
            self.registry.validate_value(plugin.outputs[port], value)
            await self._import_provenance(context, plain(value))
        if self.run_store.durable and (
            set(refs) != set(output) or any(r["redacted"] for r in refs.values())
        ):
            raise CaptureError("Durable step acceptance requires reproducible output captures")
        self._accept_step(
            context,
            step,
            key,
            refs,
            output,
            effect_id=effect_id if plugin.effect != "read" else None,
        )

    def _accept_step(self, context, step, key, refs, values, reused=False, effect_id=None):
        context.authorize("accept_step", context.step_id)
        context.authorize("read_source", context.state()["source_sha256"])

        def accept(state):
            for port, ref in refs.items():
                state["outputs"][step.id + "." + port] = ref
            if set(refs) == set(values):
                state["checkpoints"].setdefault(
                    key, {"outputs": refs, "producer_attempt_id": context.attempt_id}
                )
            if effect_id:
                state["effects"][effect_id].update(state="accepted", outputs=refs)
            state["cursor"] += 1

        context.mutate(accept)
        live = self._live_outputs.setdefault((context.tenant_id, context.run_id), {})
        live.update({step.id + "." + port: value for port, value in values.items()})
        context.record(
            uid(),
            "step_outcome",
            step_id=step.id,
            attempt_id=context.attempt_id,
            status="reused" if reused else "complete",
        )

    async def _import_provenance(self, context, value):
        if isinstance(value, dict):
            bundle = value.get("provenance")
            if isinstance(bundle, dict) and "records" in bundle:
                captured = await context.capture("upstream_provenance", bundle)
                if captured.get("artifact"):
                    context.graph(
                        lambda graph: graph.import_bundle(
                            bundle,
                            consumed_by=context.attempt_id,
                            artifact_id=captured["artifact"].id,
                        )
                    )
            for k, child in value.items():
                if k != "provenance":
                    await self._import_provenance(context, child)
        elif isinstance(value, list):
            for child in value:
                await self._import_provenance(context, child)

    async def _evaluate(self, context):
        from .decisions import advance_decision

        await advance_decision(context)

    def _failed_recipe(self, context, error_code):
        state = context.state()
        candidate = Candidate(
            recipe_id=state["active_recipe"],
            outputs=state["outputs"],
            evaluation=Evaluation(eligible=False, diagnostics=(error_code,)),
            error_code=error_code,
            provider_attempts=state["provider_attempts"],
            elapsed_seconds=time.time() - state["created_at"],
        )

        def failed(s):
            if candidate.recipe_id not in s["tried"]:
                s["candidates"].append(candidate.model_dump(mode="json"))
                s["tried"].append(candidate.recipe_id)
            s["phase"] = "decision"

        context.mutate(failed)
        context.record(
            candidate.id,
            "candidate",
            recipe_id=candidate.recipe_id,
            status="failed",
            error_code=error_code,
        )

    @staticmethod
    def _pending_effects(state):
        return tuple(
            key
            for key, value in state.get("effects", {}).items()
            if value.get("state") != "accepted"
        ) + tuple(
            key
            for key in state.get("sink_intents", {})
            if key not in state.get("sink_receipts", {})
        )

    def _select(self, candidates):
        eligible = [c for c in candidates if c.evaluation.eligible and c.error_code is None]
        if not eligible:
            return None
        if self.selector:
            selected = self.selector(tuple(eligible), self.config.product)
            if selected not in eligible:
                raise ValueError("Selector must choose an existing eligible candidate")
            return selected

        def rank(c):
            gates = {g.id: g for g in c.evaluation.gates}
            unmet = sum(
                key not in gates or gates[key].passed is not True
                for key in self.config.product.required_gates
            )
            return (
                not c.evaluation.satisfies(self.config.product),
                unmet,
                len(c.evaluation.diagnostics),
                c.provider_attempts,
                self.config.product.recipes.index(
                    next(r for r in self.config.product.recipes if r.id == c.recipe_id)
                ),
            )

        return min(eligible, key=rank)

    async def _stage_sinks(self, context):
        state = context.state()
        selected = self._select([Candidate.model_validate(c) for c in state["candidates"]])
        if selected is None:
            self._finish(context, "no_eligible_candidate")
            return
        outputs = self.result_outputs(selected, run_id=context.run_id, tenant_id=context.tenant_id)
        for sink in self.sinks:
            context.authorize("stage_candidates", getattr(sink, "id", type(sink).__name__))
            key = digest(
                [
                    context.run_id,
                    selected.model_dump(mode="json"),
                    getattr(sink, "id", type(sink).__name__),
                    getattr(sink, "revision", ""),
                ]
            )
            if key in state.get("sink_receipts", {}):
                continue
            intent = state.get("sink_intents", {}).get(key)
            receipt = None
            if intent:
                if not hasattr(sink, "reconcile"):
                    raise UncertainEffect("Sink has no reconciliation contract")
                receipt = await invoke(sink.reconcile, context, key)
                if receipt is None and not getattr(sink, "idempotent", False):
                    raise UncertainEffect("Sink write outcome is unknown")
            if receipt is None:
                context.mutate(
                    lambda s, key=key, sink=sink: s.setdefault("sink_intents", {}).update(
                        {key: {"sink_id": getattr(sink, "id", "custom")}}
                    )
                )
                try:
                    receipt = await invoke(sink.write, outputs, context, key)
                except Exception as exc:
                    raise UncertainEffect("Sink write acknowledgement unavailable") from exc
            if not isinstance(receipt, dict) or not receipt:
                raise UncertainEffect("Sink did not acknowledge a receipt")
            captured = await context.capture("sink_receipt", receipt)
            if not captured.get("artifact"):
                raise CaptureError("Sink acceptance requires retained receipt")
            ref = captured["artifact"].id
            context.mutate(
                lambda s, key=key, ref=ref: (
                    (
                        s.setdefault("sink_receipts", {}).update({key: ref}),
                        s["receipts"].append(ref),
                    )
                    and None
                )
            )
            context.record(
                uid(),
                "storage_mapping",
                receipt_ref=ref,
                sink_id=getattr(sink, "id", "custom"),
                candidate_recipe_id=selected.recipe_id,
            )
        self._finish(context, state.get("stopping_reason", "review_required"))

    def _finish(self, context, reason, *, suspended=False):
        context.authorize("accept_run", context.run_id)
        state = context.state()
        context.authorize("read_source", state["source_sha256"])
        candidates = [Candidate.model_validate(c) for c in state["candidates"]]
        selected = self._select(candidates)
        exceptional = reason in {
            "budget_exhausted",
            "step_failed",
            "policy_denied",
            "capture_or_admission_failed",
            "invalid_planner_decision",
        }
        quality: Literal["qualified", "assessed", "provisional", "failed"] = (
            "failed"
            if selected is None
            else "qualified"
            if selected.evaluation.qualified(self.config.product)
            else "assessed"
            if selected.evaluation.satisfies(self.config.product)
            else "provisional"
        )
        capture_status: Literal["complete", "partial", "unknown"] = (
            "partial"
            if any(
                c["status"] != "retained" or (c.get("artifact") or {}).get("redacted")
                for c in state["captures"]
            )
            else "complete"
        )
        version = digest(
            [tuple(c.id for c in candidates), selected.id if selected else None, reason]
        )
        selection_id = "selection:" + context.run_id + ":" + version
        report_id = "report:" + context.run_id
        version_id = report_id + ":" + version
        context.record(
            selection_id,
            "candidate_selection",
            selected_candidate_id=selected.id if selected else None,
            rejected_candidate_ids=tuple(
                c.id for c in candidates if selected is None or c.id != selected.id
            ),
            stopping_reason=reason,
        )
        for candidate in candidates:
            context.edge(
                candidate.id,
                selection_id,
                "selected" if selected and candidate.id == selected.id else "rejected",
            )
        context.record(report_id, "run_report_series")
        context.record(version_id, "run_report", stopping_reason=reason)
        context.edge(selection_id, version_id, "reported_as")
        for effect in self._pending_effects(state):
            context.edge(effect, version_id, "unresolved_effect")
        context.edge(version_id, report_id, "version_of")
        state = context.state()
        report = RunReport(
            run_id=context.run_id,
            tenant_id=context.tenant_id,
            plan_id=state["plan_id"],
            execution_status="suspended"
            if suspended
            else "partial"
            if exceptional and selected
            else "failed"
            if exceptional or selected is None
            else "complete",
            quality_status=quality,
            capture_status=capture_status,
            durability="durable" if self.run_store.durable else "memory",
            selected=selected,
            candidates=tuple(candidates),
            stopping_reason=reason,
            provider_attempts=state["provider_attempts"],
            usage=state["usage"],
            ready_for_review=selected is not None,
            provenance=state["provenance"],
            captures=tuple(state["captures"]),
            receipt_refs=tuple(state["receipts"]),
            uncertain_effects=self._pending_effects(state),
        )
        context.mutate(lambda s: s.update(report=report.model_dump(mode="json"), phase="done"))

    def result_outputs(self, candidate_or_report, *, run_id=None, tenant_id="local"):
        candidate = (
            candidate_or_report.selected
            if isinstance(candidate_or_report, RunReport)
            else candidate_or_report
        )
        if candidate is None:
            return {}
        run_id = (
            candidate_or_report.run_id if isinstance(candidate_or_report, RunReport) else run_id
        )
        self._authorize("read_run", run_id, tenant_id)
        if run_id is not None:
            state = self.run_store.get(run_id, tenant_id)
            self._authorize("read_source", state["source_sha256"], tenant_id)
        live = self._live_candidates.get((tenant_id, run_id, candidate.id))
        if live is not None:
            for ref in candidate.outputs.values():
                self.load_artifact(ref, tenant_id=tenant_id)
            return dict(live)
        values = {
            name: self.load_artifact(ref, tenant_id=tenant_id)
            for name, ref in candidate.outputs.items()
        }
        if candidate.output_ports and set(candidate.output_ports) != set(values):
            raise CaptureError(
                "Selected outputs were not retained and are unavailable in this process"
            )
        return values

    def get_report(self, run_id, *, tenant_id="local"):
        self._authorize("read_run", run_id, tenant_id)
        state = self.run_store.get(run_id, tenant_id)
        self._authorize("read_source", state["source_sha256"], tenant_id)
        if state.get("cancelled"):
            return RunReport(
                run_id=run_id,
                tenant_id=tenant_id,
                plan_id=state["plan_id"],
                execution_status="cancelled",
                quality_status="provisional",
                capture_status="partial",
                durability="durable" if self.run_store.durable else "memory",
                stopping_reason="cancelled",
                provider_attempts=state["provider_attempts"],
                provenance=state["provenance"],
                captures=tuple(state["captures"]),
                uncertain_effects=self._pending_effects(state),
            )
        if not state.get("report"):
            return None
        report = RunReport.model_validate(state["report"])
        manifest = self.capture_manifest(run_id, tenant_id=tenant_id)
        incomplete = any(
            c["status"] != "retained" or (c.get("artifact") or {}).get("redacted") for c in manifest
        )
        if incomplete:
            report = report.model_copy(
                update={
                    "capture_status": "partial",
                    "captures": tuple(manifest),
                    "provenance": state["provenance"],
                    "ready_for_review": report.ready_for_review
                    and not state.get("capture_tombstones"),
                }
            )
        return report

    def capture_manifest(self, run_id, *, tenant_id="local"):
        self._authorize("read_capture_metadata", run_id, tenant_id)
        state = self.run_store.get(run_id, tenant_id)
        from copy import deepcopy

        manifest = deepcopy(state["captures"])
        tombstones = state.get("capture_tombstones", {})
        for item in manifest:
            ref = item.get("artifact")
            if ref:
                self._authorize("read_source_metadata", ref["id"], tenant_id)
                if ref["id"] in tombstones:
                    item["status"] = (
                        "deleted" if tombstones[ref["id"]] == "deleted" else "deletion_pending"
                    )
                elif ref.get("expires_at") is not None and ref["expires_at"] <= time.time():
                    item["status"] = "expired"
        return manifest

    def purge_captures(self, run_id, *, tenant_id="local", expired_only=True, kinds=None):
        import fnmatch

        self._authorize("purge_artifacts", run_id, tenant_id)
        state = self.run_store.get(run_id, tenant_id)
        owner = uid()
        cancelled = state.get("cancelled", False)
        fence = None if cancelled else self.run_store.claim(run_id, tenant_id, owner)

        def update(callback):
            return self.run_store.update(
                run_id,
                tenant_id,
                callback,
                owner=None if cancelled else owner,
                fence=fence,
                allow_cancelled=cancelled,
            )

        deleted = []
        try:
            for item in state["captures"]:
                ref = item.get("artifact")
                if not ref or (
                    kinds and not any(fnmatch.fnmatchcase(item["kind"], p) for p in kinds)
                ):
                    continue
                if expired_only and (
                    ref.get("expires_at") is None or ref["expires_at"] > time.time()
                ):
                    continue
                self._authorize("purge_artifact", ref["id"], tenant_id)

                def intent(current, ref=ref):
                    current.setdefault("capture_tombstones", {}).setdefault(ref["id"], "pending")

                update(intent)
                self.artifact_store.delete(ArtifactRef.model_validate(ref), tenant_id=tenant_id)
                try:
                    self.artifact_store.get(ArtifactRef.model_validate(ref), tenant_id=tenant_id)
                except (KeyError, FileNotFoundError):
                    pass
                else:
                    raise CaptureError("Artifact store has not acknowledged deletion")

                def acknowledge(current, ref=ref):
                    current["capture_tombstones"][ref["id"]] = "deleted"
                    graph = ProvenanceGraph(run_id, tenant_id, current["provenance"])
                    tombstone = "tombstone:" + ref["id"]
                    graph.record(
                        tombstone,
                        "capture_tombstone",
                        target_ref=ref["id"],
                        sha256=ref["sha256"],
                        reason="retention" if expired_only else "host_request",
                    )
                    graph.edge(ref["id"], tombstone, "deleted_as")
                    graph.gap("deleted_artifact:" + ref["id"])
                    current["provenance"] = graph.data

                update(acknowledge)
                deleted.append(ref["id"])
        finally:
            if fence is not None:
                self.run_store.release(run_id, tenant_id, owner, fence)
        return tuple(deleted)

    async def arun(self, source, *, run_id=None, tenant_id="local", context=None):
        run_id = await asyncio.to_thread(
            self.start, source, run_id=run_id, tenant_id=tenant_id, context=context
        )
        return await self.aresume(run_id, tenant_id=tenant_id)

    def run(self, source, **kwargs):
        return sync(self.arun(source, **kwargs))

    async def aresume(self, run_id, *, tenant_id="local"):
        while self.get_report(run_id, tenant_id=tenant_id) is None:
            await self.aadvance(run_id, tenant_id=tenant_id)
        return self.get_report(run_id, tenant_id=tenant_id)

    def resume(self, run_id, **kwargs):
        return sync(self.aresume(run_id, **kwargs))

    def cancel(self, run_id, *, tenant_id="local"):
        self._authorize("cancel", run_id, tenant_id)
        return self.run_store.cancel(run_id, tenant_id)

    def lineage(self, run_id, target=None, *, tenant_id="local", **bounds):
        self._authorize("read_lineage", run_id, tenant_id)
        state = self.run_store.get(run_id, tenant_id)
        result = ProvenanceGraph(run_id, tenant_id, state["provenance"]).lineage(
            target or run_id, **bounds
        )
        for record in result["records"]:
            self._authorize("read_source_metadata", record["id"], tenant_id)
        return result

    def export_run(self, run_id, *, tenant_id="local", include_payloads=False):
        self._authorize("export_run", run_id, tenant_id)
        state = self.run_store.get(run_id, tenant_id)
        for record in state["provenance"]["records"]:
            self._authorize("read_source_metadata", record["id"], tenant_id)
        result = {
            "report": state.get("report"),
            "provenance": state["provenance"],
            "captures": state["captures"],
        }
        if include_payloads:
            self._authorize("export_payloads", run_id, tenant_id)
            payloads = {}
            for capture in state["captures"]:
                if capture.get("artifact"):
                    payloads[capture["artifact"]["id"]] = plain(
                        self.load_artifact(capture["artifact"], tenant_id=tenant_id)
                    )
            result["payloads"] = payloads
        return json.loads(json.dumps(result))

    async def aiter_batch(self, sources=None, *, tenant_id="local", batch_id=None):
        from .batch import iterate_batch

        async with contextlib.aclosing(
            iterate_batch(self, sources, tenant_id=tenant_id, batch_id=batch_id)
        ) as stream:
            async for report in stream:
                yield report

    def iter_batch(self, sources=None, **kwargs):
        async def collect():
            return [report async for report in self.aiter_batch(sources, **kwargs)]

        yield from sync(collect())
