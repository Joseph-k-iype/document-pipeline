"""Explicit, reproducible semantic amendments to immutable product executions.

The host supplies source-review decisions. This module validates their bindings
and exports a new candidate view; it is not an automatic truth or recall oracle.
"""

from __future__ import annotations

import shutil
from datetime import datetime
from pathlib import Path
from typing import Literal

from chunk_embed.provenance import ExecutionContext
from entity_extract import ExtractionResult
from entity_extract.identity import digest, identifier
from entity_extract.metadata import KGRun, MetadataBundle
from entity_extract.models import Assessment, ClaimEvidence, EvidenceSpan, Mention
from entity_extract.projections import GraphRAGExport, ProjectionClient
from entity_extract.semantic import AssertionQualifiers, AssertionRecord, EntityRecord
from entity_extract.writing import validate_grounding
from monitoring_audit import AuditClient, AuditContext, MemoryAuditSink, Monitor
from pydantic import BaseModel, ConfigDict, Field

from .builder import evaluate_extraction, reserve_output, write_json


class ReviewContract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ReviewDecision(ReviewContract):
    id: str
    action: Literal["retain", "exclude"]
    reason: str = Field(min_length=1)


class ReviewedEntity(ReviewContract):
    label: str = Field(min_length=1)
    kind: str = Field(min_length=1)
    evidence: tuple[EvidenceSpan, ...] = Field(min_length=1, max_length=20)
    reason: str = Field(min_length=1)


class ReviewedStatement(ReviewContract):
    subject: str = Field(min_length=1)
    subject_kind: str = "urn:knowledge-docs:open:class:source-topic"
    predicate: str = Field(pattern=r"^urn:knowledge-docs:open:property:[a-z][a-z0-9-]*$")
    literal: str = Field(min_length=1)
    attribution: str | None = None
    evidence: tuple[EvidenceSpan, ...] = Field(min_length=1, max_length=20)
    reason: str = Field(min_length=1)


class SourceIssue(ReviewContract):
    page: int = Field(gt=0)
    description: str = Field(min_length=1)


class DocumentReview(ReviewContract):
    document_id: str
    original_result_id: str
    original_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    reviewed_pages: tuple[int, ...]
    entities: tuple[ReviewDecision, ...]
    claims: tuple[ReviewDecision, ...]
    additions: tuple[ReviewedStatement, ...] = ()
    entity_additions: tuple[ReviewedEntity, ...] = ()
    source_issues: tuple[SourceIssue, ...] = ()


class ProductReview(ReviewContract):
    id: str = Field(min_length=1)
    reviewer: str = Field(min_length=1)
    reviewed_at: datetime
    method: Literal["model_assisted_source_review"]
    model: str = Field(min_length=1)
    limitations: tuple[str, ...] = Field(min_length=1)
    documents: tuple[DocumentReview, ...] = Field(min_length=1)


def _decisions(items, expected):
    ids = [item.id for item in items]
    if len(set(ids)) != len(ids) or set(ids) != set(expected):
        raise ValueError("Semantic review must decide every original item exactly once")
    return {item.id for item in items if item.action == "retain"}


