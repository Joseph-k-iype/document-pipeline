"""Explicit candidate materialization, receipts, and linked metadata executions."""

import asyncio
from dataclasses import dataclass
from typing import Any

from chunk_embed.audit import AuditSession
from chunk_embed.contracts import Contract
from chunk_embed.provenance import ExecutionContext

from .errors import (
    CapabilityUnavailableError,
    ConflictError,
    SecurityPolicyError,
    ValidationFailure,
)
from .identity import digest, identifier
from .metadata import (
    GraphEdge,
    GraphNode,
    KGDelta,
    KGRun,
    MetadataBundle,
    StageOutcome,
)
from .metadata import (
    LegacyRunIssue as RunIssue,
)
from .metadata import (
    LegacyStoreKeyMap as StoreKeyMap,
)
from .models import ExtractionResult
from .semantic import AssertionRecord, EntityRecord, GraphMutation


class BatchManifest(Contract):
    id: str
    graph_id: str
    result_id: str
    result_digest: str
    baseline_revision: int
    operation_ids: tuple[str, ...]
    atomic_batch_limit: int
    mutations: tuple[GraphMutation, ...] = ()
    mutation_digests: tuple[str, ...] = ()


@dataclass(frozen=True)
class WriteResult:
    receipts: tuple[dict, ...]
    metadata: MetadataBundle
    provenance: object
    manifest: BatchManifest


