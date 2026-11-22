"""Export and verify supported structured views beside all candidate evidence."""

from entity_extract import ExtractionResult
from entity_extract.knowledge_evaluation import from_extraction
from entity_extract.projections import GraphRAGExport, ProjectionClient
from entity_extract.structured.evaluation import (
    evaluate_reference_cases,
    structured_reference_metric,
)
from entity_extract.structured.replay import replay_structured
from entity_extract.structured.views import select_view, validate_report
from knowledge_eval import EvaluationCase, EvaluationContext, EvaluationSuite, KnowledgeEvaluator
from knowledge_eval.contracts import Threshold
from knowledge_eval.export import load_report
from monitoring_audit import AuditClient, AuditContext, MemoryAuditSink, Monitor

from .builder import evaluate_extraction, write_json


def reference_evaluation(result, cases, monitor, audit):
    metric = structured_reference_metric(cases)
    suite = EvaluationSuite(
        metrics=(metric,), thresholds=(Threshold(metric_id=metric.definition.id, minimum=1),)
    )
    ctx = result.provenance.context
    return KnowledgeEvaluator(suite, monitor=monitor, audit=audit).evaluate(
        [EvaluationCase(id=result.id, snapshot=from_extraction(result))],
        context=EvaluationContext(
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            corpus_id=ctx.corpus_id,
            parent_run_id=ctx.run_id,
            actor_ref=ctx.actor_id,
        ),
    )


def export_structured(base, result, monitor, audit, *, reference=None):
    validate_report(result)
    write_json(base / "semantic-validation.json", result.semantic_report)
    reference_passed = True
    if reference is not None:
        source = reference["sources"].get(result.document.source.sha256)
        if not source:
            raise ValueError("Semantic reference does not cover this captured source")
        cases = source["cases"]
        details = evaluate_reference_cases(result, cases)
        checked = reference_evaluation(result, cases, monitor, audit)
        write_json(base / "semantic-reference-results.json", details)
        write_json(base / "semantic-reference-evaluation.json", checked)
        reference_passed = details["passed"] and checked.status == "complete" and checked.passed
    supported = select_view(result, "supported")
    unresolved = select_view(result, "needs_review")
    if not supported.assertions:
        raise ValueError("Structured extraction has no supported claims")
    evaluation = evaluate_extraction(supported, monitor, audit)
    if evaluation.status != "complete" or not evaluation.passed:
        raise ValueError("Structured supported evaluation failed")
    projection = ProjectionClient()
    for name, value in [
        ("validated-extraction.json", supported),
        ("unresolved-extraction.json", unresolved),
        ("validated-evaluation.json", evaluation),
        ("validated-graphrag.json", projection.export_graphrag(projection.project(supported))),
    ]:
        write_json(base / name, value)
    return reference_passed


def verify_structured(root, manifest):
    from .verification import _load, _path

    reports = []
    for entry in manifest["documents"]:
        base = _path(root, entry["path"])
        raw = ExtractionResult.model_validate(_load(base / "extraction.json"))
        validate_report(raw)
        if raw.semantic_report is None:
            raise ValueError("Structured semantic report is missing")
        if _load(base / "semantic-validation.json") != raw.semantic_report.model_dump(mode="json"):
            raise ValueError("Structured semantic report differs from recorded extraction")
        replay_structured(raw, _load(base / "orchestration.json"))
        expected = select_view(raw, "supported")
        actual = ExtractionResult.model_validate(_load(base / "validated-extraction.json"))
        if actual != expected:
            raise ValueError("Structured supported view does not reproduce")
        if ExtractionResult.model_validate(
            _load(base / "unresolved-extraction.json")
        ) != select_view(raw, "needs_review"):
            raise ValueError("Structured unresolved view does not reproduce")
        graph = GraphRAGExport.model_validate(_load(base / "validated-graphrag.json"))
        if ProjectionClient().import_graphrag(graph, source=actual.document) != actual:
            raise ValueError("Structured projection differs from supported view")
        view = {
            k: f"{entry['path']}/{n}"
            for k, n in [
                ("extraction", "validated-extraction.json"),
                ("graphrag", "validated-graphrag.json"),
                ("evaluation", "validated-evaluation.json"),
            ]
        }
        if entry.get("knowledge_view") != view:
            raise ValueError("Structured effective view paths differ")
        evaluation = load_report(base / "validated-evaluation.json")
        if (
            not evaluation.passed
            or evaluation.status != "complete"
            or len(evaluation.cases) != 1
            or evaluation.cases[0].snapshot != from_extraction(actual)
            or evaluation.provenance.execution.context.parent_run_id
            != actual.provenance.context.run_id
        ):
            raise ValueError("Structured evaluation is stale or incomplete")
        recomputed = evaluate_extraction(
            actual,
            Monitor({"tracing": False, "metrics": False, "logs": False}),
            AuditClient(
                MemoryAuditSink(),
                context=AuditContext(
                    tenant_id=actual.provenance.context.tenant_id,
                    actor_id=actual.provenance.context.actor_id,
                ),
            ),
        )
        if not recomputed.passed or {m.metric_id: m.value for m in recomputed.aggregates} != {
            m.metric_id: m.value for m in evaluation.aggregates
        }:
            raise ValueError("Structured evaluation scores do not reproduce")
        if "semantic_reference" in manifest:
            reference = _load(_path(root, manifest["semantic_reference"]))
            source = reference["sources"].get(raw.document.source.sha256)
            if not source:
                raise ValueError("Semantic reference source is missing")
            details = evaluate_reference_cases(raw, source["cases"])
            if not details["passed"] or details != _load(base / "semantic-reference-results.json"):
                raise ValueError("Semantic reference outcomes do not reproduce")
            evaluation = load_report(base / "semantic-reference-evaluation.json")
            checked = reference_evaluation(
                raw,
                source["cases"],
                Monitor({"tracing": False, "metrics": False, "logs": False}),
                AuditClient(
                    MemoryAuditSink(),
                    context=AuditContext(
                        tenant_id=raw.provenance.context.tenant_id,
                        actor_id=raw.provenance.context.actor_id,
                    ),
                ),
            )
            if (
                not evaluation.passed
                or evaluation.status != "complete"
                or len(evaluation.cases) != 1
                or evaluation.cases[0].snapshot != from_extraction(raw)
                or {m.metric_id: m.value for m in evaluation.aggregates}
                != {m.metric_id: m.value for m in checked.aggregates}
            ):
                raise ValueError("Semantic reference evaluation does not reproduce")
        reports.append(
            {
                "document_id": entry["document_id"],
                "entities": len(actual.entities),
                "supported_claims": len(actual.assertions),
                "unresolved_claims": sum(
                    d.status == "needs_review" for d in raw.semantic_report.decisions
                ),
                "rejected_candidates": len(raw.semantic_report.rejected),
                "table_cells": len(raw.semantic_report.table_cells),
            }
        )
    return reports