def _amend(original, document_review, review):
    """Pure transformation: a review cannot change the original processing result."""
    entities = _decisions(document_review.entities, (e.id for e in original.entities))
    claims = _decisions(document_review.claims, (a.id for a in original.assertions))
    blocks = {b.block_id: b for b in original.document.blocks}
    pages = {b.page_number for b in original.document.blocks if b.page_number is not None}
    if (
        set(document_review.reviewed_pages) != pages
        or len(set(document_review.reviewed_pages)) != len(document_review.reviewed_pages)
        or any(issue.page not in pages for issue in document_review.source_issues)
    ):
        raise ValueError("Semantic review must explicitly cover every source page")
    kept = [a for a in original.assertions if a.id in claims]
    if any(
        a.subject_id not in entities or a.object_id and a.object_id not in entities for a in kept
    ):
        raise ValueError("Retained review claim depends on an excluded entity")
    mentions = [m for m in original.mentions if m.entity_id in entities]
    records = [e for e in original.entities if e.id in entities]
    evidence = [v for v in original.evidence if v.assertion_id in claims]

    def validate_spans(spans):
        for span in spans:
            block = blocks.get(span.block_id)
            if (
                block is None
                or block.text[span.start : span.end] != span.quote
                or set(span.evidence_refs) != set(block.evidence_refs)
            ):
                raise ValueError("Semantic review evidence differs from original source")

    def add_entity(label, kind, spans):
        validate_spans(spans)
        support = tuple(span for span in spans if label in span.quote)
        if kind == "urn:knowledge-docs:open:class:source-document":
            # A source-document anchor is intentionally stable across reported
            # passages; occurrence-specific mathematical entities keep all spans.
            support = support[:1]
        if not support:
            raise ValueError("Semantic review entity label must occur in original evidence")
        mid = identifier("mention", original.document.generation_id, label, kind, support)
        eid = identifier("entity-v1", original.document.generation_id, mid)
        if eid not in {e.id for e in records}:
            records.append(EntityRecord(id=eid, label=label, kind=kind))
            mentions.append(
                Mention(
                    local_id=mid,
                    mention_id=mid,
                    entity_id=eid,
                    label=label,
                    class_uri=kind,
                    evidence=support,
                )
            )
        return eid

    for entity in document_review.entity_additions:
        add_entity(entity.label, entity.kind, entity.evidence)
    for addition in document_review.additions:
        validate_spans(addition.evidence)
        joined = " ".join(span.quote for span in addition.evidence)
        if (
            addition.literal not in joined
            or addition.attribution
            and addition.attribution not in joined
        ):
            raise ValueError(
                "Semantic review literal and attribution must occur in its source evidence"
            )
        eid = add_entity(addition.subject, addition.subject_kind, addition.evidence)
        refs = sorted({ref for span in addition.evidence for ref in span.evidence_refs})
        # New claims quote the source as reported; scientific truth is not inferred.
        qualifiers = AssertionQualifiers(
            polarity="positive",
            modality="asserted",
            attribution=addition.attribution,
            supporting_refs=refs,
        )
        aid = identifier(
            "assertion-v1",
            original.document.generation_id,
            eid,
            addition.predicate,
            None,
            addition.literal,
            None,
            None,
            addition.evidence,
            qualifiers,
            None,
        )
        if aid in {a.id for a in kept}:
            raise ValueError("Semantic review adds a duplicate assertion")
        kept.append(
            AssertionRecord(
                id=aid,
                subject_id=eid,
                predicate_uri=addition.predicate,
                literal=addition.literal,
                document_ids=[original.document.document_id],
                evidence_refs=refs,
                schema_version=2,
                qualifiers=qualifiers,
            )
        )
        evidence.append(ClaimEvidence(assertion_id=aid, spans=addition.evidence))
    fingerprint = digest({"original": original.id, "review": review, "document": document_review})
    rid = identifier("extraction", fingerprint, records, kept, evidence)
    context = ExecutionContext(
        **{
            **original.provenance.context.model_dump(),
            "run_id": review.id,
            "operation_id": review.id,
            "parent_run_id": original.provenance.context.run_id,
            "actor_id": review.reviewer,
            "created_at": review.reviewed_at,
        }
    )
    provenance = original.provenance.model_copy(
        update={
            "context": context,
            "manifest_id": identifier(
                "review-provenance", original.provenance.manifest_id, fingerprint
            ),
            "parent_manifest_id": original.provenance.manifest_id,
            "config_digest": digest(review),
            "output_ids": (rid,),
        }
    )
    # Original graph metadata describes the original result and stays in its file.
    upstream = tuple(
        r
        for r in original.metadata.records
        if r.record_type not in {"graph_node", "graph_edge", "kg_run"}
    )
    metadata = MetadataBundle(
        records=(
            *upstream,
            KGRun(
                id=identifier("review-run", review.id, rid),
                strategy="semantic_source_review",
                state="complete",
                input_ids=(original.id,),
                output_ids=(rid,),
                config_digest=digest(review),
                stopping_reason="explicit_review_applied",
                run_id=review.id,
                operation_id=review.id,
                tenant_id=context.tenant_id,
                workspace_id=context.workspace_id,
                corpus_id=context.corpus_id,
                created_at=review.reviewed_at,
            ),
        ),
        edges=original.metadata.edges,
    )
    result = original.model_copy(
        update={
            "id": rid,
            "fingerprint": fingerprint,
            "computation_fingerprint": fingerprint,
            "entities": tuple(records),
            "mentions": tuple(mentions),
            "assertions": tuple(kept),
            "evidence": tuple(evidence),
            "assessments": tuple(Assessment(assertion_id=a.id, verdict="supported") for a in kept),
            "provenance": provenance,
            "metadata": metadata,
            "usage": {},
            "resolved_config": {
                "strategy": "semantic_source_review",
                "review_id": review.id,
                "parent_result_id": original.id,
            },
            "model": "host/source-review",
            "stopping_reason": "explicit_review_applied",
        }
    )
    result = ExtractionResult.model_validate(result.model_dump())
    validate_grounding(result)
    return result