async def write_result(
    client,
    result,
    *,
    graph=None,
    context=None,
    policy=None,
    expected_revision=None,
    approval_refs=(),
    allow_partial=False,
):
    result = ExtractionResult.model_validate(result.model_dump())
    validate_grounding(result)
    if result.state != "complete" and not (allow_partial and result.state == "partial"):
        raise ValidationFailure("Incomplete extraction cannot be materialized")
    graph = graph or client.graph
    if graph is None:
        raise CapabilityUnavailableError(
            "Configure a graph endpoint and namespace explicitly; default backend is FalkorDB"
        )
    context = context or ExecutionContext(
        tenant_id=result.provenance.context.tenant_id,
        actor_id=result.provenance.context.actor_id,
        parent_run_id=result.provenance.context.run_id,
    )
    if context.run_id == result.provenance.context.run_id:
        raise ConflictError("Graph materialization needs an independent execution")
    if context.tenant_id != result.provenance.context.tenant_id:
        raise SecurityPolicyError("Graph write crosses tenant scope")
    policy = policy or client.policy

    def admit():
        if policy.requires_graph_approval and (
            not approval_refs
            or policy.approval_authorizer is None
            or policy.approval_authorizer(
                context=context, result=result, approval_refs=approval_refs
            )
            is not True
        ):
            raise SecurityPolicyError("Current policy requires valid target-bound approval")
        if (
            policy.authorizer
            and policy.authorizer(phase="graph_write", context=context, inputs=result) is not True
        ):
            raise SecurityPolicyError("Current graph admission denied")

    session = AuditSession(context, sink=client.sink)
    session.import_provenance(result.provenance)
    records: list[Any] = []
    receipts = []
    try:
        admit()
        if any(a.state != "candidate" for a in result.assertions):
            raise ValidationFailure("Extraction writes must retain candidate state")
        limit = getattr(graph, "maximum_assertions_per_operation", None)
        if not isinstance(limit, int) or limit < 1:
            raise CapabilityUnavailableError("Graph adapter must declare atomic batch limit")
        head = await asyncio.to_thread(graph.head)
        first_marker = await asyncio.to_thread(
            graph.marker, identifier("materialize", graph.name, result.id, 0)
        )
        baseline = (
            (first_marker["revision"] - 1 if first_marker else head["revision"])
            if expected_revision is None
            else expected_revision
        )
        batches = [
            result.assertions[i : i + limit] for i in range(0, len(result.assertions), limit)
        ] or ([()] if result.entities else [])
        # Entities are checkpointed with only the endpoints needed by each bounded batch.
        entity_batches = [result.entities[i : i + 200] for i in range(0, len(result.entities), 200)]
        if len(entity_batches) > 1:
            batches = [*([()] * len(entity_batches)), *(batches if result.assertions else [])]
        mutations = []
        for index, assertions in enumerate(batches):
            endpoints = {v for a in assertions for v in (a.subject_id, a.object_id) if v}
            if len(entity_batches) > 1 and index < len(entity_batches):
                entities = list(entity_batches[index])
            elif len(entity_batches) <= 1:
                entities = list(result.entities)
            else:
                entities = [e for e in result.entities if e.id in endpoints]
            mutations.append(
                GraphMutation(
                    operation_id=identifier("materialize", graph.name, result.id, index),
                    expected_revision=baseline + index,
                    approval_refs=list(approval_refs),
                    entities=entities,
                    assertions=list(assertions),
                )
            )
        manifest = BatchManifest(
            id=identifier(
                "batch-manifest", graph.name, result.id, baseline, [digest(m) for m in mutations]
            ),
            graph_id=graph.name,
            result_id=result.id,
            result_digest=digest(result),
            baseline_revision=baseline,
            operation_ids=tuple(m.operation_id for m in mutations),
            atomic_batch_limit=limit,
            mutations=tuple(mutations),
            mutation_digests=tuple(digest(m) for m in mutations),
        )
        for index, mutation in enumerate(mutations):
            admit()
            operation_id = mutation.operation_id
            old = await asyncio.to_thread(graph.marker, operation_id)
            revision = mutation.expected_revision
            entities, assertions = mutation.entities, mutation.assertions
            if old and old["revision"] != revision + 1:
                raise ConflictError("Graph receipt is outside the pinned batch manifest")
            checksum = digest(mutation)
            if old and old["checksum"] != checksum:
                raise ConflictError("Graph receipt has a conflicting immutable mutation")
            delta_id = identifier("delta", context.run_id, index)
            proposed = KGDelta(
                id=delta_id,
                logical_id=identifier("delta-execution", context.run_id, operation_id),
                graph_id=graph.name,
                baseline_revision=revision,
                result_digest=digest(result),
                mutation_digest=checksum,
                affected_ids=tuple([e.id for e in entities] + [a.id for a in assertions]),
                state="proposed",
                change_ref=manifest.id,
                approval_refs=tuple(approval_refs),
                policy_refs=(policy.policy_revision,),
                tenant_id=context.tenant_id,
                run_id=context.run_id,
                operation_id=context.operation_id,
            )
            session.event(
                "graph.intent",
                subject_id=delta_id,
                details={"checksum": checksum, "batch_index": index},
            )
            session.checkpoint()
            if client.metadata_store:
                client.metadata_store.put(proposed, expected_revision=0)
            try:
                receipt = old or await asyncio.to_thread(graph.apply, mutation)
                admit()
                if receipt["checksum"] != checksum:
                    raise ConflictError("Graph receipt differs from mutation")
            except BaseException:
                uncertain = proposed.model_copy(
                    update={
                        "id": delta_id + ":unknown",
                        "revision": 2,
                        "previous_id": delta_id,
                        "state": "unknown",
                    }
                )
                records.extend([proposed, uncertain])
                if client.metadata_store:
                    client.metadata_store.put(uncertain, expected_revision=1)
                raise
            receipts.append(receipt)
            applied = proposed.model_copy(
                update={
                    "id": delta_id + ":applied",
                    "revision": 2,
                    "previous_id": delta_id,
                    "state": "applied",
                    "receipt_ref": operation_id,
                }
            )
            records.extend([proposed, applied])
            materialized_records: list[EntityRecord | AssertionRecord] = [*entities, *assertions]
            for record in materialized_records:
                projection = dict(
                    id=identifier("observed-graph-record", context.run_id, operation_id, record.id),
                    tenant_id=context.tenant_id,
                    run_id=context.run_id,
                    operation_id=context.operation_id,
                    parent_id=result.id,
                    graph_revision=receipt["revision"],
                    state="materialized",
                )
                if isinstance(record, AssertionRecord):
                    records.append(
                        GraphEdge(
                            **projection,
                            edge_id=record.id,
                            subject_id=record.subject_id,
                            object_id=record.object_id,
                            predicate_uri=record.predicate_uri,
                            assertion_ref=record.id,
                            evidence_refs=tuple(record.evidence_refs),
                            qualifiers_digest=digest(record.qualifiers),
                        )
                    )
                else:
                    records.append(
                        GraphNode(
                            **projection,
                            node_id=record.id,
                            class_uris=(record.kind,),
                            source_ids=(result.document.document_id,),
                            evidence_refs=tuple(
                                sorted(
                                    {
                                        ref
                                        for m in result.mentions
                                        if m.entity_id == record.id
                                        for span in m.evidence
                                        for ref in span.evidence_refs
                                    }
                                )
                            ),
                        )
                    )
                records.append(
                    StoreKeyMap(
                        id=identifier("store-map", context.run_id, operation_id, record.id),
                        object_id=record.id,
                        object_version=digest(record),
                        store_ref=graph.name,
                        namespace=graph.name,
                        key_ref=record.id,
                        storage_version=str(receipt["revision"]),
                        store_durable=bool(getattr(graph, "durable", False)),
                        receipt_ref=operation_id,
                        tenant_id=context.tenant_id,
                        parent_id=result.id,
                        run_id=context.run_id,
                    )
                )
        records.append(
            KGRun(
                strategy="materialize",
                plan_ref=manifest.id,
                state="complete",
                input_ids=(result.id,),
                output_ids=tuple(r["operation_id"] for r in receipts),
                receipt_refs=tuple(r["operation_id"] for r in receipts),
                tenant_id=context.tenant_id,
                run_id=context.run_id,
                operation_id=context.operation_id,
                parent_id=result.id,
            )
        )
        metadata = MetadataBundle(records=tuple(records))
        client._persist(metadata, context)
        session.event(
            "graph.materialized", subject_id=result.id, details={"batches": len(receipts)}
        )
        return WriteResult(
            tuple(receipts),
            metadata,
            session.finish(output_ids=[r["operation_id"] for r in receipts]),
            manifest,
        )
    except BaseException as exc:
        session.fail(exc)
        issue = RunIssue(
            code=getattr(exc, "code", "graph_write_failed"),
            stage="materialize",
            tenant_id=context.tenant_id,
            run_id=context.run_id,
            operation_id=context.operation_id,
            parent_id=result.id,
            affected_refs=(result.id,),
            retryable=bool(getattr(exc, "retryable", isinstance(exc, OSError))),
        )
        records.append(issue)
        if not any(isinstance(r, KGRun) for r in records):
            records.append(
                KGRun(
                    strategy="materialize",
                    state="failed",
                    input_ids=(result.id,),
                    issue_refs=(issue.id,),
                    receipt_refs=tuple(r["operation_id"] for r in receipts),
                    stopping_reason=issue.code,
                    stage_outcomes=(
                        StageOutcome(
                            stage="materialize",
                            state="unknown"
                            if any(isinstance(r, KGDelta) and r.state == "unknown" for r in records)
                            else "failed",
                        ),
                    ),
                    tenant_id=context.tenant_id,
                    run_id=context.run_id,
                    operation_id=context.operation_id,
                    parent_id=result.id,
                )
            )
        exc.provenance = session.bundle  # type: ignore[attr-defined]
        exc.receipts = tuple(receipts)  # type: ignore[attr-defined]
        exc.metadata = MetadataBundle(records=tuple(records))  # type: ignore[attr-defined]
        raise


