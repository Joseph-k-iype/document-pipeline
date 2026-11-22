"""Offline-first, deterministic-order metric orchestration."""

from __future__ import annotations

import asyncio
import inspect
import platform
import time
from typing import Any, Literal

from pydantic import JsonValue

from .base import content_id, digest, new_id, utc_now
from .context import MetricContext
from .contracts import EvaluationCase, MetricDefinition, MetricObservation
from .provenance import (
    AggregateRecord,
    EvaluationContext,
    EvaluationProvenance,
    ExecutionRecord,
    InputItem,
    InputManifest,
    IssueRecord,
    LineageEdge,
    MetricDefinitionRecord,
    MetricExecution,
    ObservationRecord,
    ProvenanceRecord,
    ReferenceManifest,
)
from .report import EvaluationReport, aggregate, threshold_result


class EvaluationCancelled(asyncio.CancelledError):
    def __init__(self, report):
        super().__init__("Evaluation cancelled")
        self.report = report


class EvaluationDenied(PermissionError):
    def __init__(self, report):
        super().__init__("Evaluation authorization denied")
        self.report = report


class KnowledgeEvaluator:
    def __init__(
        self,
        suite,
        *,
        authorize=None,
        source_resolver=None,
        monitor=None,
        audit=None,
        code_revision=None,
    ):
        self.suite = suite
        self.authorize, self.source_resolver, self.monitor = authorize, source_resolver, monitor
        self.audit = audit
        self.code_revision = code_revision

    def evaluate(self, cases, *, context=None):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.aevaluate(cases, context=context))
        raise RuntimeError("Use aevaluate() inside an active event loop")

    async def aevaluate(self, cases, *, context=None):
        cases = tuple(EvaluationCase.model_validate(c.model_dump()) for c in cases)
        if not cases or len({c.id for c in cases}) != len(cases):
            raise ValueError("Evaluation requires nonempty cases with unique IDs")
        producer_identities: dict[tuple[str, str, str | None], tuple[str, str | None]] = {}
        for case in cases:
            for upstream in case.snapshot.upstream_records:
                key = (upstream.namespace, upstream.original_id, upstream.revision)
                identity = (upstream.record_type, upstream.content_digest)
                if key in producer_identities and producer_identities[key] != identity:
                    raise ValueError("Conflicting immutable producer identity")
                producer_identities[key] = identity
        context = EvaluationContext.model_validate((context or EvaluationContext()).model_dump())
        for case in cases:
            for field in ("tenant_id", "workspace_id", "corpus_id"):
                scope = getattr(case.snapshot, field)
                if scope is not None and scope != getattr(context, field):
                    raise PermissionError("Snapshot crosses current evaluation scope")
        definitions = tuple(
            MetricDefinition.model_validate(m.definition.model_dump()) for m in self.suite.metrics
        )
        started, started_at = time.monotonic(), utc_now()
        await self._event("evaluation.started", context, "unknown", count=len(cases))
        execution_id = new_id()
        records: list[ProvenanceRecord] = []
        record: Any
        edges: list[LineageEdge] = []
        observations: list[ObservationRecord] = []
        artifacts: dict[str, JsonValue] = {}
        budget = {"judge_calls": 0}
        manifests: dict[str, InputManifest] = {}
        nodes: dict[str, dict[str, str]] = {}
        label_nodes: dict[str, dict[str, str]] = {}
        metric_records = {}
        for definition in definitions:
            record = MetricDefinitionRecord(
                context=context,
                logical_id=definition.id,
                revision=definition.revision,
                definition=definition,
                config_digest=digest(definition.config),
            )
            records.append(record)
            metric_records[definition.id] = record.id
        for case in cases:
            manifest = InputManifest(
                context=context,
                case_id=case.id,
                dataset_id=case.dataset_id,
                dataset_revision=case.dataset_revision,
                snapshot_id=case.snapshot.id,
                snapshot_revision=case.snapshot.revision,
                snapshot_digest=case.snapshot.fingerprint,
                producer=case.snapshot.producer,
                coverage=case.snapshot.coverage.model_dump(mode="json")
                if case.snapshot.coverage
                else None,
                ontology_digest=digest(case.snapshot.ontology) if case.snapshot.ontology else None,
                upstream_manifest_refs=case.snapshot.upstream_manifest_refs,
                missing_refs=case.snapshot.upstream_missing_refs,
            )
            records.append(manifest)
            manifests[case.id] = manifest
            nodes[case.id] = {}
            for kind, items in (
                ("source", case.snapshot.sources),
                ("entity", case.snapshot.entities),
                ("claim", case.snapshot.claims),
                ("evidence", case.snapshot.evidence),
            ):
                for item in items:
                    identifier = content_id("item", [manifest.id, item.id])
                    nodes[case.id][item.id] = identifier
                    record = InputItem.model_validate(
                        dict(
                            id=identifier,
                            context=context,
                            record_type=kind,
                            logical_id=item.id,
                            revision=getattr(item, "version", case.snapshot.revision),
                            case_id=case.id,
                            original_id=item.id,
                            content_digest=digest(item),
                            source_version=getattr(item, "version", None),
                            source_ref=getattr(item, "source_id", None),
                            start=getattr(item, "start", None),
                            end=getattr(item, "end", None),
                            artifact_ref=getattr(item, "artifact_ref", None),
                            content_sha256=__import__("hashlib")
                            .sha256(item.text.encode("utf-8"))
                            .hexdigest()
                            if kind == "source" and item.text is not None
                            else getattr(item, "content_sha256", None),
                        )
                    )
                    records.append(record)
                    edges.append(
                        LineageEdge(subject=manifest.id, relation="used", target=record.id)
                    )
            for item in (*case.snapshot.entities, *case.snapshot.claims, *case.snapshot.evidence):
                refs = list(getattr(item, "evidence_ids", ()))
                refs += [item.source_id] if hasattr(item, "source_id") else []
                refs += [item.subject_id] if hasattr(item, "subject_id") else []
                refs += [item.object_id] if getattr(item, "object_id", None) else []
                for ref in refs:
                    edges.append(
                        LineageEdge(
                            subject=nodes[case.id][item.id],
                            relation="derived_from",
                            target=nodes[case.id].get(
                                ref, content_id("unresolved", [manifest.id, ref])
                            ),
                        )
                    )
            for upstream in case.snapshot.upstream_records:
                identifier = content_id("upstream", [manifest.id, upstream.id])
                nodes[case.id][upstream.id] = identifier
                record = InputItem(
                    id=identifier,
                    context=context,
                    record_type="upstream",
                    case_id=case.id,
                    original_id=upstream.original_id,
                    logical_id=upstream.original_id,
                    revision=upstream.revision,
                    original_record_type=upstream.record_type,
                    original_namespace=upstream.namespace,
                    content_digest=upstream.content_digest,
                    origin=upstream.origin,
                )
                records.append(record)
            for ref in case.snapshot.upstream_manifest_refs:
                target = nodes[case.id].get(ref)
                if target is None:
                    record = InputItem(
                        context=context,
                        record_type="upstream",
                        case_id=case.id,
                        original_id=ref,
                        logical_id=ref,
                        origin="host_declared",
                    )
                    records.append(record)
                    target = record.id
                edges.append(
                    LineageEdge(subject=manifest.id, relation="derived_from", target=target)
                )
            for link in case.snapshot.upstream_links:
                edges.append(
                    LineageEdge(
                        subject=nodes[case.id].get(link.subject, link.subject),
                        relation="derived_from",
                        target=nodes[case.id].get(link.target, link.target),
                    )
                )
            for item in (*case.snapshot.sources, *case.snapshot.evidence):
                for ref in item.producer_refs:
                    edges.append(
                        LineageEdge(
                            subject=nodes[case.id][item.id],
                            relation="derived_from",
                            target=nodes[case.id].get(ref, ref),
                        )
                    )
            if case.reference:
                reference = case.reference
                record = ReferenceManifest(
                    context=context,
                    case_id=case.id,
                    label_id=reference.id,
                    label_revision=reference.revision,
                    label_digest=digest(reference),
                    exhaustive=reference.exhaustive,
                    scope_entity_ids=reference.scope_entity_ids,
                    scope_claim_ids=reference.scope_claim_ids,
                    reviewed_scope_ref=reference.reviewed_scope_ref,
                    alignment_revision=reference.alignment_revision,
                    annotation_schema=reference.annotation_schema,
                    review_status=reference.review_status,
                    review_refs=reference.review_refs,
                )
                records.append(record)
                edges.append(LineageEdge(subject=manifest.id, relation="used", target=record.id))
                label_nodes[case.id] = {}
                for label_kind, labels in (
                    ("reference_entity", reference.entities),
                    ("reference_claim", reference.claims),
                ):
                    for label in labels:
                        item = InputItem.model_validate(
                            dict(
                                record_type=label_kind,
                                context=context,
                                case_id=case.id,
                                original_id=label.id,
                                logical_id=label.id,
                                revision=reference.revision,
                                content_digest=digest(label),
                            )
                        )
                        records.append(item)
                        label_nodes[case.id][label.id] = item.id
                        edges.append(
                            LineageEdge(subject=record.id, relation="used", target=item.id)
                        )

        status: Literal["complete", "partial", "failed", "cancelled"] = "complete"
        stopping_reason = "completed"
        interrupted = None
        for case in cases:
            if interrupted:
                break
            for metric in self.suite.metrics:
                start, start_at = time.monotonic(), utc_now()
                metric_context = EvaluationContext(
                    **{
                        **context.model_dump(),
                        "operation_id": new_id(),
                        "attempt_id": new_id(),
                        "parent_operation_id": context.operation_id,
                    }
                )
                execution_ref = new_id()
                capability = MetricContext(
                    execution=metric_context,
                    case=case,
                    node_refs=nodes[case.id],
                    records=records,
                    edges=edges,
                    artifacts=artifacts,
                    authorize=self.authorize,
                    source_resolver=self.source_resolver,
                    suite=self.suite,
                    budget=budget,
                )
                capability.metric_execution_ref = execution_ref
                outcome: Literal["assessed", "unassessed", "failed", "cancelled"] = "assessed"
                reason = None
                result = []
                try:
                    if self.authorize is not None and self.authorize("evaluate", case) is not True:
                        raise PermissionError("Evaluation denied")
                    required = {
                        "labels": case.reference,
                        "ontology": case.snapshot.ontology,
                        "coverage": case.snapshot.coverage,
                        "sources": case.snapshot.sources,
                    }
                    missing_requirements = [
                        r for r in metric.definition.requirements if not required.get(r)
                    ]
                    if missing_requirements:
                        result = [
                            MetricObservation(
                                status="unassessed",
                                denominator=0,
                                reason_code="missing_" + missing_requirements[0],
                            )
                        ]
                    else:
                        async with asyncio.timeout(self.suite.metric_timeout_seconds):
                            raw = metric.evaluate(case, capability)
                            if inspect.isawaitable(raw):
                                raw = await raw
                            raw = raw if isinstance(raw, (tuple, list)) else [raw]
                            result = [
                                MetricObservation.model_validate(
                                    r.model_dump() if isinstance(r, MetricObservation) else r
                                )
                                for r in raw
                            ]
                            result = [
                                _numeric_observation(metric.definition, observation)
                                for observation in result
                            ]
                            if not result:
                                result = [
                                    MetricObservation(
                                        status="unassessed",
                                        denominator=0,
                                        reason_code="no_eligible_items",
                                    )
                                ]
                except (PermissionError, asyncio.CancelledError) as exc:
                    outcome = "cancelled" if isinstance(exc, asyncio.CancelledError) else "failed"
                    reason = "cancelled" if outcome == "cancelled" else "authorization_denied"
                    status = "cancelled" if outcome == "cancelled" else "failed"
                    stopping_reason = reason
                    interrupted = exc
                    result = [
                        *capability.completed_observations,
                        MetricObservation(status="failed", denominator=0, reason_code=reason),
                    ]
                except Exception as exc:
                    outcome, reason, status = "failed", "metric_failed", "partial"
                    if isinstance(exc, TimeoutError):
                        reason = "metric_timeout"
                    result = [
                        *capability.completed_observations,
                        MetricObservation(status="failed", denominator=0, reason_code=reason),
                    ]
                if outcome == "assessed":
                    outcome = (
                        "failed"
                        if any(r.status == "failed" for r in result)
                        else (
                            "unassessed"
                            if all(r.status == "unassessed" for r in result)
                            else "assessed"
                        )
                    )
                    if outcome != "assessed":
                        reason = next((r.reason_code for r in result if r.reason_code), None)
                if any(r.status != "assessed" for r in result) and status == "complete":
                    status = "partial"
                current = []
                for observation in result:
                    record = ObservationRecord(
                        context=metric_context,
                        case_id=case.id,
                        metric_id=metric.definition.id,
                        metric_execution_ref=execution_ref,
                        observation=observation,
                    )
                    records.append(record)
                    observations.append(record)
                    current.append(record.id)
                    edges.append(
                        LineageEdge(
                            subject=record.id, relation="generated_by", target=execution_ref
                        )
                    )
                    for ref in (*observation.subject_refs, *observation.evidence_refs):
                        edges.append(
                            LineageEdge(
                                subject=record.id,
                                relation="evaluates",
                                target=nodes[case.id].get(ref, ref),
                            )
                        )
                    for ref in (*observation.matched_label_refs, *observation.unmatched_label_refs):
                        edges.append(
                            LineageEdge(
                                subject=record.id,
                                relation="evaluates",
                                target=label_nodes.get(case.id, {}).get(ref, ref),
                            )
                        )
                if reason:
                    issue = IssueRecord(
                        context=metric_context, subject_ref=execution_ref, reason_code=reason
                    )
                    records.append(issue)
                    edges.append(
                        LineageEdge(subject=execution_ref, relation="used", target=issue.id)
                    )
                records.append(
                    MetricExecution(
                        id=execution_ref,
                        context=metric_context,
                        metric_ref=metric_records[metric.definition.id],
                        case_id=case.id,
                        input_refs=(
                            manifests[case.id].id,
                            *tuple(dict.fromkeys(capability.consumed_refs)),
                        ),
                        observation_refs=tuple(current),
                        judge_call_refs=tuple(capability.judge_call_refs),
                        started_at=start_at,
                        completed_at=utc_now(),
                        duration_seconds=time.monotonic() - start,
                        status=outcome,
                        reason_code=reason,
                        budget_consumption={"judge_calls": len(capability.judge_call_refs)},
                    )
                )
                for ref in (
                    manifests[case.id].id,
                    metric_records[metric.definition.id],
                    *capability.consumed_refs,
                    *capability.judge_call_refs,
                ):
                    edges.append(LineageEdge(subject=execution_ref, relation="used", target=ref))
                edges.append(
                    LineageEdge(subject=execution_ref, relation="generated_by", target=execution_id)
                )
                if interrupted:
                    break

        aggregates: list[AggregateRecord] = []
        for metric in self.suite.metrics:
            slices = (None, *sorted({s for c in cases for s in c.slices}))
            for slice_name in slices:
                eligible = {c.id for c in cases if slice_name is None or slice_name in c.slices}
                selected = [
                    o
                    for o in observations
                    if o.metric_id == metric.definition.id and o.case_id in eligible
                ]
                try:
                    async with asyncio.timeout(self.suite.metric_timeout_seconds):
                        record = await aggregate(
                            metric, selected, context=context, slice_name=slice_name
                        )
                except (Exception, asyncio.CancelledError) as exc:
                    status = "partial" if status == "complete" else status
                    if isinstance(exc, (asyncio.CancelledError, PermissionError)):
                        interrupted = exc
                        status = (
                            "cancelled" if isinstance(exc, asyncio.CancelledError) else "failed"
                        )
                        stopping_reason = (
                            "cancelled" if status == "cancelled" else "authorization_denied"
                        )
                    record = AggregateRecord(
                        context=context,
                        metric_id=metric.definition.id,
                        slice=slice_name,
                        failed=len(selected) or 1,
                        reducer_ref=metric.definition.reducer_revision
                        or metric.definition.aggregation,
                        contributing_refs=tuple(o.id for o in selected),
                    )
                    issue = IssueRecord(
                        context=context,
                        subject_ref=record.id,
                        reason_code=stopping_reason
                        if interrupted
                        else "reducer_timeout"
                        if isinstance(exc, TimeoutError)
                        else "reducer_failed",
                    )
                    records.append(issue)
                    edges.append(LineageEdge(subject=record.id, relation="used", target=issue.id))
                aggregates.append(record)
                records.append(record)
                edges.extend(
                    LineageEdge(subject=record.id, relation="derived_from", target=o.id)
                    for o in selected
                )
        threshold_results = tuple(
            threshold_result(
                t,
                next(
                    (a for a in aggregates if a.metric_id == t.metric_id and a.slice == t.slice),
                    None,
                ),
            )
            for t in self.suite.thresholds
        )
        execution = ExecutionRecord(
            id=execution_id,
            context=context,
            started_at=started_at,
            completed_at=utc_now(),
            duration_seconds=time.monotonic() - started,
            status=status,
            stopping_reason=stopping_reason,
            suite_digest=digest(self.suite.configuration),
            python_version=platform.python_version(),
            code_revision=self.code_revision,
            budgets=self.suite.configuration["budgets"],
        )
        known_ids = {execution_id, *(r.id for r in records)}
        missing = tuple(
            sorted(
                {r for c in cases for r in c.snapshot.upstream_missing_refs}
                | {e.target for e in edges if e.target not in known_ids}
            )
        )
        states = {c.snapshot.upstream_completeness for c in cases}
        if any(r.record_type == "upstream" and r.origin == "host_declared" for r in records):
            states.add("unknown")
        completeness: Literal["complete", "partial", "unknown"] = (
            "partial"
            if missing or "partial" in states
            else ("unknown" if "unknown" in states else "complete")
        )
        provenance = EvaluationProvenance(
            execution=execution,
            records=tuple(records),
            edges=tuple(dict.fromkeys(edges)),
            completeness=completeness,
            missing_refs=missing,
        )
        # Producer/snapshot identity may change across variants. Comparison identity pins
        # original sources, reviewed labels and scoring behavior, rather than predictions.
        comparison_inputs = [
            {
                "case": c.id,
                "dataset": [c.dataset_id, c.dataset_revision],
                "sources": [_comparison_source(source) for source in c.snapshot.sources],
                "reference": c.reference,
                "slices": c.slices,
                "ontology": c.snapshot.ontology,
            }
            for c in sorted(cases, key=lambda c: c.id)
        ]
        metric_names = {ref: name for name, ref in metric_records.items()}
        metric_attempts = {
            r.id: metric_names[r.metric_ref] for r in records if r.record_type == "metric_execution"
        }
        actual_judges = {
            digest(
                [
                    metric_attempts[r.metric_execution_ref],
                    r.provider,
                    r.model,
                    r.model_revision,
                    r.revision_status,
                ]
            ): [
                metric_attempts[r.metric_execution_ref],
                r.provider,
                r.model,
                r.model_revision,
                r.revision_status,
            ]
            for r in records
            if r.record_type == "judge_call" and r.outcome == "success"
        }
        report = EvaluationReport(
            run_id=context.run_id,
            status=status,
            input_digest=digest(cases),
            comparison_digest=digest(
                {
                    "cases": comparison_inputs,
                    "metrics": definitions,
                    "observed_judges": [actual_judges[k] for k in sorted(actual_judges)],
                }
            ),
            metric_definitions=definitions,
            cases=cases,
            observations=tuple(observations),
            aggregates=tuple(aggregates),
            threshold_results=threshold_results,
            provenance=provenance,
            artifacts=artifacts,
            usage=_usage(records)[0],
            usage_complete=_usage(records)[1],
        )
        await self._event(
            "evaluation.completed",
            context,
            "success"
            if status == "complete"
            else "cancelled"
            if status == "cancelled"
            else "failure",
            count=len(observations),
        )
        if interrupted is not None:
            if isinstance(interrupted, asyncio.CancelledError):
                raise EvaluationCancelled(report) from interrupted
            raise EvaluationDenied(report) from interrupted
        return report

    async def _event(self, name, context, outcome, *, count):
        from monitoring_audit import AuditContext, AuditRecord

        audit_context = AuditContext(
            tenant_id=context.tenant_id,
            actor_id=context.actor_ref,
            run_id=context.run_id,
            operation_id=context.operation_id,
            attempt_id=context.attempt_id,
            trace_id=context.trace_id,
            span_id=context.span_id,
            policy_revision=context.policy_ref,
            emitter="knowledge-eval",
        )
        if self.audit is not None:
            await self.audit.aappend(
                AuditRecord(
                    event_name=name,
                    action="evaluate",
                    outcome=outcome,
                    context=audit_context,
                    attributes={"count": count},
                )
            )
        if self.monitor is not None:
            self.monitor.emit(
                name, context=audit_context, attributes={"count": count, "outcome": outcome}
            )