def apply_product_review(
    bundle: str | Path, output: str | Path, *, review: ProductReview | dict
) -> dict:
    """Export a corrected candidate view beside immutable original outputs.

    ``knowledge_view`` in each manifest document names the corrected extraction,
    projection and evaluation. No original receipt, capture or source is rewritten.
    The host must supply a complete source-bound review; this runs no model calls.
    """
    from .verification import _load, _sha, verify_product

    root, destination = Path(bundle).resolve(), Path(output).resolve()
    if root == destination or destination.is_relative_to(root) or root.is_relative_to(destination):
        raise ValueError("Review output must be separate from its original bundle")
    verify_product(root)
    manifest = _load(root / "manifest.json")
    if "structured_revision" in manifest:
        raise ValueError(
            "Structured products use their captured structured validation policy; legacy review amendments are not supported"
        )
    if "semantic_review" in manifest:
        raise ValueError("Apply reviews to the original bundle, not a previously amended view")
    review, amended = _prepare_review(root, manifest, review)
    with reserve_output(destination):
        if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
            raise ValueError("Review output destination must be absent or empty")
        shutil.copytree(root, destination, dirs_exist_ok=True)
        (destination / "manifest.json").unlink()
        _write_review_views(destination, manifest, review, amended)
        if "schema_validation" in manifest:
            from entity_extract.ontology.product_schema import resolve_product_schema

            from .schema import export_schema

            schema = resolve_product_schema(_load(destination / "schema/config.json"))
            receipt = export_schema(
                destination,
                schema,
                manifest["documents"],
                monitor=Monitor({"tracing": False, "metrics": False, "logs": False}),
                context=amended[0].provenance.context,
                directory_name="review-schema",
            )
            if not receipt["conforms"]:
                raise ValueError("SHACL review nonconformance; no success manifest")
            receipt["parent_validation_id"] = manifest["schema_validation"]["validation_id"]
            manifest["review_schema_validation"] = receipt
        manifest["artifacts"] = [
            {"path": p.relative_to(destination).as_posix(), "sha256": _sha(p)}
            for p in sorted(destination.rglob("*"))
            if p.is_file()
        ]
        write_json(destination / "manifest.json", manifest)
        try:
            verify_product(destination)
        except Exception:
            (destination / "manifest.json").unlink()
            raise
    return manifest


