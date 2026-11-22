"""Optional knowledge-eval integration; legacy evaluation remains unchanged.

Install entity-extract[eval] and import this module explicitly. The neutral
evaluator never imports the extraction package.
"""

from __future__ import annotations

import hashlib
import inspect
import json
from dataclasses import dataclass
from typing import Any, Literal

from knowledge_eval import (
    Claim,
    Entity,
    EvidenceSpan,
    FunctionMetric,
    KnowledgeSnapshot,
    MetricDefinition,
    MetricObservation,
    ProcessingCoverage,
    SourceBlock,
)
from knowledge_eval.base import canonical, content_id, digest
from knowledge_eval.contracts import ProducerLink, ProducerRecord

from .evaluation import ScoredObservation
from .metadata import EvalRun, MetadataBundle, MetricResult
from .metadata import MetricDefinition as LegacyDefinition
from .models import ExtractionResult


def from_extraction(result: ExtractionResult) -> KnowledgeSnapshot:
    result = ExtractionResult.model_validate(result.model_dump())
    producer = result.provenance
    context = producer.context
    for record in (*producer.records, *result.metadata.records):
        for field in ("tenant_id", "workspace_id", "corpus_id"):
            value = getattr(record, field, None)
            if value is not None and value != getattr(context, field):
                raise PermissionError("Extraction evidence crosses producer scope")
    root = "producer:manifest:" + producer.manifest_id
    raw_records: dict[str, Any] = {}
    for record in (*producer.records, *result.metadata.records):
        value = record.model_dump(mode="json")
        if record.id in raw_records and raw_records[record.id] != value:
            raise ValueError("Conflicting immutable producer identity")
        raw_records[record.id] = value
    upstream_records = [
        ProducerRecord(
            id=root,
            original_id=producer.manifest_id,
            record_type="provenance_manifest",
            content_digest=digest(producer),
            origin="imported",
        )
    ]
    upstream_records.extend(
        ProducerRecord(
            id="producer:record:" + identifier,
            original_id=identifier,
            record_type=value["record_type"],
            revision=str(value.get("revision", "1")),
            content_digest=digest(value),
            origin="imported",
        )
        for identifier, value in raw_records.items()
    )
    links = [ProducerLink(subject=root, target=r.id) for r in upstream_records[1:]]
    links.extend(
        ProducerLink(
            subject="producer:record:" + edge.child_id, target="producer:record:" + edge.parent_id
        )
        for edge in (*producer.edges, *result.metadata.edges)
    )
    source_version = result.document.source.source_version_id
    sources = tuple(
        SourceBlock(
            id=b.block_id,
            version=source_version,
            text=b.text,
            content_sha256=hashlib.sha256(b.text.encode("utf-8")).hexdigest(),
            producer_refs=(root,),
        )
        for b in result.document.blocks
    )
    evidence = {}
    claim_evidence = {}
    entity_evidence: dict[str, list[str]] = {}

    def span_ref(span):
        identifier = content_id("extraction-evidence", span.model_dump())
        evidence[identifier] = EvidenceSpan(
            id=identifier,
            source_id=span.block_id,
            start=span.start,
            end=span.end,
            quote=span.quote,
            producer_refs=(
                root,
                *("producer:record:" + ref for ref in span.evidence_refs if ref in raw_records),
            ),
        )
        return identifier

    for grounding in result.evidence:
        claim_evidence[grounding.assertion_id] = tuple(span_ref(s) for s in grounding.spans)
    for mention in result.mentions:
        entity_evidence.setdefault(mention.entity_id, []).extend(
            span_ref(s) for s in mention.evidence
        )
    claims = []
    for assertion in result.assertions:
        qualifiers = assertion.qualifiers.model_dump(mode="json") if assertion.qualifiers else {}
        if assertion.validity is not None:
            qualifiers = {**qualifiers, "validity": assertion.validity.model_dump(mode="json")}
        claims.append(
            Claim(
                id=assertion.id,
                subject_id=assertion.subject_id,
                predicate=assertion.predicate_uri,
                object_id=assertion.object_id,
                literal=assertion.literal,
                datatype=assertion.datatype,
                language=assertion.language,
                qualifiers=qualifiers,
                evidence_ids=claim_evidence.get(assertion.id, ()),
            )
        )
    coverage = (
        ProcessingCoverage(
            expected=len(result.coverage),
            accepted=sum(c.state == "accepted" for c in result.coverage),
            failed=sum(c.state == "failed" for c in result.coverage),
            pending=sum(c.state == "pending" for c in result.coverage),
            manifest_refs=tuple(c.window_id for c in result.coverage),
        )
        if result.coverage
        else None
    )
    return KnowledgeSnapshot(
        id=result.id,
        revision=result.fingerprint,
        tenant_id=context.tenant_id,
        workspace_id=context.workspace_id,
        corpus_id=context.corpus_id,
        producer={
            "name": "entity-extract",
            "version": "0.1.0",
            "model": result.model,
            "config": json.loads(canonical(result.resolved_config)),
            "run_id": context.run_id,
            "document_generation_id": result.document.generation_id,
            "source_version_id": source_version,
        },
        sources=sources,
        entities=tuple(
            Entity(
                id=e.id,
                label=e.label,
                types=(e.kind,),
                evidence_ids=tuple(dict.fromkeys(entity_evidence.get(e.id, ()))),
            )
            for e in result.entities
        ),
        claims=tuple(claims),
        evidence=tuple(evidence.values()),
        coverage=coverage,
        upstream_manifest_refs=(root,),
        upstream_completeness=producer.completeness,
        upstream_missing_refs=producer.missing_source_ids,
        upstream_records=tuple(upstream_records),
        upstream_links=tuple(links),
        producer_artifacts={
            "provenance": producer.model_dump(mode="json"),
            "metadata": result.metadata.model_dump(mode="json"),
            "assessments": [a.model_dump(mode="json") for a in result.assessments],
            **(
                {
                    "semantic_report": result.semantic_report.model_dump(mode="json"),
                    "source_pages": {b.block_id: b.page_number for b in result.document.blocks},
                }
                if result.semantic_report is not None
                else {}
            ),
        },
    )


