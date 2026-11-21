"""Retryable live-store erasure with immediate durable serving denial.

Erasing current graph/index/blob versions is not proof of backup or object
version-history erasure. Those remain explicitly unverified, never complete.
"""

import uuid
from typing import Any

from ..errors import CapabilityUnavailableError, SecurityPolicyError, ValidationFailure
from ..identity import digest, identifier
from ..knowledge import MemoryRecord
from ..semantic import GraphMutation
from .artifacts import ArtifactRef
from .claims import ClaimHeartbeat, WorkClaim
from .graph_writer import GraphWriter
from .knowledge_projections import KnowledgeProjections
from .security import Principal


class MemoryPurge:
    def __init__(self, runtime):
        self.runtime = runtime

    def purge(self, memory_id, principal):
        runtime = self.runtime
        row = runtime._get("memory_tombstone", memory_id, principal)
        tombstone = row["payload"]
        if tombstone["owner_id"] != principal.actor_id:
            raise SecurityPolicyError("Memory purge denied")
        if tombstone.get("live_stores") == "complete":
            return tombstone
        remove = getattr(runtime.artifacts, "delete", None)
        if not callable(remove):
            raise CapabilityUnavailableError("Artifact adapter does not support physical erasure")
        with runtime.ledger.corpus_guard(principal.tenant_id, memory_id, exclusive=True):
            versions: list[dict[str, Any]] = []
            requests: list[dict[str, Any]] = []
            for kind, target in (("memory_version", versions), ("memory_request", requests)):
                scanned = 0
                for entry in runtime._iter_records(kind, principal):
                    scanned += 1
                    if scanned > 10000:
                        raise ValidationFailure("Memory purge scan exceeds its bounded partition")
                    if entry["payload"].get("memory_id") == memory_id:
                        target.append(entry)
            # Legacy or interrupted handoffs can have a head/capture but no
            # version locator. Erasure must cover every accepted capture.
            located = {entry["id"]: entry for entry in versions}
            head = runtime.ledger.get("memory_head", memory_id, tenant=principal.tenant_id)
            if head:
                located[head["payload"]["record_id"]] = {
                    "id": head["payload"]["record_id"],
                    "payload": head["payload"],
                }
            for request in requests:
                record_id = request["payload"].get("record_id")
                if record_id is None:
                    capture = MemoryRecord.model_validate_json(
                        runtime.artifacts.get(
                            ArtifactRef.model_validate(request["payload"]["artifact"])
                        )
                    )
                    if capture.owner_id != principal.actor_id or capture.id != memory_id:
                        raise SecurityPolicyError("Memory purge capture ownership changed")
                    record_id = capture.record_id
                    # Future retries must not need a capture that this same
                    # operation is about to erase from object storage.
                    runtime._save(
                        "memory_request",
                        request["id"],
                        {
                            **request["payload"],
                            "record_id": record_id,
                            "owner_id": capture.owner_id,
                            "workspace_id": capture.workspace_id,
                        },
                        principal,
                        expected_revision=request["revision"],
                    )
                if record_id in located:
                    continue
                ref = runtime.ledger.get("knowledge_ref", record_id, tenant=principal.tenant_id)
                if ref:
                    located[record_id] = {"id": record_id, "payload": ref["payload"]}
                else:
                    graph = runtime.knowledge._graph(principal, family="memory")
                    present = graph.records_by_ids([record_id])
                    if present:
                        operation_id = identifier(
                            "knowledge-operation", graph.name, record_id, digest(present[0])
                        )
                        located[record_id] = {
                            "id": record_id,
                            "payload": {"graph": graph.name, "operation_id": operation_id},
                        }
            versions = list(located.values())
            ids = sorted(v["id"] for v in versions)
            workspace = tombstone.get("workspace_id")
            if workspace is None:
                workspaces = {r["payload"].get("workspace_id") for r in requests}
                workspaces.discard(None)
                if len(workspaces) == 1:
                    workspace = next(iter(workspaces))
            KnowledgeProjections(runtime).purge_memory(ids, principal, workspace_id=workspace)
            grouped: dict[str, list[dict[str, Any]]] = {}
            for version in versions:
                grouped.setdefault(version["payload"]["graph"], []).append(version)
            for name, values in grouped.items():
                graph = runtime._graph(name)
                with runtime.ledger.corpus_guard(principal.tenant_id, name, exclusive=True):
                    size = min(200, getattr(graph, "maximum_scoped_updates_per_operation", 200))
                    for offset in range(0, len(values), size):
                        batch = values[offset : offset + size]
                        op_id = identifier(
                            "memory-erasure", memory_id, name, [v["id"] for v in batch]
                        )
                        intent = runtime.ledger.get(
                            "graph_intent", op_id, tenant=principal.tenant_id
                        )
                        if intent:
                            operation = GraphMutation.model_validate_json(
                                runtime.artifacts.get(
                                    ArtifactRef.model_validate(intent["payload"]["operation"])
                                )
                            )
                        else:
                            present = graph.records_by_ids([v["id"] for v in batch])
                            if not present:
                                continue
                            operation = GraphMutation(
                                operation_id=op_id,
                                expected_revision=graph.head()["revision"],
                                purge_record_ids=sorted(v["id"] for v in present),
                            )
                        GraphWriter(
                            runtime.ledger,
                            runtime.artifacts,
                            graph,
                            principal.tenant_id,
                            claim=getattr(runtime._execution, "claim", None),
                            admission=lambda: self._admit(memory_id, principal),
                        ).apply(operation, actor=principal.actor_id)
            # A mirror is semantic deletion history, never an excuse to delay denial.
            runtime.knowledge._put(
                {
                    "id": identifier("memory-tombstone", memory_id),
                    "memory_id": memory_id,
                    "owner_id": principal.actor_id,
                    "state": "deleted",
                },
                "memory_tombstone",
                principal,
                family="memory",
                workspace_id=workspace,
            )
            artifacts = [entry["payload"]["artifact"] for entry in requests]
            for version in versions:
                intent = runtime.ledger.get(
                    "graph_intent", version["payload"]["operation_id"], tenant=principal.tenant_id
                )
                if intent:
                    artifacts.append(intent["payload"]["operation"])
            for artifact in artifacts:
                self._admit(memory_id, principal)
                remove(ArtifactRef.model_validate(artifact))
            updated = {
                **tombstone,
                "live_stores": "complete",
                "backups": "unverified",
                "object_history": "unverified",
                "purge_state": "pending",
            }
            runtime._save(
                "memory_tombstone",
                memory_id,
                updated,
                principal,
                expected_revision=row["revision"],
                parents=ids,
            )
            return updated

    def _admit(self, memory_id, principal):
        self.runtime._check_execution()
        row = self.runtime.ledger.get("memory_tombstone", memory_id, tenant=principal.tenant_id)
        if not row or row["payload"]["owner_id"] != principal.actor_id:
            raise SecurityPolicyError("Memory erasure has no current deletion control")

    def run_pending(self):
        runtime, results = self.runtime, []
        owner = "memory-purge-" + uuid.uuid4().hex
        for row in runtime.ledger.claim(
            owner, kind=runtime.memory_purge_queue, limit=2, lease_seconds=60
        ):
            work = WorkClaim.from_row(row)
            with ClaimHeartbeat(runtime.ledger, work) as heartbeat:
                runtime._execution.claim, runtime._execution.heartbeat = work, heartbeat
                try:
                    principal = Principal.model_validate(row["payload"]["principal"])
                    result = self.purge(row["payload"]["memory_id"], principal)
                    runtime.ledger.commit_claim(work, records=[], terminal_state="complete")
                    results.append(result)
                except Exception:
                    runtime.ledger.retry(work.id, work.owner, work.fence, delay=10)
                finally:
                    runtime._execution.claim = runtime._execution.heartbeat = None
        return results