def _prepare_review(root, manifest, review):
    from .verification import _load, _sha

    review = ProductReview.model_validate(review)
    if review.reviewed_at.utcoffset() is None:
        raise ValueError("Review time requires an explicit timezone")
    by_id = {d.document_id: d for d in review.documents}
    if len(by_id) != len(review.documents) or set(by_id) != {
        d["document_id"] for d in manifest["documents"]
    }:
        raise ValueError("Semantic review must cover each original document exactly once")
    amended = []
    for entry in manifest["documents"]:
        path = root / entry["path"] / "extraction.json"
        original = ExtractionResult.model_validate(_load(path))
        document = by_id[entry["document_id"]]
        if document.original_result_id != original.id or document.original_sha256 != _sha(path):
            raise ValueError("Semantic review input is stale")
        amended.append(_amend(original, document, review))
    return review, amended


def _write_review_views(destination, manifest, review, amended):
    write_json(destination / "semantic-review.json", review)
    sink = MemoryAuditSink()
    monitor = Monitor({"tracing": False, "metrics": False, "logs": False})
    for entry, result in zip(manifest["documents"], amended, strict=True):
        base = destination / entry["path"]
        audit = AuditClient(
            sink,
            context=AuditContext(
                tenant_id=result.provenance.context.tenant_id, actor_id=review.reviewer
            ),
        )
        evaluation = evaluate_extraction(result, monitor, audit)
        if evaluation.status != "complete" or not evaluation.passed:
            raise ValueError("Semantic review structural evaluation failed")
        projection = ProjectionClient()
        for name, value in (
            ("reviewed-extraction.json", result),
            ("reviewed-graphrag.json", projection.export_graphrag(projection.project(result))),
            ("reviewed-evaluation.json", evaluation),
        ):
            write_json(base / name, value)
        entry["knowledge_view"] = {
            key: f"{entry['path']}/{name}"
            for key, name in (
                ("extraction", "reviewed-extraction.json"),
                ("graphrag", "reviewed-graphrag.json"),
                ("evaluation", "reviewed-evaluation.json"),
            )
        }
    write_json(destination / "review-audit.json", sink.records)
    manifest["semantic_review"] = "semantic-review.json"
    manifest["quality_note"] = (
        "Model-assisted source review applied; amendments are candidate source statements. Recall is not exhaustive and publication approval remains unassessed."
    )


