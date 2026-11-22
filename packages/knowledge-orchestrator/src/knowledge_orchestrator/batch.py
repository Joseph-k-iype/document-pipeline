"""Recoverable finite admission manifests and bounded document execution."""

from __future__ import annotations

import asyncio
import contextlib
import time

from monitoring_audit.attempts import AttemptHookError, attempt_scope

from .context import AttemptObserver, BudgetExhausted, StepContext, invoke
from .contracts import RunReport, digest, uid
from .provenance import ProvenanceGraph
from .stores import FenceLost, LeaseBusy, RunCancelled


def _failure(orchestrator, run_id, tenant_id, reason, state=None, *, unavailable=False):
    state = state or {}
    graph = ProvenanceGraph(run_id, tenant_id, state.get("provenance"))
    if not state.get("provenance"):
        graph.record(run_id, "workflow_run", batch_id=state.get("batch_id"))
    captures = list(state.get("captures", ()))
    if unavailable:
        graph.gap("source_unavailable")
        captures.append({"id": uid(), "kind": "source", "status": "unavailable", "artifact": None})
    return RunReport(
        run_id=run_id,
        tenant_id=tenant_id,
        plan_id=state.get("plan_id", digest(orchestrator.config)),
        execution_status="failed",
        quality_status="failed",
        capture_status="partial",
        durability="durable" if orchestrator.run_store.durable else "memory",
        stopping_reason=reason,
        provenance=graph.data,
        captures=tuple(captures),
        provider_attempts=state.get("provider_attempts", 0),
        usage=state.get("usage", {}),
    )


