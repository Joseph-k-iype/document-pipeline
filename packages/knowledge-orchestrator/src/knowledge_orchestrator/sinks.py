"""Candidate-only staging with explicit effect reconciliation.

The graph's protected write-plan store and actual mutation markers are authoritative.
The optional bindings mapping lets a host retain idempotency-key to plan mappings.
An unobserved mapping or unfinished marker set never becomes a successful receipt.
"""

from __future__ import annotations

import asyncio
import copy
import inspect
from uuid import NAMESPACE_URL, uuid5

from .contracts import digest


async def _authorize(context, action, target):
    allowed = context.authorize(action, target)
    allowed = await allowed if inspect.isawaitable(allowed) else allowed
    if allowed is not True:
        raise PermissionError("Staging access denied")


def _scope(context, key):
    if not key:
        raise ValueError("An idempotency key is required")
    return (context.tenant_id, key)


class MemoryStagingSink:
    id = "memory-staging"
    revision = "1"
    durable = False

    def __init__(self):
        self.outputs = {}
        self._receipts = {}
        self._digests = {}
        self._lock = asyncio.Lock()

    async def write(self, outputs, context, idempotency_key):
        await _authorize(context, "stage", self.id)
        scope, checksum = _scope(context, idempotency_key), digest(outputs)
        async with self._lock:
            if scope in self._receipts:
                if self._digests[scope] != checksum:
                    raise ValueError("Idempotency key was used with different outputs")
                return copy.deepcopy(self._receipts[scope])
            receipt = {
                "sink_id": self.id,
                "sink_revision": self.revision,
                "idempotency_key": idempotency_key,
                "tenant_id": context.tenant_id,
                "state": "candidate",
                "durability": "memory",
                "output_digest": checksum,
                "output_ports": sorted(outputs),
            }
            self.outputs[scope] = copy.deepcopy(outputs)
            self._digests[scope], self._receipts[scope] = checksum, receipt
            return copy.deepcopy(receipt)

    async def reconcile(self, context, idempotency_key):
        await _authorize(context, "stage_reconcile", self.id)
        return copy.deepcopy(self._receipts.get(_scope(context, idempotency_key)))


class GraphStagingSink:
    revision = "1"

    def __init__(
        self, *, client, graph, namespace, bindings=None, plan_store=None, coordinator=None
    ):
        if client is None or graph is None or not namespace:
            raise ValueError(
                "An explicit extraction client, candidate graph and namespace are required"
            )
        self.client, self.graph, self.namespace = client, graph, namespace
        self.id = "graph-staging:" + digest({"graph": graph.name, "namespace": namespace})[:24]
        self.durable = False  # A graph's durability does not acknowledge host binding durability.
        self.bindings = bindings if bindings is not None else {}
        self.plan_store, self.coordinator = plan_store, coordinator
        self._lock = asyncio.Lock()

    def _context(self, context, key):
        # entity-extract requires materialization to be a distinct audited execution.
        return context.sdk_context.model_copy(
            update={
                "run_id": str(uuid5(NAMESPACE_URL, f"{self.id}:{context.tenant_id}:{key}")),
                "parent_run_id": context.run_id,
                "operation_id": str(
                    uuid5(NAMESPACE_URL, f"{self.id}:{context.tenant_id}:{key}:write")
                ),
            }
        )

    def _options(self, context, key):
        return {
            "graph": self.graph,
            "context": self._context(context, key),
            "plan_store": self.plan_store,
            "coordinator": self.coordinator,
        }

    def _receipt(self, binding, receipts):
        return {
            "sink_id": self.id,
            "sink_revision": self.revision,
            "state": "candidate",
            "namespace": self.namespace,
            "graph_id": self.graph.name,
            "plan_id": binding["plan_id"],
            "output_digest": binding["output_digest"],
            "receipts": list(receipts),
            "graph_durable": bool(getattr(self.graph, "durable", False)),
            "durability": "unknown" if getattr(self.graph, "durable", False) else "memory",
        }

    async def write(self, outputs, context, idempotency_key):
        from entity_extract.materialization import plan_identity
        from entity_extract.models import ExtractionResult
        from entity_extract.writing import arecover_write

        await _authorize(context, "stage", self.id)
        scope, checksum = _scope(context, idempotency_key), digest(outputs)
        values = [
            v
            for v in outputs.values()
            if isinstance(v, ExtractionResult)
            or isinstance(v, dict)
            and {"entities", "assertions", "document", "provenance", "coverage"} <= set(v)
        ]
        if len(values) != 1:
            raise ValueError("Graph staging requires exactly one selected extraction output")
        result = (
            values[0]
            if isinstance(values[0], ExtractionResult)
            else ExtractionResult.model_validate(values[0])
        )
        async with self._lock:
            existing = self.bindings.get(scope)
            if existing and existing["output_digest"] != checksum:
                raise ValueError("Idempotency key was used with different outputs")
            if existing and existing.get("receipt"):
                return copy.deepcopy(existing["receipt"])
            binding = existing or {
                "plan_id": plan_identity(context.tenant_id, self.namespace, result),
                "output_digest": checksum,
            }
            self.bindings[scope] = binding
            options = self._options(context, idempotency_key)
            # A previous call may have failed after persisting a protected plan.
            store = self.plan_store or getattr(self.client, "write_plan_store", None)
            if store is None:
                from entity_extract.materialization import default_store

                store = default_store(self.client, context.tenant_id)
            plan = await asyncio.to_thread(store.get, binding["plan_id"])
            if plan is None:
                observed = await self.client.awrite(result, namespace=self.namespace, **options)
            else:
                observed = await arecover_write(
                    self.client, binding["plan_id"], namespace=self.namespace, **options
                )
            receipt = self._receipt(binding, observed.receipts)
            binding["receipt"] = receipt
            return copy.deepcopy(receipt)

    async def reconcile(self, context, idempotency_key):
        from entity_extract.writing import areconcile_write

        await _authorize(context, "stage_reconcile", self.id)
        binding = self.bindings.get(_scope(context, idempotency_key))
        if binding is None:
            return None
        async with self._lock:
            store = self.plan_store or getattr(self.client, "write_plan_store", None)
            if store is None:
                from entity_extract.materialization import default_store

                store = default_store(self.client, context.tenant_id)
            if await asyncio.to_thread(store.get, binding["plan_id"]) is None:
                return None
            observed = await areconcile_write(
                self.client, binding["plan_id"], **self._options(context, idempotency_key)
            )
            if observed.unobserved_operation_ids or observed.abandonment is not None:
                return None
            return self._receipt(binding, observed.receipts)