def validate_grounding(result):
    """Recheck deserialized results at the persistence trust boundary."""
    blocks = {b.block_id: b for b in result.document.blocks}

    def span(s):
        b = blocks.get(s.block_id)
        if (
            b is None
            or b.text[s.start : s.end] != s.quote
            or set(s.evidence_refs) != set(b.evidence_refs)
        ):
            raise ValidationFailure("Graph evidence differs from original source")

    entities = {e.id: e for e in result.entities}
    linked = set()
    for m in result.mentions:
        for v in m.evidence:
            span(v)
        if not any(m.label in v.quote for v in m.evidence):
            raise ValidationFailure("Entity surface is absent from original evidence")
        mid = identifier("mention", result.document.generation_id, m.label, m.class_uri, m.evidence)
        eid = identifier("entity-v1", result.document.generation_id, mid)
        e = entities.get(eid)
        if (
            m.mention_id != mid
            or m.entity_id != eid
            or e is None
            or e.label != m.label
            or e.kind != m.class_uri
        ):
            raise ValidationFailure("Graph entity identity differs from mention")
        linked.add(eid)
    if linked != set(entities):
        raise ValidationFailure("Graph entity lacks original mention")
    supports = {v.assertion_id: v.spans for v in result.evidence}
    if set(supports) != {a.id for a in result.assertions}:
        raise ValidationFailure("Graph assertions require exact evidence mappings")
    for a in result.assertions:
        spans = supports[a.id]
        if (
            not spans
            or a.subject_id not in entities
            or a.object_id is not None
            and a.object_id not in entities
        ):
            raise ValidationFailure("Graph assertion has missing support or endpoint")
        for v in spans:
            span(v)
        joined = " ".join(v.quote for v in spans)
        if a.literal is not None and a.literal not in joined:
            raise ValidationFailure("Literal is absent from original evidence")
        q = a.qualifiers
        if q:
            copied = [
                *q.conditions,
                *([q.attribution] if q.attribution else []),
                *(v for amount in q.quantities for v in (amount.value, amount.unit) if v),
            ]
            if any(text not in joined for text in copied):
                raise ValidationFailure("Qualifier is absent from original evidence")
        if a.validity:
            for interval in (a.validity.valid_time, a.validity.recorded_time):
                if interval:
                    for instant in (interval.start, interval.end):
                        if instant is not None and (
                            instant.isoformat() not in joined
                            and instant.isoformat().replace("+00:00", "Z") not in joined
                        ):
                            raise ValidationFailure(
                                "Temporal qualification is absent from original evidence"
                            )
        refs = sorted({r for v in spans for r in v.evidence_refs})
        if (
            a.validity
            and a.validity.source_times
            and any(
                t.value not in joined or set(t.evidence_refs) - set(refs)
                for t in a.validity.source_times
            )
        ):
            raise ValidationFailure("Source time is absent from original evidence")
        if q and (
            set(q.supporting_refs) - set(refs)
            or any(set(v.supporting_refs) - set(refs) for v in q.quantities)
        ):
            raise ValidationFailure("Qualifier invents evidence references")
        expected = identifier(
            "assertion-v1",
            result.document.generation_id,
            a.subject_id,
            a.predicate_uri,
            a.object_id,
            a.literal,
            a.datatype,
            a.language,
            spans,
            a.qualifiers,
            a.validity,
        )
        if (
            expected != a.id
            or list(a.evidence_refs) != refs
            or a.document_ids != [result.document.document_id]
        ):
            raise ValidationFailure("Graph assertion identity differs from source binding")
    expected_result = identifier(
        "extraction",
        result.fingerprint,
        list(result.entities),
        list(result.assertions),
        list(result.evidence),
    )
    if result.id != expected_result:
        raise ValidationFailure("Extraction identity differs from candidate contents")