async def iterate_batch(orchestrator, sources, *, tenant_id, batch_id=None):
    batch_id = batch_id or uid()
    orchestrator._authorize("execute_batch", batch_id, tenant_id)
    # Stable pre-admission identity is separate from the final manifest digest.
    identity = orchestrator.plan(b"", tenant_id=tenant_id).id
    store = orchestrator.run_store
    graph = ProvenanceGraph(batch_id, tenant_id)
    graph.record(batch_id, "batch_run", plan_id=identity)
    state = store.create(
        batch_id,
        tenant_id,
        {
            "plan_id": identity,
            "source_sha256": digest(["batch", batch_id]),
            "manifest": [],
            "manifest_bytes": 0,
            "manifest_digest": None,
            "budget": orchestrator.config.budget.model_dump(mode="json"),
            "created_at": time.time(),
            "deadline_at": time.time() + orchestrator.config.budget.deadline_seconds,
            "provider_attempts": 0,
            "usage": {},
            "results": {},
            "kind": "batch",
            "phase": "admission",
            "remediation_waves": 0,
            "wave": {},
            "captures": [],
            "provenance": graph.data,
            "provider_captures": {},
        },
    )
    if state.get("kind") != "batch":
        raise ValueError("Batch identity belongs to a document run")
    owner = uid()
    fence = store.claim(batch_id, tenant_id, owner)
    pending: set[asyncio.Task] = set()

    def mutate(callback):
        def apply(state):
            callback(state)

        return store.update(batch_id, tenant_id, apply, owner=owner, fence=fence)

    def remaining():
        current = store.get(batch_id, tenant_id)
        if current.get("cancelled"):
            raise RunCancelled("Batch cancelled")
        seconds = current["deadline_at"] - time.time()
        if seconds <= 0:
            raise BudgetExhausted("Batch deadline exhausted")
        return seconds

    async def heartbeat():
        while True:
            await asyncio.sleep(10)
            await asyncio.to_thread(store.renew, batch_id, tenant_id, owner, fence)

    lease = asyncio.create_task(heartbeat())

    async def admit(source, index):
        current = store.get(batch_id, tenant_id)
        manifest = current["manifest"]
        if index >= current["budget"]["batch_max_documents"]:
            raise ValueError("Batch document bound exceeded")
        orchestrator._authorize("read_source", "source", tenant_id)
        error = None
        try:
            async with asyncio.timeout(remaining()):
                data = await asyncio.to_thread(orchestrator._source, source)
        except PermissionError:
            raise
        except (TypeError, OSError, ValueError) as exc:
            data, error = None, type(exc).__name__
        source_digest = digest(data) if data is not None else None
        if index < len(manifest):
            item = manifest[index]
            if item.get("source_sha256") != source_digest or item.get("source_error") != error:
                raise ValueError("Batch replay does not match admitted prefix")
        else:
            size = len(data) if data is not None else 0
            if current["manifest_bytes"] + size > current["budget"]["batch_max_bytes"]:
                raise ValueError("Batch byte bound exceeded")
            run_id = digest([batch_id, index, source_digest or "invalid_source"])
            item = {
                "index": index,
                "run_id": run_id,
                "source_sha256": source_digest,
                "size_bytes": size,
                "source_error": error,
                "source_ref": None,
                "source_status": "unavailable" if error else "pending",
            }
            if error:
                item["error_report"] = _failure(
                    orchestrator, run_id, tenant_id, "invalid_source:" + error, unavailable=True
                ).model_dump(mode="json")
            # Record the child intent before start; every acknowledged child is tracked.
            mutate(
                lambda s: (
                    (
                        s["manifest"].append(item),
                        s.update(manifest_bytes=s["manifest_bytes"] + size),
                    )
                    and None
                )
            )
        if error:
            return
        try:
            child = store.get(item["run_id"], tenant_id)
        except KeyError:
            async with asyncio.timeout(remaining()):
                await asyncio.to_thread(
                    orchestrator.start,
                    data,
                    run_id=item["run_id"],
                    tenant_id=tenant_id,
                    _batch_id=batch_id,
                )
            child = store.get(item["run_id"], tenant_id)
        if child.get("batch_id") != batch_id or child["source_sha256"] != source_digest:
            raise ValueError("Batch child identity conflicts with admitted source")
        mutate(
            lambda s: s["manifest"][index].update(
                source_ref=child.get("source_ref"),
                source_status="retained" if child.get("source_ref") else "unavailable",
            )
        )

    async def execute(item):
        index, run_id = item["index"], item["run_id"]
        current = store.get(batch_id, tenant_id)
        if str(index) in current["results"]:
            return index, RunReport.model_validate(current["results"][str(index)])
        if "error_report" in item:
            report = RunReport.model_validate(item["error_report"])
        else:
            try:
                report = await orchestrator.aresume(run_id, tenant_id=tenant_id)
            except (PermissionError, RunCancelled, FenceLost, LeaseBusy):
                raise
            except Exception as exc:
                # A bad captured source or incompatible child cannot erase peer outcomes.
                report = _failure(
                    orchestrator,
                    run_id,
                    tenant_id,
                    "resume_failed:" + type(exc).__name__,
                    store.get(run_id, tenant_id),
                )
        mutate(lambda s: s["results"].update({str(index): report.model_dump(mode="json")}))
        return index, report

    async def collect(items, *, streaming):
        iterator = iter(items)

        def fill():
            while len(pending) < state["budget"]["concurrency"]:
                item = next(iterator, None)
                if item is None:
                    break
                pending.add(asyncio.create_task(execute(item)))

        fill()
        while pending:
            done, _ = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            # Keep every finished task tracked until its result has been consumed.
            for task in done:
                pending.remove(task)
                index, report = await task
                if streaming:
                    yield report
            fill()

    try:
        if state["phase"] == "admission":
            if sources is None:
                raise ValueError(
                    "Unsealed batch requires source replay including the admitted prefix and remainder"
                )
            index = 0
            if hasattr(sources, "__aiter__"):
                iterator = aiter(sources)
                while True:
                    try:
                        async with asyncio.timeout(remaining()):
                            source = await anext(iterator)
                    except StopAsyncIteration:
                        break
                    await admit(source, index)
                    index += 1
            else:
                iterator, sentinel = iter(sources), object()
                while True:
                    async with asyncio.timeout(remaining()):
                        source = await asyncio.to_thread(next, iterator, sentinel)
                    if source is sentinel:
                        break
                    await admit(source, index)
                    index += 1
            if index < len(store.get(batch_id, tenant_id)["manifest"]):
                raise ValueError("Batch replay omitted part of the admitted prefix")
            mutate(lambda s: s.update(manifest_digest=digest(s["manifest"]), phase="execution"))
        state = store.get(batch_id, tenant_id)
        manifest = state["manifest"]
        if state["manifest_digest"] != digest(manifest):
            raise ValueError("Sealed batch manifest integrity mismatch")
        if state["phase"] != "complete":
            async for report in collect(manifest, streaming=not orchestrator.batch_evaluator):
                yield report
            if orchestrator.batch_evaluator:
                state = store.get(batch_id, tenant_id)
                if "evaluation" not in state:
                    # A claimed request is never repeated after an unknown interruption.
                    mutate(lambda s: s.update(evaluation={"status": "started", "document_ids": []}))
                    reports = tuple(
                        RunReport.model_validate(state["results"][str(i)])
                        for i in range(len(manifest))
                    )
                    context = StepContext(
                        orchestrator, batch_id, tenant_id, owner, fence, step_id="batch_evaluator"
                    )
                    context.record(context.attempt_id, "batch_evaluation_attempt")
                    context.edge(batch_id, context.attempt_id, "contains")
                    for item in manifest:
                        orchestrator._authorize(
                            "read_source", item["source_sha256"] or item["run_id"], tenant_id
                        )
                    try:
                        with attempt_scope(AttemptObserver(context)):
                            async with asyncio.timeout(remaining()):
                                decision = await invoke(
                                    orchestrator.batch_evaluator,
                                    reports,
                                    {
                                        "batch_id": batch_id,
                                        "tenant_id": tenant_id,
                                        "execution_context": context,
                                    },
                                )
                    except AttemptHookError as exc:
                        if getattr(exc, "reason_code", None) == "policy_denied":
                            raise PermissionError(
                                "Corpus evaluator provider policy denied"
                            ) from None
                        if getattr(exc, "reason_code", None) != "budget_exhausted":
                            raise
                        mutate(
                            lambda s: s.update(
                                evaluation={"status": "budget_exhausted", "document_ids": []}
                            )
                        )
                    except (BudgetExhausted, TimeoutError):
                        mutate(
                            lambda s: s.update(
                                evaluation={"status": "budget_exhausted", "document_ids": []}
                            )
                        )
                    else:
                        if not isinstance(decision, dict):
                            raise ValueError("Batch evaluator must return a diagnostic mapping")
                        targets = tuple(dict.fromkeys(decision.get("document_ids", ())))
                        known = {item["run_id"] for item in manifest if "error_report" not in item}
                        if not set(targets) <= known:
                            raise ValueError("Corpus evaluator targeted an unknown document")
                        evaluation = {
                            "status": "complete",
                            "document_ids": targets,
                            "diagnostics": tuple(
                                str(d)[:128] for d in decision.get("diagnostics", ())
                            )[:100],
                        }
                        mutate(lambda s: s.update(evaluation=evaluation))
                state = store.get(batch_id, tenant_id)
                if state["evaluation"]["status"] == "started":
                    mutate(lambda s: s["evaluation"].update(status="interrupted"))
                if not state["remediation_waves"] and state["budget"]["max_remediation_waves"]:
                    wave = {}
                    for run_id in state["evaluation"].get("document_ids", ()):
                        child = store.get(run_id, tenant_id)
                        unused = [
                            r
                            for r in orchestrator.config.product.recipes
                            if r.id not in child["tried"]
                        ]
                        if unused and len(child["tried"]) < child["budget"]["max_recipes"]:
                            wave[run_id] = {"recipe_id": unused[0].id, "status": "pending"}
                    mutate(lambda s: s.update(remediation_waves=1, wave=wave))
                # One selected recipe per target, preserving candidates, counters and deadline.
                for run_id, request in store.get(batch_id, tenant_id)["wave"].items():
                    if request["status"] == "complete":
                        continue
                    child = store.get(run_id, tenant_id)
                    recipe = request["recipe_id"]
                    if request["status"] == "pending":
                        if recipe not in child["tried"] and child["active_recipe"] != recipe:
                            store.update(
                                run_id,
                                tenant_id,
                                lambda s, recipe=recipe: s.update(
                                    report=None,
                                    phase="steps",
                                    active_recipe=recipe,
                                    cursor=0,
                                    outputs={},
                                ),
                            )
                            orchestrator._live_outputs.pop((tenant_id, run_id), None)
                        mutate(lambda s, run_id=run_id: s["wave"][run_id].update(status="started"))
                    item = next(item for item in manifest if item["run_id"] == run_id)
                    # The old final report remains buffered until the new result is accepted.
                    mutate(lambda s, index=item["index"]: s["results"].pop(str(index), None))
                    await execute(item)
                    mutate(lambda s, run_id=run_id: s["wave"][run_id].update(status="complete"))
            mutate(lambda s: s.update(phase="complete"))
        if orchestrator.batch_evaluator or state["phase"] == "complete":
            final = store.get(batch_id, tenant_id)["results"]
            for index in range(len(manifest)):
                yield RunReport.model_validate(final[str(index)])
    finally:
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        lease.cancel()
        with contextlib.suppress(asyncio.CancelledError, FenceLost, RunCancelled):
            await lease
        store.release(batch_id, tenant_id, owner, fence)