def adapt_legacy_metric(definition, scorer, *, predicted_adapter=None, labeled_adapter=None):
    """Explicitly adapt old tuple/ScoredObservation scorers to neutral cases."""
    aggregation: dict[str, Literal["mean", "sum", "ratio"]] = {
        "mean": "mean",
        "macro": "mean",
        "micro": "ratio",
        "sum": "sum",
        "count": "sum",
    }
    modern = MetricDefinition(
        id=definition.id,
        revision=definition.scorer_revision,
        meaning=definition.meaning,
        unit=definition.unit,
        direction=definition.direction,
        aggregation=aggregation[definition.aggregation],
        requirements=("labels",),
        config={"legacy_definition_digest": digest(definition.model_dump(mode="json"))},
    )

    async def evaluate(case, context):
        returned = scorer(
            predicted_adapter(case) if predicted_adapter else case.snapshot,
            labeled_adapter(case) if labeled_adapter else case.reference,
        )
        if inspect.isawaitable(returned):
            returned = await returned
        if isinstance(returned, ScoredObservation):
            returned = ScoredObservation.model_validate(returned.model_dump())
            if returned.provenance is not None or returned.metadata is not None:
                context.require_authority("import_scorer_evidence", returned)
                if returned.provenance is not None:
                    for field in ("tenant_id", "workspace_id", "corpus_id"):
                        scope = getattr(returned.provenance.context, field)
                        if scope is not None and scope != getattr(context.context, field):
                            raise PermissionError("Legacy scorer bundle crosses declared scope")
                records: tuple[Any, ...] = (
                    tuple(returned.provenance.records) if returned.provenance else ()
                )
                records += tuple(returned.metadata.records) if returned.metadata else ()
                for record in records:
                    for field in ("tenant_id", "workspace_id", "corpus_id"):
                        scope = getattr(record, field, None)
                        if scope is not None and scope != getattr(context.context, field):
                            raise PermissionError("Legacy scorer evidence crosses declared scope")
                ref = context.artifact("legacy_scorer_evidence", returned.model_dump(mode="json"))
                context.consumed_refs.append(ref)
            value, denominator, failures = returned.value, returned.denominator, returned.failures
        else:
            value, denominator, failures = returned
        if failures:
            return MetricObservation(
                status="failed", denominator=denominator, reason_code="legacy_scorer_failures"
            )
        return MetricObservation(
            value=value, denominator=denominator, numerator=value * denominator
        )

    return FunctionMetric(modern, evaluate)


