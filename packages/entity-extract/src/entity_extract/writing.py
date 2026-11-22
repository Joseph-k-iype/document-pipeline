"""Explicit candidate materialization with protected plans and receipt recovery."""

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from chunk_embed.audit import AuditSession
from chunk_embed.provenance import ExecutionContext

from .errors import (
    CapabilityUnavailableError,
    ConflictError,
    SecurityPolicyError,
    ValidationFailure,
)
from .identity import digest, identifier
from .materialization import (
    BatchManifest,
    MemoryNamespaceCoordinator,
    PlanAbandonment,
    PlanReconciliation,
    WritePlan,
    acquire_namespace,
    default_store,
    plan_identity,
    release_namespace,
    validate_plan,
)
from .metadata import GraphEdge, GraphNode, KGDelta, KGRun, MetadataBundle, StageOutcome
from .metadata import LegacyRunIssue as RunIssue
from .metadata import LegacyStoreKeyMap as StoreKeyMap
from .models import ExtractionResult
from .semantic import AssertionRecord, GraphMutation


@dataclass(frozen=True)
class WriteResult:
    receipts: tuple[dict, ...]
    metadata: MetadataBundle
    provenance: object
    manifest: BatchManifest
    plan_id: str = ""
    plan_durable: bool = False
    coordination_durable: bool = False


def _namespace(graph):
    scope = f"{type(graph).__module__}.{type(graph).__qualname__}:{graph.name}"
    return scope if getattr(graph, "durable", False) else f"{scope}:process-{id(graph)}"


def _manifest(result, graph, baseline, limit, approval_refs):
    batches = [
        result.assertions[i : i + limit] for i in range(0, len(result.assertions), limit)
    ] or ([()] if result.entities else [])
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
    hashes = tuple(digest(m) for m in mutations)
    return BatchManifest(
        id=identifier(
            "batch-manifest-v2", graph.name, result.id, digest(result), baseline, list(hashes)
        ),
        graph_id=graph.name,
        result_id=result.id,
        result_digest=digest(result),
        baseline_revision=baseline,
        operation_ids=tuple(m.operation_id for m in mutations),
        atomic_batch_limit=limit,
        mutations=tuple(mutations),
        mutation_digests=hashes,
    )


def _receipt(receipt, mutation):
    if receipt is None:
        return None
    if (
        receipt.get("operation_id") != mutation.operation_id
        or receipt.get("revision") != mutation.expected_revision + 1
        or receipt.get("checksum") != digest(mutation)
    ):
        raise ConflictError("Graph receipt differs from the pinned mutation")
    return {key: receipt[key] for key in ("operation_id", "checksum", "revision")}


async def _persist(client, records):
    if client.metadata_store:
        accept = getattr(client.metadata_store, "put_bundle", None)
        if accept is None:
            raise CapabilityUnavailableError(
                "Graph metadata storage requires atomic bundle acceptance"
            )
        await asyncio.to_thread(accept, MetadataBundle(records=tuple(records)))


