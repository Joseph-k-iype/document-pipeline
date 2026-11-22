"""Workflow-level reference graph composing immutable upstream producer histories."""

from __future__ import annotations

from copy import deepcopy

from .contracts import digest, now


class ProvenanceGraph:
    def __init__(self, run_id, tenant_id, snapshot=None):
        self.run_id, self.tenant_id = run_id, tenant_id
        self.data = (
            deepcopy(snapshot)
            if snapshot
            else {
                "schema_version": "1.0",
                "run_id": run_id,
                "tenant_id": tenant_id,
                "records": [],
                "edges": [],
                "gaps": [],
                "completeness": "complete",
            }
        )

    @classmethod
    def _for_mutation(cls, run_id, tenant_id, snapshot):
        """Borrow only the isolated draft owned by a run-store mutation callback.

        Caller/read snapshots must use the copying constructor. Store callbacks
        already receive private JSON drafts and detach them again on commit.
        """
        graph = cls.__new__(cls)
        graph.run_id, graph.tenant_id, graph.data = run_id, tenant_id, snapshot
        return graph

    def record(self, id, record_type, **facts):
        value = {
            "id": id,
            "record_type": record_type,
            "run_id": self.run_id,
            "tenant_id": self.tenant_id,
            "occurred_at": now(),
            **facts,
        }
        old = next((r for r in self.data["records"] if r["id"] == id), None)
        if old:
            # Repeated imports cannot rewrite a producer's identity or metadata.
            if {k: v for k, v in old.items() if k != "occurred_at"} != {
                k: v for k, v in value.items() if k != "occurred_at"
            }:
                raise ValueError("Conflicting immutable provenance identity")
        else:
            self.data["records"].append(value)
        return id

    def edge(self, parent, child, relation):
        edge = {"parent_id": parent, "child_id": child, "relation": relation}
        if edge not in self.data["edges"]:
            self.data["edges"].append(edge)

    def gap(self, reason, *, unknown=False):
        if reason not in self.data["gaps"]:
            self.data["gaps"].append(reason)
        if not unknown or self.data["completeness"] == "partial":
            self.data["completeness"] = "partial"
        else:
            self.data["completeness"] = "unknown"

    def import_bundle(self, bundle, *, consumed_by, artifact_id):
        candidate = ProvenanceGraph(self.run_id, self.tenant_id, self.data)
        candidate._import_bundle(bundle, consumed_by=consumed_by, artifact_id=artifact_id)
        self.data = candidate.data

    def _import_bundle(self, bundle, *, consumed_by, artifact_id):
        context = bundle.get("context", {})
        if context.get("tenant_id") not in (None, self.tenant_id):
            raise PermissionError("Upstream provenance tenant mismatch")
        producer = context.get("run_id") or bundle.get("run_id")
        manifest_id = bundle.get("manifest_id") or digest(bundle)
        existing_manifest = next((r for r in self.data["records"] if r["id"] == manifest_id), None)
        if existing_manifest is None:
            self.record(
                manifest_id,
                "upstream_manifest",
                producer_run_id=producer,
                artifact_ref=artifact_id,
                completeness=bundle.get("completeness", "unknown"),
                producer_durability=bundle.get("durability", "returned_only"),
                content_digest=digest(bundle),
            )
        elif existing_manifest.get("content_digest") != digest(bundle):
            raise ValueError("Conflicting immutable upstream manifest")
        self.edge(manifest_id, consumed_by, "consumed_by")
        if bundle.get("completeness") != "complete":
            self.gap(f"upstream:{manifest_id}", unknown=bundle.get("completeness") != "partial")
        for record in bundle.get("records", ()):
            id = record.get("id")
            if not id:
                continue
            # Full SDK record remains in original artifact, avoiding payload expansion in metadata.
            existing = next((r for r in self.data["records"] if r["id"] == id), None)
            if existing is None:
                self.record(
                    id,
                    "sdk_reference",
                    producer_record_type=record.get("record_type"),
                    producer_run_id=record.get("run_id"),
                    artifact_ref=artifact_id,
                    content_digest=digest(record),
                )
            elif existing.get("record_type") != "sdk_reference" or existing.get(
                "content_digest"
            ) != digest(record):
                raise ValueError("Conflicting immutable SDK producer record")
            self.edge(id, manifest_id, "recorded_in")
        for edge in bundle.get("edges", ()):
            self.edge(edge["parent_id"], edge["child_id"], edge.get("relation", "derived_from"))
        for missing in bundle.get("missing_source_ids", ()):
            self.gap(f"missing_source:{missing}")

    def lineage(self, target, *, direction="upstream", max_depth=8, max_nodes=1000):
        if (
            direction not in {"upstream", "downstream", "both"}
            or not 0 <= max_depth <= 64
            or not 1 <= max_nodes <= 10000
        ):
            raise ValueError("Invalid lineage traversal bounds")
        records = {r["id"]: r for r in self.data["records"]}
        if target not in records:
            raise KeyError(target)
        visited, frontier = {target}, {target}
        truncated = False
        for _ in range(max_depth):
            neighbors = set()
            for edge in self.data["edges"]:
                if direction in {"upstream", "both"} and edge["child_id"] in frontier:
                    neighbors.add(edge["parent_id"])
                if direction in {"downstream", "both"} and edge["parent_id"] in frontier:
                    neighbors.add(edge["child_id"])
            neighbors -= visited
            if not neighbors:
                break
            available = max_nodes - len(visited)
            admitted = set(sorted(neighbors)[:available])
            truncated |= len(admitted) != len(neighbors)
            visited.update(admitted)
            frontier = admitted
        else:
            truncated |= bool(frontier)
        return {
            **{k: deepcopy(v) for k, v in self.data.items() if k not in {"records", "edges"}},
            "records": [deepcopy(records[id]) for id in sorted(visited) if id in records],
            "edges": [
                deepcopy(e)
                for e in self.data["edges"]
                if e["parent_id"] in visited and e["child_id"] in visited
            ],
            "truncated": truncated,
        }