def verify_review(root, manifest):
    """Reproduce amended results, verify projections/evaluations and review lineage."""
    from entity_extract.knowledge_evaluation import from_extraction
    from knowledge_eval.export import load_report

    from .verification import _load, _path, _sha

    review = ProductReview.model_validate(_load(_path(root, manifest["semantic_review"])))
    if review.reviewed_at.utcoffset() is None:
        raise ValueError("Semantic review time requires timezone")
    by_id = {d.document_id: d for d in review.documents}
    if len(by_id) != len(review.documents) or set(by_id) != {
        d["document_id"] for d in manifest["documents"]
    }:
        raise ValueError("Semantic review documents differ from original bundle")
    counts = []
    for entry in manifest["documents"]:
        original_path = _path(root, entry["path"]) / "extraction.json"
        original = ExtractionResult.model_validate(_load(original_path))
        document = by_id[entry["document_id"]]
        if (
            document.original_sha256 != _sha(original_path)
            or document.original_result_id != original.id
        ):
            raise ValueError("Semantic review input binding differs")
        if "automatic_review" in manifest:
            from entity_extract.source_review import replay_source_review

            automatic = _load(_path(root, manifest["automatic_review"]))
            if automatic.get("review_id") != review.id:
                raise ValueError("Automatic review run identity differs")
            matching = [
                d for d in automatic["documents"] if d["document_id"] == entry["document_id"]
            ]
            if (
                len(matching) != 1
                or matching[0].get("status") != "complete"
                or matching[0]["original_result_id"] != original.id
            ):
                raise ValueError("Automatic review source identity is incomplete or differs")
            replayed = replay_source_review(
                original, matching[0]["provider_calls"], config=automatic["config"]
            )
            from .review_context import review_document

            parsed = _load(_path(root, entry["path"]) / "parsed.json")
            proposed = review_document(
                replayed,
                original,
                _sha(original_path),
                parsed,
                issue_policy=automatic.get("issue_policy"),
            )
            if DocumentReview.model_validate(proposed) != document:
                raise ValueError(
                    "Automatic review decisions do not reproduce from provider evidence"
                )
        expected = _amend(original, document, review)
        view = entry.get("knowledge_view", {})
        required = {
            k: f"{entry['path']}/{v}"
            for k, v in [
                ("extraction", "reviewed-extraction.json"),
                ("graphrag", "reviewed-graphrag.json"),
                ("evaluation", "reviewed-evaluation.json"),
            ]
        }
        if view != required:
            raise ValueError("Semantic review knowledge view is missing or ambiguous")
        actual = ExtractionResult.model_validate(_load(_path(root, view["extraction"])))
        if actual != expected:
            raise ValueError("Semantic review output does not reproduce")
        projection = GraphRAGExport.model_validate(_load(_path(root, view["graphrag"])))
        if ProjectionClient().import_graphrag(projection, source=actual.document) != actual:
            raise ValueError("Semantic review GraphRAG view differs")
        evaluation = load_report(_path(root, view["evaluation"]))
        if (
            not evaluation.passed
            or evaluation.status != "complete"
            or len(evaluation.cases) != 1
            or evaluation.cases[0].snapshot != from_extraction(actual)
            or evaluation.provenance.execution.context.parent_run_id != review.id
        ):
            raise ValueError("Semantic review evaluation is stale or incomplete")
        # Outer checksums and a stored passed flag do not establish the scores.
        # Recompute the same three structural metrics from the amended snapshot.
        sink = MemoryAuditSink()
        recomputed = evaluate_extraction(
            actual,
            Monitor({"tracing": False, "metrics": False, "logs": False}),
            AuditClient(
                sink,
                context=AuditContext(
                    tenant_id=actual.provenance.context.tenant_id, actor_id=review.reviewer
                ),
            ),
        )
        if not recomputed.passed or {
            metric.metric_id: metric.value for metric in recomputed.aggregates
        } != {metric.metric_id: metric.value for metric in evaluation.aggregates}:
            raise ValueError("Semantic review evaluation does not reproduce")
        counts.append(
            {
                "document_id": entry["document_id"],
                "entities": len(actual.entities),
                "claims": len(actual.assertions),
                "excluded_entities": sum(d.action == "exclude" for d in document.entities),
                "excluded_claims": sum(d.action == "exclude" for d in document.claims),
                "added_claims": len(document.additions),
                "added_entities": len(actual.entities)
                - sum(d.action == "retain" for d in document.entities),
                "reviewed_pages": len(document.reviewed_pages),
                "source_issues": len(document.source_issues),
            }
        )
    return {
        "id": review.id,
        "method": review.method,
        "reviewer": review.reviewer,
        "model": review.model,
        "documents": counts,
        "limitations": list(review.limitations),
        "recall": "not_exhaustive",
        "publication_approval": "unassessed",
    }


def load_product_extractions(
    bundle: str | Path, *, view: Literal["effective", "candidates", "needs_review"] = "effective"
) -> tuple[ExtractionResult, ...]:
    """Verify and load the effective knowledge view, preferring bound amendments.

    The immutable original extraction stays available at its original path. Use
    this loader to consume corrections without accidentally reading the raw view.
    """
    from .verification import _load, _path, verify_product

    root = Path(bundle).resolve()
    verify_product(root)
    manifest = _load(root / "manifest.json")
    if view not in {"effective", "candidates", "needs_review"}:
        raise ValueError("Unknown product extraction view")
    if view == "needs_review" and "structured_revision" not in manifest:
        raise ValueError("This product has no structured unresolved view")
    return tuple(
        ExtractionResult.model_validate(
            _load(
                _path(
                    root,
                    f"{entry['path']}/unresolved-extraction.json"
                    if view == "needs_review"
                    else f"{entry['path']}/extraction.json"
                    if view == "candidates"
                    else entry.get("knowledge_view", {}).get(
                        "extraction", f"{entry['path']}/extraction.json"
                    ),
                )
            )
        )
        for entry in manifest["documents"]
    )
