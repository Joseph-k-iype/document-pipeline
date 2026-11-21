"""Bounded traversal of a caller-owned provenance bundle; storage enforces host authority."""

from collections import deque

from chunk_embed.provenance import ProvenanceBundle


def trace_lineage(bundle, subject_id, *, direction="upstream", max_depth=8, max_nodes=1000):
    bundle = ProvenanceBundle.model_validate(bundle.model_dump())
    if (
        direction not in {"upstream", "downstream", "both"}
        or not 0 <= max_depth <= 32
        or not 1 <= max_nodes <= 10000
    ):
        raise ValueError("Invalid lineage traversal bounds")
    queue = deque([(subject_id, 0)])
    seen = {subject_id}
    edges = []
    truncated = False
    while queue:
        node, depth = queue.popleft()
        for edge in bundle.edges:
            other = None
            if direction in {"upstream", "both"} and edge.child_id == node:
                other = edge.parent_id
            elif direction in {"downstream", "both"} and edge.parent_id == node:
                other = edge.child_id
            if other is None:
                continue
            if other not in seen:
                if depth >= max_depth or len(seen) >= max_nodes:
                    truncated = True
                    continue
                seen.add(other)
                queue.append((other, depth + 1))
            if edge not in edges:
                edges.append(edge)
    return {
        "subject_id": subject_id,
        "direction": direction,
        "node_ids": sorted(seen),
        "records": [r.model_dump(mode="json") for r in bundle.records if r.id in seen],
        "edges": [e.model_dump() for e in edges],
        "truncated": truncated,
    }


def record_materialization(bundle, materialization, *, context=None, sink=None):
    """Attach a host-observed write receipt in a new run; perform no destination write."""
    from chunk_embed.audit import AuditSession
    from chunk_embed.client import child_context
    from chunk_embed.provenance import ArtifactVersion, OutputMaterialization

    materialization = OutputMaterialization.model_validate(materialization.model_dump())
    execution = context or child_context(bundle.context)
    if execution.tenant_id != bundle.context.tenant_id or materialization.tenant_id not in (
        None,
        execution.tenant_id,
    ):
        raise ValueError("Materialization crosses tenant scope")
    session = AuditSession(execution, sink=sink)
    session.import_provenance(bundle)
    known = {r.id for r in session.bundle.records if isinstance(r, ArtifactVersion)}
    if not set(materialization.artifact_ids) <= known:
        raise ValueError("Materialization refers to unknown artifact versions")
    session.record(materialization)
    for identity in materialization.artifact_ids:
        session.edge(identity, materialization.id, "materialized_as")
    session.event("materialization.observed", subject_id=materialization.id)
    return session.finish(output_ids=[materialization.id])