@dataclass(frozen=True)
class LegacyProjection:
    metadata: MetadataBundle
    report_ref: str
    report_sha256: str
    losses: tuple[str, ...]


def project_legacy(report, *, artifact_ref, authorize, store=None):
    """Loss-aware summary; full per-item/provenance evidence stays in the report.

    artifact_ref is a host-protected artifact identity, not an implied receipt.
    Supplying a store explicitly requests atomic metadata acceptance.
    """
    if not artifact_ref:
        raise ValueError("Legacy projection requires the full report artifact reference")
    if authorize is None or authorize("project_evaluation", report) is not True:
        raise PermissionError("Legacy projection requires current host authority")
    if authorize("record_reference", artifact_ref) is not True:
        raise PermissionError("Full report reference denied")
    context = report.provenance.execution.context
    definitions, results = [], []
    for definition in report.metric_definitions:
        identifier = content_id("evaluation-metric", definition)
        definitions.append(
            LegacyDefinition(
                id=identifier,
                logical_id=identifier,
                name=definition.id,
                meaning=definition.meaning,
                scorer_revision=digest(definition),
                direction=definition.direction,
                unit=definition.unit,
                aggregation="mean",
                tenant_id=context.tenant_id,
                run_id=context.run_id,
                operation_id=context.operation_id,
            )
        )
        aggregate = next(
            (a for a in report.aggregates if a.metric_id == definition.id and a.slice is None), None
        )
        if aggregate is not None and aggregate.value is not None:
            results.append(
                MetricResult(
                    metric_id=identifier,
                    value=aggregate.value,
                    denominator=aggregate.denominator,
                    failures=aggregate.failed,
                )
            )
    cases = report.cases
    run = EvalRun(
        target_ref=cases[0].snapshot.id if len(cases) == 1 else report.id,
        target_digest=report.input_digest,
        dataset_ref=cases[0].dataset_id,
        dataset_revision=digest([(c.dataset_id, c.dataset_revision) for c in cases]),
        label_revision=digest([c.reference for c in cases]),
        scorer_revision=digest(report.metric_definitions),
        results=tuple(results),
        tenant_id=context.tenant_id,
        run_id=context.run_id,
        operation_id=context.operation_id,
        state="complete"
        if report.status == "complete"
        else "partial"
        if report.status == "partial"
        else "failed",
        annotations={
            "report_ref": artifact_ref,
            "report_sha256": digest(report),
            "label_status": "present" if any(c.reference for c in cases) else "absent",
        },
    )
    metadata = MetadataBundle(records=(*definitions, run))
    if authorize("accept_evaluation", report) is not True:
        raise PermissionError("Evaluation acceptance denied")
    if store is not None:
        if store.tenant_id != context.tenant_id:
            raise PermissionError("Evaluation store crosses tenant scope")
        store.put_bundle(metadata)
    return LegacyProjection(
        metadata,
        artifact_ref,
        digest(report),
        (
            "Legacy metadata contains aggregate summaries only; do not reaggregate them.",
            "Per-item findings, slices, full lineage and judge evidence remain in the referenced report.",
        ),
    )