def _observations(result, graph, context, mutation, previous, receipt):
    applied = previous.model_copy(
        update={
            "id": previous.id + ":applied",
            "revision": previous.revision + 1,
            "previous_id": previous.id,
            "state": "applied",
            "created_at": datetime.now(UTC),
            "receipt_ref": mutation.operation_id,
        }
    )
    records: list[Any] = [applied]
    for record in [*mutation.entities, *mutation.assertions]:
        fields = dict(
            id=identifier(
                "observed-graph-record", context.run_id, mutation.operation_id, record.id
            ),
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
                    **fields,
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
            refs = sorted(
                {
                    ref
                    for m in result.mentions
                    if m.entity_id == record.id
                    for span in m.evidence
                    for ref in span.evidence_refs
                }
            )
            records.append(
                GraphNode(
                    **fields,
                    node_id=record.id,
                    class_uris=(record.kind,),
                    source_ids=(result.document.document_id,),
                    evidence_refs=tuple(refs),
                )
            )
        records.append(
            StoreKeyMap(
                id=identifier("store-map", context.run_id, mutation.operation_id, record.id),
                object_id=record.id,
                object_version=digest(record),
                store_ref=graph.name,
                namespace=graph.name,
                key_ref=record.id,
                storage_version=str(receipt["revision"]),
                store_durable=bool(getattr(graph, "durable", False)),
                receipt_ref=mutation.operation_id,
                tenant_id=context.tenant_id,
                parent_id=result.id,
                run_id=context.run_id,
            )
        )
    return records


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
    plan_store=None,
    coordinator=None,
    plan_id=None,
    namespace=None,
    require_durable_plan=False,
):
    graph = graph or client.graph
    if graph is None:
        raise CapabilityUnavailableError(
            "Configure a graph endpoint and namespace explicitly; default backend is FalkorDB"
        )
    policy = policy or client.policy
    context = context or (
        ExecutionContext(
            tenant_id=result.provenance.context.tenant_id,
            actor_id=result.provenance.context.actor_id,
            parent_run_id=result.provenance.context.run_id,
        )
        if result is not None
        else None
    )
    if context is None:
        raise SecurityPolicyError("Plan recovery requires an explicit current execution context")
    store = (
        plan_store
        or getattr(client, "write_plan_store", None)
        or default_store(client, context.tenant_id)
    )
    if store.tenant_id != context.tenant_id:
        raise SecurityPolicyError("Write-plan storage crosses tenant scope")
    if require_durable_plan and not store.durable:
        raise CapabilityUnavailableError("Durable write-plan storage is required")
    coordinator = coordinator or getattr(client, "write_coordinator", None)
    coordinator = coordinator or (
        store.coordinator()
        if hasattr(store, "coordinator")
        else MemoryNamespaceCoordinator(tenant_id=context.tenant_id)
    )
    if getattr(coordinator, "tenant_id", context.tenant_id) != context.tenant_id:
        raise SecurityPolicyError("Namespace coordination crosses tenant scope")

    def check(phase, inputs):
        if (
            policy.authorizer
            and policy.authorizer(phase=phase, context=context, inputs=inputs) is not True
        ):
            raise SecurityPolicyError("Current graph admission denied")

    await asyncio.to_thread(check, "graph_plan_read", {"plan_id": plan_id})
    loaded = await asyncio.to_thread(store.get, plan_id) if plan_id else None
    if plan_id and loaded is None:
        raise ValidationFailure("Materialization plan was not found")
    if result is None:
        if loaded is None:
            raise ValidationFailure("Recovery requires a persisted write plan")
        result = loaded.result
    result = ExtractionResult.model_validate(result.model_dump(mode="json"))
    validate_grounding(result)
    if result.state != "complete" and not (allow_partial and result.state == "partial"):
        raise ValidationFailure("Incomplete extraction cannot be materialized")
    if context.run_id == result.provenance.context.run_id:
        raise ConflictError("Graph materialization needs an independent execution")
    if context.tenant_id != result.provenance.context.tenant_id:
        raise SecurityPolicyError("Graph write crosses tenant scope")
    if any(a.state != "candidate" for a in result.assertions):
        raise ValidationFailure("Extraction writes must retain candidate state")
    namespace = namespace or _namespace(graph)
    expected_plan_id = plan_identity(context.tenant_id, namespace, result)
    if plan_id and plan_id != expected_plan_id:
        raise ConflictError("Materialization plan differs from the graph or result")
    plan_id = expected_plan_id
    if loaded is None:
        loaded = await asyncio.to_thread(store.get, plan_id)
    if await asyncio.to_thread(store.get_abandonment, plan_id) is not None:
        raise ConflictError("Materialization plan was abandoned")
    if loaded and loaded.manifest.result_digest != digest(result):
        raise ConflictError("Materialization plan differs from the exact extraction result")
    approval_refs = tuple(approval_refs or (loaded.approval_refs if loaded else ()))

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
        check("graph_write", result)

    session = AuditSession(context, sink=client.sink)
    session.import_provenance(result.provenance)
    records: list[Any] = []
    receipts: list[dict] = []
    lease: Any = None
    manifest: Any = loaded.manifest if loaded else None
    plan: Any = loaded
    plan_persisted = loaded is not None
    original_error = None
    try:
        await asyncio.to_thread(admit)
        limit = getattr(graph, "maximum_assertions_per_operation", None)
        if not isinstance(limit, int) or limit < 1:
            raise CapabilityUnavailableError("Graph adapter must declare atomic batch limit")
        lease = await acquire_namespace(coordinator, namespace)
        if await asyncio.to_thread(store.get_abandonment, plan_id) is not None:
            raise ConflictError("Materialization plan was abandoned")
        await asyncio.to_thread(admit)
        if lease.active_plan_id not in (None, plan_id):
            await asyncio.to_thread(check, "graph_plan_read", {"plan_id": lease.active_plan_id})
            pending = await asyncio.to_thread(store.get, lease.active_plan_id)
            if pending is None:
                raise ConflictError("Namespace has an unfinished materialization plan")
            markers = [
                await asyncio.to_thread(graph.marker, m.operation_id)
                for m in pending.manifest.mutations
            ]
            if any(
                _receipt(marker, mutation) is None
                for marker, mutation in zip(markers, pending.manifest.mutations, strict=True)
            ):
                raise ConflictError("Namespace has an unfinished materialization plan")
            await asyncio.to_thread(lease.complete)
        if loaded:
            plan = validate_plan(loaded)
            manifest = plan.manifest
            if (
                approval_refs != plan.approval_refs
                or expected_revision is not None
                and expected_revision != manifest.baseline_revision
            ):
                raise ConflictError("Recovery differs from the pinned plan bindings")
            if manifest != _manifest(
                result,
                graph,
                manifest.baseline_revision,
                manifest.atomic_batch_limit,
                approval_refs,
            ):
                raise ConflictError("Recovery mutation layout differs from the accepted plan")
        else:
            first = await asyncio.to_thread(
                graph.marker, identifier("materialize", graph.name, result.id, 0)
            )
            baseline = (
                (
                    first["revision"] - 1
                    if first
                    else (await asyncio.to_thread(graph.head))["revision"]
                )
                if expected_revision is None
                else expected_revision
            )
            manifest = _manifest(result, graph, baseline, limit, approval_refs)
            plan = WritePlan(
                id=plan_id,
                tenant_id=context.tenant_id,
                namespace=namespace,
                graph_id=graph.name,
                result=result,
                manifest=manifest,
                manifest_digest=digest(manifest),
                approval_refs=approval_refs,
                allow_partial=allow_partial,
            )
            accepted = await asyncio.to_thread(store.accept, plan)
            if accepted != plan:
                raise ConflictError("Write-plan acceptance returned a different immutable plan")
            plan = validate_plan(accepted)
            plan_persisted = True
            manifest = plan.manifest
        if any(len(m.assertions) > limit for m in manifest.mutations):
            raise CapabilityUnavailableError("Graph atomic limit is below the pinned plan batch")
        await asyncio.to_thread(lease.reserve, plan.id)
        for index, mutation in enumerate(manifest.mutations):
            await asyncio.to_thread(admit)
            old = _receipt(await asyncio.to_thread(graph.marker, mutation.operation_id), mutation)
            proposed = KGDelta(
                id=identifier("delta", context.run_id, index),
                logical_id=identifier("delta-execution", context.run_id, mutation.operation_id),
                graph_id=graph.name,
                baseline_revision=mutation.expected_revision,
                result_digest=manifest.result_digest,
                mutation_digest=digest(mutation),
                affected_ids=tuple(
                    [e.id for e in mutation.entities] + [a.id for a in mutation.assertions]
                ),
                state="proposed",
                change_ref=manifest.id,
                approval_refs=approval_refs,
                policy_refs=(policy.policy_revision,),
                tenant_id=context.tenant_id,
                run_id=context.run_id,
                operation_id=context.operation_id,
            )
            records.append(proposed)
            batch_records = [proposed]
            if old is not None:
                receipts.append(old)
                observations = _observations(result, graph, context, mutation, proposed, old)
                records.extend(observations)
                batch_records.extend(observations)
                session.event(
                    "graph.receipt_reused",
                    subject_id=proposed.id,
                    details={
                        "checksum": digest(mutation),
                        "batch_index": index,
                        "plan_id": plan.id,
                    },
                )
                await asyncio.to_thread(session.checkpoint)
                await _persist(client, batch_records)
                await asyncio.to_thread(admit)
                continue
            session.event(
                "graph.intent",
                subject_id=proposed.id,
                details={"checksum": digest(mutation), "batch_index": index, "plan_id": plan.id},
            )
            await asyncio.to_thread(session.checkpoint)
            await _persist(client, [proposed])
            await asyncio.to_thread(
                admit
            )  # Reauthorize after metadata/audit I/O and before dispatch.
            try:
                receipt = _receipt(await asyncio.to_thread(graph.apply, mutation), mutation)
                if receipt is None:
                    raise ValidationFailure("Graph apply returned no authoritative receipt")
            except BaseException:
                unknown = proposed.model_copy(
                    update={
                        "id": proposed.id + ":unknown",
                        "revision": 2,
                        "previous_id": proposed.id,
                        "state": "unknown",
                        "created_at": datetime.now(UTC),
                    }
                )
                records.append(unknown)
                batch_records.append(unknown)
                try:
                    observed = _receipt(
                        await asyncio.to_thread(graph.marker, mutation.operation_id), mutation
                    )
                    if observed:
                        receipts.append(observed)
                        observations = _observations(
                            result, graph, context, mutation, unknown, observed
                        )
                        records.extend(observations)
                        batch_records.extend(observations)
                except Exception:
                    pass
                try:
                    await _persist(client, batch_records)
                except Exception:
                    pass
                raise
            receipts.append(receipt)
            observations = _observations(result, graph, context, mutation, proposed, receipt)
            records.extend(observations)
            batch_records.extend(observations)
            # Permission loss cannot change an observed committed write to unknown.
            await asyncio.to_thread(admit)
            await _persist(client, batch_records)
        await asyncio.to_thread(lease.complete)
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
        await _persist(client, [records[-1]])
        await asyncio.to_thread(admit)
        session.event(
            "graph.materialized",
            subject_id=result.id,
            details={"batches": len(receipts), "plan_id": plan.id},
        )
        provenance = await asyncio.to_thread(
            session.finish, output_ids=[r["operation_id"] for r in receipts]
        )
        return WriteResult(
            tuple(receipts),
            MetadataBundle(records=tuple(records)),
            provenance,
            manifest,
            plan.id,
            bool(store.durable),
            bool(getattr(coordinator, "durable", False)),
        )
    except BaseException as exc:
        original_error = exc
        # Fully observed graph completion releases the reservation even when later
        # metadata/audit acceptance fails. Partial plans remain reserved to resume.
        if (
            lease is not None
            and lease.active_plan_id == plan_id
            and manifest is not None
            and len(receipts) == len(manifest.mutations)
        ):
            try:
                await asyncio.to_thread(lease.complete)
            except Exception:
                pass
        try:
            await asyncio.to_thread(session.fail, exc)
        except Exception:
            pass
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
        if not any(isinstance(record, KGRun) for record in records):
            records.append(
                KGRun(
                    strategy="materialize",
                    plan_ref=manifest.id if manifest else None,
                    state="failed",
                    input_ids=(result.id,),
                    issue_refs=(issue.id,),
                    receipt_refs=tuple(r["operation_id"] for r in receipts),
                    stopping_reason=issue.code,
                    stage_outcomes=(
                        StageOutcome(
                            stage="materialize",
                            state="complete"
                            if manifest is not None and len(receipts) == len(manifest.mutations)
                            else "unknown"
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
        try:
            await _persist(client, records)
        except Exception:
            pass
        for name, value in {
            "provenance": session.bundle,
            "receipts": tuple(receipts),
            "metadata": MetadataBundle(records=tuple(records)),
            "manifest": manifest,
            "plan_id": plan_id,
            "plan_durable": bool(store.durable and plan_persisted),
            "plan_persisted": plan_persisted,
            "plan_storage_state": "accepted"
            if plan_persisted
            else "unknown"
            if manifest is not None
            else "unaccepted",
        }.items():
            setattr(exc, name, value)
        raise
    finally:
        if lease is not None:
            try:
                await release_namespace(lease)
            except Exception:
                if original_error is None:
                    raise


async def arecover_write(client, plan_id, **kwargs):
    return await write_result(client, None, plan_id=plan_id, **kwargs)


def recover_write(client, plan_id, **kwargs):
    from .client import _sync

    return _sync(arecover_write(client, plan_id, **kwargs))


async def _plan_access(client, plan_id, *, graph, context, policy, plan_store, coordinator):
    if context is None:
        raise SecurityPolicyError("Plan lifecycle reads require an explicit current context")
    graph = graph or client.graph
    if graph is None:
        raise CapabilityUnavailableError("Configure the graph used by the write plan")
    policy = policy or client.policy
    if (
        policy.authorizer
        and await asyncio.to_thread(
            policy.authorizer, phase="graph_plan_read", context=context, inputs={"plan_id": plan_id}
        )
        is not True
    ):
        raise SecurityPolicyError("Current write-plan read denied")
    store = (
        plan_store
        or getattr(client, "write_plan_store", None)
        or default_store(client, context.tenant_id)
    )
    if store.tenant_id != context.tenant_id:
        raise SecurityPolicyError("Write-plan read crosses tenant scope")
    plan = await asyncio.to_thread(store.get, plan_id)
    if plan is None:
        raise ValidationFailure("Materialization plan was not found")
    if plan.graph_id != graph.name:
        raise ConflictError("Write plan belongs to another graph")
    coordinator = coordinator or getattr(client, "write_coordinator", None)
    coordinator = coordinator or (
        store.coordinator()
        if hasattr(store, "coordinator")
        else MemoryNamespaceCoordinator(tenant_id=context.tenant_id)
    )
    if getattr(coordinator, "tenant_id", context.tenant_id) != context.tenant_id:
        raise SecurityPolicyError("Namespace coordination crosses tenant scope")
    return graph, policy, store, plan, coordinator


async def _reconcile_plan(graph, plan, store):
    observed, unobserved = [], []
    for mutation in plan.manifest.mutations:
        marker = _receipt(await asyncio.to_thread(graph.marker, mutation.operation_id), mutation)
        if marker is None:
            unobserved.append(mutation.operation_id)
        else:
            observed.append(marker)
    return PlanReconciliation(
        plan_id=plan.id,
        manifest_digest=plan.manifest_digest,
        receipts=tuple(observed),
        unobserved_operation_ids=tuple(unobserved),
        abandonment=await asyncio.to_thread(store.get_abandonment, plan.id),
    )


async def areconcile_write(
    client, plan_id, *, graph=None, context=None, policy=None, plan_store=None, coordinator=None
):
    graph, policy, store, plan, coordinator = await _plan_access(
        client,
        plan_id,
        graph=graph,
        context=context,
        policy=policy,
        plan_store=plan_store,
        coordinator=coordinator,
    )
    lease = await acquire_namespace(coordinator, plan.namespace)
    try:
        return await _reconcile_plan(graph, plan, store)
    finally:
        await release_namespace(lease)


def reconcile_write(client, plan_id, **kwargs):
    from .client import _sync

    return _sync(areconcile_write(client, plan_id, **kwargs))


async def aabandon_write(
    client,
    plan_id,
    *,
    reason_code,
    graph=None,
    context=None,
    policy=None,
    plan_store=None,
    coordinator=None,
):
    graph, policy, store, plan, coordinator = await _plan_access(
        client,
        plan_id,
        graph=graph,
        context=context,
        policy=policy,
        plan_store=plan_store,
        coordinator=coordinator,
    )
    if context.run_id == plan.result.provenance.context.run_id:
        raise ConflictError("Plan abandonment needs an independent execution")
    lease = await acquire_namespace(coordinator, plan.namespace)
    session = AuditSession(context, sink=client.sink)
    try:
        reconciliation = await _reconcile_plan(graph, plan, store)
        if (
            policy.authorizer is None
            or await asyncio.to_thread(
                policy.authorizer,
                phase="graph_plan_abandon",
                context=context,
                inputs={
                    "plan_id": plan.id,
                    "manifest_digest": plan.manifest_digest,
                    "observed_receipts": reconciliation.receipts,
                    "unobserved_operation_ids": reconciliation.unobserved_operation_ids,
                },
            )
            is not True
        ):
            raise SecurityPolicyError(
                "Explicit current host authorization is required to abandon a plan"
            )
        decision = reconciliation.abandonment or PlanAbandonment(
            plan_id=plan.id,
            tenant_id=context.tenant_id,
            manifest_digest=plan.manifest_digest,
            actor_ref=context.actor_id,
            policy_revision=policy.policy_revision,
            run_id=context.run_id,
            reason_code=reason_code,
            observed_receipts=reconciliation.receipts,
            unobserved_operation_ids=reconciliation.unobserved_operation_ids,
        )
        decision = await asyncio.to_thread(store.record_abandonment, decision)
        if lease.active_plan_id == plan.id:
            await asyncio.to_thread(lease.complete)
        session.event(
            "graph.plan_abandoned",
            subject_id=plan.id,
            details={
                "manifest_digest": plan.manifest_digest,
                "observed_batches": len(reconciliation.receipts),
                "unobserved_batches": len(reconciliation.unobserved_operation_ids),
            },
        )
        await asyncio.to_thread(session.finish, output_ids=[plan.id])
        return decision
    except BaseException as exc:
        try:
            await asyncio.to_thread(session.fail, exc)
        except Exception:
            pass
        for name, value in (("plan_id", plan.id), ("manifest", plan.manifest)):
            setattr(exc, name, value)
        raise
    finally:
        await release_namespace(lease)


def abandon_write(client, plan_id, **kwargs):
    from .client import _sync

    return _sync(aabandon_write(client, plan_id, **kwargs))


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
        from .structured.validation import validate_structured_claim

        validate_structured_claim(a, spans, entities, result.document)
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
    if result.resolved_config.get("strategy") == "structured":
        from .structured.views import check_report

        check_report(result)
