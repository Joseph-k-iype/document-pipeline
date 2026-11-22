"""Explicit optional Temporal execution; histories contain bounded references only.

Import this module only in hosts using the ``temporal`` extra. Clients, worker
factories, tenant authorization and durable stores are supplied by the host.
Temporal provides at-least-once activities, while the core owns claims, fencing,
budgets, capture and acceptance. Provider effects are never exactly-once.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import math
from contextlib import suppress
from datetime import timedelta

from temporalio import activity, workflow
from temporalio.common import RetryPolicy, WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import ApplicationError, WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode

RESOURCES = ("native", "layout", "model", "graph", "index", "validation")
_UNCERTAIN = {
    RPCStatusCode.UNAVAILABLE,
    RPCStatusCode.DEADLINE_EXCEEDED,
    RPCStatusCode.UNKNOWN,
    RPCStatusCode.CANCELLED,
}


def _identity(value):
    if not isinstance(value, str) or not value or len(value.encode()) > 256:
        raise ValueError("Run, tenant and queue identities must be nonempty and bounded")
    return value


def _queues(task_queue, resource_queues=None):
    _identity(task_queue)
    queues = {resource: _identity(task_queue + "-" + resource) for resource in RESOURCES}
    if resource_queues is not None:
        if not isinstance(resource_queues, dict) or len(resource_queues) > 32:
            raise ValueError("Resource queue mapping must be bounded")
        for resource, queue in resource_queues.items():
            _identity(resource)
            queues[resource] = _identity(queue)
    if len(queues) > 32:
        raise ValueError("Resource queue mapping must be bounded")
    return queues


def _durable(orchestrator):
    if not all(
        getattr(getattr(orchestrator, name, None), "durable", False) is True
        for name in ("run_store", "artifact_store")
    ):
        raise ValueError("Temporal requires acknowledged durable run and artifact stores")


async def _invoke(function, *args, **kwargs):
    if inspect.iscoroutinefunction(function):
        return await function(*args, **kwargs)
    result = await asyncio.to_thread(function, *args, **kwargs)
    return await result if inspect.isawaitable(result) else result


def _receipt(value, run_id, queues):
    if not isinstance(value, dict) or set(value) != {"run_id", "done", "next_resource"}:
        raise ValueError("Invalid bounded advance receipt")
    if (
        value["run_id"] != run_id
        or type(value["done"]) is not bool
        or value["next_resource"] not in queues
    ):
        raise ValueError("Invalid run or resource in advance receipt")
    return {key: value[key] for key in ("run_id", "done", "next_resource")}


@workflow.defn(name="ko.run")
class KnowledgeWorkflow:
    """A finite deterministic controller with no document or report payloads."""

    @workflow.run
    async def run(self, request: dict) -> dict:
        try:
            if set(request) != {
                "run_id",
                "tenant_id",
                "resource_queues",
                "next_resource",
                "max_transitions",
            }:
                raise ValueError("Invalid workflow references")
            run_id, tenant_id = _identity(request["run_id"]), _identity(request["tenant_id"])
            queues = request["resource_queues"]
            if not isinstance(queues, dict) or not 1 <= len(queues) <= 32:
                raise ValueError("Invalid workflow queues")
            for resource, queue in queues.items():
                _identity(resource)
                _identity(queue)
            resource = request["next_resource"]
            maximum = request["max_transitions"]
            if resource not in queues or type(maximum) is not int or not 1 <= maximum <= 100_000:
                raise ValueError("Invalid workflow bound or resource")
        except (KeyError, TypeError, ValueError):
            raise ApplicationError(
                "Invalid workflow references", type="ko.validation", non_retryable=True
            ) from None
        for _ in range(maximum):
            value = await workflow.execute_activity(
                "ko.advance",
                {"run_id": run_id, "tenant_id": tenant_id},
                task_queue=queues[resource],
                start_to_close_timeout=timedelta(hours=1),
                schedule_to_close_timeout=timedelta(hours=3),
                heartbeat_timeout=timedelta(seconds=15),
                cancellation_type=workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
                retry_policy=RetryPolicy(
                    maximum_attempts=3,
                    initial_interval=timedelta(seconds=1),
                    maximum_interval=timedelta(seconds=10),
                    non_retryable_error_types=[
                        "ko.permanent",
                        "ko.validation",
                        "ko.policy",
                        "ko.budget",
                        "ko.cancelled",
                    ],
                ),
            )
            try:
                receipt = _receipt(value, run_id, queues)
            except (ValueError, TypeError):
                raise ApplicationError(
                    "Invalid advance receipt", type="ko.validation", non_retryable=True
                ) from None
            if receipt["done"]:
                return {"run_id": run_id, "done": True}
            resource = receipt["next_resource"]
        raise ApplicationError(
            "Finite workflow transition bound exceeded", type="ko.budget", non_retryable=True
        )


class RunHandle:
    """Temporal status and cancellation; accepted reports load from core stores."""

    def __init__(self, temporal_handle, orchestrator, *, run_id, tenant_id, workflow_id):
        self._handle, self._orchestrator = temporal_handle, orchestrator
        self.run_id, self.tenant_id, self.workflow_id = run_id, tenant_id, workflow_id

    async def status(self) -> str:
        description = await self._handle.describe()
        return description.status.name if description.status is not None else "UNKNOWN"

    async def result(self):
        receipt = await self._handle.result()
        if receipt != {"run_id": self.run_id, "done": True}:
            raise ValueError("Workflow returned an invalid completion reference")
        report = await _invoke(self._orchestrator.get_report, self.run_id, tenant_id=self.tenant_id)
        if report is None:
            raise RuntimeError("Workflow completed without an accepted core report")
        return report

    async def cancel(self):
        # Fence core writes before requesting cancellation, even if the Temporal
        # service is unavailable. An activity receiving cancellation fences too.
        await _invoke(self._orchestrator.cancel, self.run_id, tenant_id=self.tenant_id)
        try:
            await self._handle.cancel()
        except RPCError as error:
            if error.status != RPCStatusCode.NOT_FOUND:
                raise


class TemporalExecutor:
    def __init__(self, client, orchestrator, *, task_queue="ko", resource_queues=None):
        _durable(orchestrator)
        self.client, self.orchestrator = client, orchestrator
        self.task_queue, self.resource_queues = task_queue, _queues(task_queue, resource_queues)
        capabilities = getattr(orchestrator, "inspect_capabilities", None)
        if capabilities is not None:
            manifest = capabilities()
            plugins = manifest.get("plugins", ()) if isinstance(manifest, dict) else manifest
            for item in plugins:
                if item.get("resource", "native") not in self.resource_queues:
                    raise ValueError("Plugin resource requires a configured worker queue")

    async def submit(self, source, *, tenant_id="local", run_id=None, context=None) -> RunHandle:
        _identity(tenant_id)
        if run_id is not None:
            _identity(run_id)
        # Run context belongs in the host's protected capture, never Temporal
        # payloads or memo. Preserve hosts whose start API predates context.
        start_options = {"run_id": run_id, "tenant_id": tenant_id}
        if context is not None:
            start_options["context"] = context
        captured = await _invoke(self.orchestrator.start, source, **start_options)
        _identity(captured)
        workflow_id = (
            "ko-"
            + hashlib.sha256(
                json.dumps([tenant_id, captured], separators=(",", ":")).encode()
            ).hexdigest()
        )
        memo = {"ko_run_id": captured, "ko_tenant_id": tenant_id, "ko_contract": "1"}
        config = self.orchestrator.config
        # A lost activity reply can need one extra routing transition after the
        # committed cursor has moved to another resource queue.
        maximum = (
            2
            * min(config.budget.max_recipes, len(config.product.recipes))
            * (len(config.workflow.steps) + 3)
            + 16
        )
        if maximum > 100_000:
            raise ValueError("Workflow transition bound is too large")
        next_resource = "native"
        if hasattr(self.orchestrator, "next_resource"):
            next_resource = await _invoke(
                self.orchestrator.next_resource, captured, tenant_id=tenant_id
            )
        if next_resource not in self.resource_queues:
            raise ValueError("Run requires an unconfigured worker resource")
        request = {
            "run_id": captured,
            "tenant_id": tenant_id,
            "resource_queues": dict(self.resource_queues),
            "next_resource": next_resource,
            "max_transitions": maximum,
        }
        try:
            handle = await self.client.start_workflow(
                KnowledgeWorkflow.run,
                request,
                id=workflow_id,
                task_queue=self.task_queue,
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                id_conflict_policy=WorkflowIDConflictPolicy.FAIL,
                memo=memo,
            )
        except (WorkflowAlreadyStartedError, RPCError, TimeoutError) as error:
            if isinstance(error, RPCError) and error.status not in _UNCERTAIN:
                raise
            handle = self.client.get_workflow_handle(workflow_id)
            try:
                description = await handle.describe()
            except Exception:
                # Uncertainty is returned to the caller; a subsequent submit
                # uses the same captured identity, never a replacement ID.
                raise error from None
            if (
                description.workflow_type != "ko.run"
                or description.task_queue != self.task_queue
                or await description.memo() != memo
            ):
                raise ValueError("Existing workflow identity does not match captured run") from None
        return RunHandle(
            handle, self.orchestrator, run_id=captured, tenant_id=tenant_id, workflow_id=workflow_id
        )


class TemporalActivities:
    """Trusted per-tenant factories and authorization, never caller principals.

    ``authorize`` receives tenant_id, run_id and action keyword arguments. It
    must consult host-owned policy. ``shared=False`` is an explicit local-host
    escape hatch; all stores still must acknowledge durability.
    """

    def __init__(
        self,
        orchestrator_factory,
        *,
        authorize=None,
        shared=True,
        heartbeat_interval=5,
        task_queue="ko",
        resource_queues=None,
    ):
        if shared and authorize is None:
            raise ValueError("Shared workers require host authorization")
        if not math.isfinite(heartbeat_interval) or not 0 < heartbeat_interval < 15:
            raise ValueError("Heartbeat interval must be positive and shorter than its timeout")
        self.factory, self.authorize = orchestrator_factory, authorize
        self.heartbeat_interval = heartbeat_interval
        self.resource_queues = _queues(task_queue, resource_queues)

    async def _heartbeat(self, run_id):
        while True:
            activity.heartbeat({"run_id": run_id})
            await asyncio.sleep(self.heartbeat_interval)

    @activity.defn(name="ko.advance")
    async def advance(self, request: dict) -> dict:
        orchestrator = None
        heartbeat = None
        try:
            if not isinstance(request, dict) or set(request) != {"run_id", "tenant_id"}:
                raise ValueError("Only run and tenant references are accepted")
            run_id, tenant_id = _identity(request["run_id"]), _identity(request["tenant_id"])
            if (
                self.authorize is not None
                and await _invoke(
                    self.authorize, tenant_id=tenant_id, run_id=run_id, action="advance"
                )
                is not True
            ):
                raise PermissionError("Host denied run execution")
            orchestrator = await _invoke(self.factory, tenant_id)
            _durable(orchestrator)
            heartbeat = asyncio.create_task(self._heartbeat(run_id))
            if hasattr(orchestrator, "next_resource"):
                resource = await _invoke(orchestrator.next_resource, run_id, tenant_id=tenant_id)
                if resource not in self.resource_queues:
                    raise ValueError("Run requires an unconfigured worker resource")
                # A retry can observe a cursor committed by the original
                # attempt. Route its next step to the correct resource worker.
                current_queue = activity.info().task_queue
                if (
                    current_queue in self.resource_queues.values()
                    and current_queue != self.resource_queues[resource]
                ):
                    return {"run_id": run_id, "done": False, "next_resource": resource}
            return _receipt(
                await orchestrator.aadvance(run_id, tenant_id=tenant_id),
                run_id,
                self.resource_queues,
            )
        except asyncio.CancelledError:
            if orchestrator is not None:
                try:
                    await asyncio.shield(_invoke(orchestrator.cancel, run_id, tenant_id=tenant_id))
                except Exception:
                    raise ApplicationError(
                        "Durable cancellation fence failed", type="ko.permanent", non_retryable=True
                    ) from None
            raise
        except Exception as error:
            from .stores import FenceLost, LeaseBusy, RunCancelled

            transient = isinstance(error, (TimeoutError, ConnectionError, FenceLost, LeaseBusy))
            category = "transient" if transient else "permanent"
            if isinstance(error, PermissionError):
                category = "policy"
            elif isinstance(error, (ValueError, TypeError, KeyError)):
                category = "validation"
            elif isinstance(error, RunCancelled):
                category = "cancelled"
            # Keep provider and document exception messages outside history.
            raise ApplicationError(
                "Core advance failed", type="ko." + category, non_retryable=not transient
            ) from None
        finally:
            if heartbeat is not None:
                heartbeat.cancel()
                with suppress(asyncio.CancelledError):
                    await heartbeat


def build_workers(
    client,
    orchestrator_factory,
    *,
    authorize=None,
    shared=True,
    task_queue="ko",
    resource_queues=None,
    max_concurrent_activities=2,
):
    """Build unstarted workers; the host owns entering and shutting them down.

    One workflow worker and one activity worker per distinct resource queue are
    returned. The same trusted core factory backs every resource worker.
    """
    from temporalio.worker import Worker

    activities = TemporalActivities(
        orchestrator_factory,
        authorize=authorize,
        shared=shared,
        task_queue=task_queue,
        resource_queues=resource_queues,
    )
    workers = [Worker(client, task_queue=task_queue, workflows=[KnowledgeWorkflow])]
    for queue in dict.fromkeys(activities.resource_queues.values()):
        if queue == task_queue:
            raise ValueError("Workflow and resource worker queues must be distinct")
        workers.append(
            Worker(
                client,
                task_queue=queue,
                activities=[activities.advance],
                max_concurrent_activities=max_concurrent_activities,
            )
        )
    return workers
