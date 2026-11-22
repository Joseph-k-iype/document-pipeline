"""Optional seven-SDK product composition and portable filesystem export."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chunk_embed import ChunkingClient, EmbeddingClient, GovernancePolicy
from chunk_embed.embeddings import EmbeddingConfig
from document_parser import ParserClient
from entity_extract import (
    ExtractionClient,
    ExtractionPolicy,
    ExtractionResult,
    QuoteGroundingProvider,
)
from entity_extract.knowledge_evaluation import from_extraction
from entity_extract.projections import ProjectionClient
from entity_extract.providers import CompletionProvider, HTTPCompletionProvider
from knowledge_eval import EvaluationCase, EvaluationContext, EvaluationSuite, KnowledgeEvaluator
from knowledge_eval.builtin import processing_coverage, reference_integrity, source_span_fidelity
from knowledge_eval.contracts import Threshold
from knowledge_sources import SourceRegistration, SyncClient, SyncContext, SyncLimits
from monitoring_audit import AuditClient, AuditContext, AuditRecord, MemoryAuditSink, Monitor

from knowledge_orchestrator import (
    ExecutionPolicy,
    Orchestrator,
    OrchestratorConfig,
    ProductSpec,
    RunBudget,
    builtin_registry,
    default_workflow,
)
from knowledge_orchestrator.capture import plain

from .config import KnowledgeProductConfig

PACKAGES = (
    "document-parser",
    "chunk-embed",
    "entity-extract",
    "knowledge-eval",
    "knowledge-orchestrator",
    "knowledge-sources",
    "monitoring-audit",
)


@dataclass(frozen=True)
class ProductClients:
    """Explicit trusted SDK clients. Custom providers must declare remote capabilities."""

    parser: ParserClient
    chunking: ChunkingClient
    embeddings: EmbeddingClient
    extraction: ExtractionClient


def configured_clients(config, allow_remote, monitor, clients=None):
    if clients is None:
        if config is None or not allow_remote:
            raise ValueError("Live product creation requires config and allow_remote=True")
        config = KnowledgeProductConfig.model_validate(
            config.model_dump() if isinstance(config, KnowledgeProductConfig) else config
        )
        completion: CompletionProvider = HTTPCompletionProvider(**config.completion.model_dump())
        if config.quote_grounding:
            completion = QuoteGroundingProvider(
                completion,
                quote_catalog=True,
                invalid_candidates=config.invalid_candidates,
                **config.grounding,
            )
        embedding = EmbeddingConfig(**config.embedding)
        models = (str(embedding.model), str(completion.capabilities["model"]))
        providers = (embedding.provider, str(completion.capabilities["provider"]))
        clients = ProductClients(
            ParserClient(config.parser, monitor=monitor),
            ChunkingClient(monitor=monitor),
            EmbeddingClient(
                embedding,
                policy=GovernancePolicy(
                    remote_processing_consent=True,
                    allowed_models=models,
                    allowed_providers=providers,
                ),
                monitor=monitor,
            ),
            ExtractionClient(
                {
                    "strategy": "llm_joint",
                    "model": completion.capabilities["model"],
                    **config.extraction,
                },
                provider=completion,
                monitor=monitor,
                policy=ExtractionPolicy(
                    remote_processing_consent=True,
                    allowed_models=models,
                    allowed_providers=providers,
                ),
            ),
        )
    embedding_caps = getattr(clients.embeddings.provider, "capabilities", {})
    extraction_caps = getattr(clients.extraction.provider, "capabilities", {})
    remote = embedding_caps.get("remote", True) or extraction_caps.get("remote", True)
    if remote and not allow_remote:
        raise ValueError("Remote clients require allow_remote=True")
    models = (str(clients.embeddings.config.model), str(extraction_caps.get("model")))
    providers = (clients.embeddings.config.provider, str(extraction_caps.get("provider")))
    policy = ExecutionPolicy(
        remote_processing_consent=True, allowed_models=models, allowed_providers=providers
    )
    return clients.parser, clients.chunking, clients.embeddings, clients.extraction, policy, remote


def create_product(
    source_dir: str | Path,
    output: str | Path,
    *,
    config: KnowledgeProductConfig | dict[str, Any] | None = None,
    allow_remote: bool = False,
    clients: ProductClients | None = None,
    product_id: str = "knowledge-product",
    context: SyncContext | None = None,
    on_event: Callable[[dict[str, Any]], None] | None = None,
    product_schema=None,
) -> dict[str, Any]:
    """Capture sources and export an evaluated, evidence-linked product bundle.

    Install the ``product`` extra. Configured HTTP clients require explicit
    consent. ``clients`` is an optional seam for trusted, explicitly injected
    SDK clients, including deterministic local examples. No database is required.
    A nonempty destination is never overwritten. The returned JSON-compatible
    mapping is exactly the completed manifest saved in the destination.
    """
    output = Path(output).resolve()
    with reserve_output(output):
        return _build_product(
            output,
            product_schema=product_schema,
            config=config,
            source_dir=source_dir,
            allow_remote=allow_remote,
            clients=clients,
            product_id=product_id,
            context=context,
            on_event=on_event,
        )


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(plain(value), ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def evaluate_extraction(result, monitor, audit):
    metrics = (reference_integrity(), source_span_fidelity(), processing_coverage())
    suite = EvaluationSuite(
        metrics=metrics,
        thresholds=tuple(Threshold(metric_id=m.definition.id, minimum=1.0) for m in metrics),
    )
    context = result.provenance.context
    return KnowledgeEvaluator(suite, monitor=monitor, audit=audit).evaluate(
        [EvaluationCase(id=result.id, snapshot=from_extraction(result))],
        context=EvaluationContext(
            tenant_id=context.tenant_id,
            workspace_id=context.workspace_id,
            corpus_id=context.corpus_id,
            parent_run_id=context.run_id,
            actor_ref=context.actor_id,
        ),
    )


def reviewable_source_evaluation(value, *, context, config):
    """Allow only mechanically complete OCR warnings into required source review."""
    from knowledge_orchestrator.adapters import _structural
    from knowledge_orchestrator.contracts import Evaluation, GateResult

    if value.source_status == "complete":
        return _structural(value)
    findings = value.source_findings
    reviewable = (
        value.source_status == "partial"
        and value.source_pages_complete
        and bool(findings)
        and all(
            f["severity"] == "warning" and f["code"] == "ocr_text_requires_review" for f in findings
        )
    )
    structural = _structural(value.model_copy(update={"source_status": "complete"}))
    ready = reviewable and structural.eligible
    return Evaluation(
        eligible=ready,
        gates=(GateResult(id="source_and_chunks_ready_for_automatic_review", passed=ready),),
        diagnostics=("automatic_source_review_required",)
        if ready
        else ("source_incomplete_or_unresolved_errors",),
    )


@contextmanager
def reserve_output(output):
    """Keep concurrent writers out until the complete bundle has been exported."""
    output.parent.mkdir(parents=True, exist_ok=True)
    lock = output.parent / ("." + output.name + ".lock")
    try:
        descriptor = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise ValueError("Output destination is already in use") from None
    try:
        os.close(descriptor)
        yield
    finally:
        lock.unlink()


def _build_product(
    output: Path,
    *,
    config,
    source_dir,
    allow_remote,
    clients,
    product_id,
    context,
    on_event,
    product_schema=None,
):
    """Capture → orchestrate → evaluate → export; return the completed manifest."""
    output = Path(output).resolve()
    source = Path(source_dir).resolve()
    if not source.is_dir():
        raise ValueError("Source directory does not exist")
    if output == source or output.is_relative_to(source):
        raise ValueError("Output must be outside the source directory")
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise ValueError("Output destination must be absent or empty")
    product_config = KnowledgeProductConfig.model_validate(config) if config is not None else None
    observations: list[dict] = []

    def observe(event):
        observations.append(event)
        if on_event is not None:
            on_event(event)

    monitor = Monitor({"tracing": False, "metrics": False, "logs": True}, event_handler=observe)
    from entity_extract.ontology.product_schema import resolve_product_schema

    with monitor.operation("knowledge_product.schema.resolve"):
        schema = resolve_product_schema(
            product_schema
            if product_schema is not None
            else product_config.product_schema
            if product_config
            else None
        )
    parser, chunking, embeddings, extraction, policy, remote = configured_clients(
        config, allow_remote, monitor, clients
    )
    sink = MemoryAuditSink()
    context = context or SyncContext(
        tenant_id="example", actor_id="example-author", corpus_id="knowledge-product"
    )
    audit_context = AuditContext(tenant_id=context.tenant_id, actor_id=context.actor_id)
    audit = AuditClient(sink, context=audit_context)
    sources = SyncClient(monitor=monitor)
    sources.register(
        SourceRegistration(id="files", kind="filesystem", location=str(source)), context=context
    )
    orchestrator = Orchestrator(
        OrchestratorConfig(
            workflow=default_workflow(include_embeddings=True, include_extraction=True),
            product=ProductSpec(
                id=product_id,
                annotations={
                    "execution_mode": "live" if remote else "local",
                    "schema_identity": schema.identity,
                },
            ),
            budget=RunBudget(
                max_recipes=1,
                max_remediation_waves=0,
                deadline_seconds=product_config.deadline_seconds if product_config else 1800,
                max_provider_attempts=product_config.max_provider_attempts
                if product_config
                else 256,
            ),
        ),
        registry=builtin_registry(
            parser=parser,
            chunking=chunking,
            embeddings=embeddings,
            extraction=extraction,
            ontology=schema.bundle,
            class_uris=schema.class_uris,
            evaluator=reviewable_source_evaluation
            if (product_config is not None and product_config.automatic_review is not None)
            or extraction.config.strategy == "structured"
            else None,
        ),
        policy=policy,
        sources=sources,
        monitor=monitor,
    )
    scan = sources.sync_once("files", context=context, limits=SyncLimits(max_entries=1000))
    # Keep this teaching example finite: larger inventories must be partitioned.
    if not scan.inventory_complete or scan.continuation or scan.failures:
        raise ValueError(
            "Source inventory is incomplete; partition the input or resolve capture issues"
        )
    events = sorted(
        sources.pending("files", context=context, limit=1000), key=lambda event: event.key
    )
    if not events:
        raise ValueError("Source directory contains no captured documents")
    output.mkdir(parents=True, exist_ok=True)
    if product_config is not None and product_config.semantic_reference is not None:
        write_json(output / "semantic-reference.json", product_config.semantic_reference)
    documents = []
    semantic_failures = []
    # Acknowledge only after every document has a complete, verified export.
    acknowledgements = []
    for event in events:
        plan = orchestrator.plan_update(event, context=context)
        update = orchestrator.execute_update(plan, context=context)
        if update.state != "staged" or update.run_id is None:
            if update.run_id:
                write_json(
                    output / "failed-runs" / event.id / "orchestration.json",
                    orchestrator.export_run(
                        update.run_id, tenant_id=context.tenant_id, include_payloads=True
                    ),
                )
            raise ValueError("Processing failed; source events remain unacknowledged")
        report = orchestrator.get_report(update.run_id, tenant_id=context.tenant_id)
        outputs = orchestrator.result_outputs(report, tenant_id=context.tenant_id)
        result = outputs["extract.result"]
        if not isinstance(result, ExtractionResult):
            result = ExtractionResult.model_validate(result)
        if result.state != "complete" or not result.entities or not result.assertions:
            raise ValueError("Extraction must be complete with entities and claims")
        base = output / "documents" / event.document_id
        evaluation = evaluate_extraction(result, monitor, audit)
        write_json(base / "evaluation.json", evaluation)
        if evaluation.status != "complete" or not evaluation.passed:
            raise ValueError("Knowledge evaluation failed; source events remain unacknowledged")
        captured = sources.artifact_store.read(event.artifact, tenant_id=context.tenant_id)
        (base / "source.bin").write_bytes(captured)
        projection = ProjectionClient()
        for filename, value in (
            ("source-event.json", event),
            ("parsed.json", outputs["parse.result"]),
            ("chunks.json", outputs["chunk.result"]),
            ("embeddings.json", outputs["embed.result"]),
            ("extraction.json", result),
            ("graphrag.json", projection.export_graphrag(projection.project(result))),
            ("update.json", update),
            (
                "orchestration.json",
                orchestrator.export_run(
                    update.run_id, tenant_id=context.tenant_id, include_payloads=True
                ),
            ),
            (
                "lineage.json",
                orchestrator.lineage(
                    update.run_id,
                    tenant_id=context.tenant_id,
                    max_nodes=10000,
                    max_depth=64,
                    direction="both",
                ),
            ),
        ):
            write_json(base / filename, value)
        receipt = {
            "update_id": update.update_id,
            "run_id": update.run_id,
            "evaluation_id": evaluation.id,
            "bundle_path": base.relative_to(output).as_posix(),
        }
        acknowledgements.append((event, receipt))
        document_entry = {
            "document_id": event.document_id,
            "source_key": event.key,
            "run_id": update.run_id,
            "path": base.relative_to(output).as_posix(),
            "evaluation_id": evaluation.id,
            "acknowledgement": receipt,
        }
        if result.semantic_report is not None:
            from .structured import export_structured

            reference_passed = export_structured(
                base,
                result,
                monitor,
                audit,
                reference=product_config.semantic_reference if product_config is not None else None,
            )
            if not reference_passed:
                semantic_failures.append(event.key)
            document_entry["knowledge_view"] = {
                key: f"{document_entry['path']}/{name}"
                for key, name in (
                    ("extraction", "validated-extraction.json"),
                    ("graphrag", "validated-graphrag.json"),
                    ("evaluation", "validated-evaluation.json"),
                )
            }
        documents.append(document_entry)
        audit.append(
            AuditRecord(
                event_name="knowledge_product.document_exported",
                action="export",
                outcome="success",
                context=audit_context,
            )
        )
    write_json(output / "observations.json", observations)
    write_json(output / "audit.json", sink.records)
    if semantic_failures:
        raise ValueError(
            "Semantic reference verification failed; source events remain unacknowledged: "
            + ", ".join(semantic_failures)
        )
    artifacts = [
        {
            "path": path.relative_to(output).as_posix(),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
        for path in sorted(output.rglob("*"))
        if path.is_file()
    ]
    manifest = {
        "schema_version": "1.0",
        "product_id": product_id,
        "mode": "live" if remote else "local",
        "packages": list(PACKAGES),
        "evaluation_status": "passed_structural_checks",
        "quality_note": "Structural checks establish mechanics and source fidelity; semantic quality and publication approval are unassessed.",
        "fixture_providers": not remote,
        "durability": "exported_files_with_process_local_state",
        "documents": documents,
        "artifacts": artifacts,
    }
    if extraction.config.strategy == "structured":
        manifest["structured_revision"] = "structured-v1"
        if product_config is not None and product_config.semantic_reference is not None:
            manifest["semantic_reference"] = "semantic-reference.json"
        manifest["semantic_status"] = "model_assessed" if remote else "fixture_structured_checks"
        if product_config is not None and product_config.semantic_reference is not None:
            manifest["semantic_status"] = "passed_for_required_reference_scope"
        manifest["quality_note"] = (
            "Supported structured claims passed source-field checks and model assessment; unresolved and rejected candidates remain explicit. Reference recall and human approval require separate evidence."
        )
        if not remote:
            manifest["quality_note"] = (
                "Deterministic fixture checks demonstrate structured mechanics and source fidelity; semantic quality and human approval are unassessed."
            )
    if product_config is not None and product_config.automatic_review is not None:
        from .automatic_review import review_product_outputs

        review_product_outputs(
            output, manifest, product_config, allow_remote=allow_remote, on_event=observe
        )
        write_json(output / "observations.json", observations)
        manifest["artifacts"] = [
            {
                "path": path.relative_to(output).as_posix(),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
            for path in sorted(output.rglob("*"))
            if path.is_file()
        ]
    from .schema import export_schema

    try:
        with monitor.operation("knowledge_product.schema.validate", context=context):
            schema_receipt = export_schema(
                output, schema, documents, monitor=monitor, context=context
            )
    except Exception:
        audit.append(
            AuditRecord(
                event_name="knowledge_product.schema_validated",
                action="validate",
                outcome="failure",
                context=audit_context,
            )
        )
        write_json(output / "observations.json", observations)
        write_json(output / "audit.json", sink.records)
        raise
    audit.append(
        AuditRecord(
            event_name="knowledge_product.schema_validated",
            action="validate",
            outcome="success" if schema_receipt["conforms"] else "failure",
            context=audit_context,
        )
    )
    write_json(output / "observations.json", observations)
    write_json(output / "audit.json", sink.records)
    if not schema_receipt["conforms"]:
        raise ValueError("SHACL nonconformance; source events remain unacknowledged")
    manifest["schema_validation"] = schema_receipt
    for _, receipt in acknowledgements:
        receipt["schema_validation_id"] = schema_receipt["validation_id"]
    manifest["artifacts"] = [
        {
            "path": p.relative_to(output).as_posix(),
            "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
        }
        for p in sorted(output.rglob("*"))
        if p.is_file()
    ]
    # Prepare the manifest before acknowledging; publish the success marker last.
    temporary = output / ".manifest.pending"
    write_json(temporary, manifest)
    for event, receipt in acknowledgements:
        sources.acknowledge(event, context=context, receipt=receipt)
    temporary.replace(output / "manifest.json")
    return manifest