def _usage(records):
    calls = [r for r in records if r.record_type == "judge_call"]
    totals: dict[str, float] = {}
    for call in calls:
        for name, value in call.usage.items():
            totals[name] = totals.get(name, 0) + value
    return totals, bool(calls) and all(c.usage_complete for c in calls)


def _numeric_observation(definition, observation):
    if observation.status != "assessed":
        return observation
    missing = observation.denominator == 0
    if definition.aggregation in {"mean", "sum"}:
        missing |= observation.value is None
    elif definition.aggregation == "ratio":
        missing |= observation.value is None and observation.numerator is None
    elif definition.aggregation in {"precision", "recall", "f1"}:
        missing |= not {"tp", "fp", "fn"}.issubset(observation.counts)
    if missing:
        return MetricObservation.model_validate(
            {
                **observation.model_dump(),
                "status": "unassessed",
                "value": None,
                "reason_code": "zero_denominator"
                if observation.denominator == 0
                else "missing_score",
            }
        )
    return observation


def _comparison_source(source):
    import hashlib

    checksum = (
        hashlib.sha256(source.text.encode("utf-8")).hexdigest()
        if source.text is not None
        else source.content_sha256
    )
    return {
        "id": source.id,
        "version": source.version,
        "content_sha256": checksum,
        "unresolved_artifact_ref": source.artifact_ref if checksum is None else None,
    }
