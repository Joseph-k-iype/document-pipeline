"""Verify a portable product through hashes, SDK contracts and original evidence."""

from __future__ import annotations

import base64
import hashlib
import json
import math
from pathlib import Path
from typing import Any

from chunk_embed.conformance import validate_chunk_set
from document_parser import ParseResult
from entity_extract import ExtractionResult
from entity_extract.knowledge_evaluation import from_extraction
from entity_extract.projections import GraphRAGExport, ProjectionClient
from entity_extract.writing import validate_grounding
from knowledge_eval import EvaluationCase, EvaluationContext, EvaluationSuite, KnowledgeEvaluator
from knowledge_eval.builtin import processing_coverage, reference_integrity, source_span_fidelity
from knowledge_eval.contracts import Threshold
from knowledge_eval.export import load_report
from knowledge_sources import SourceChangeEvent

from knowledge_orchestrator.adapters import SourceRichChunkingResult
from knowledge_orchestrator.capture import encode


def _sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _path(root, relative):
    path = Path(relative)
    if path.is_absolute() or not path.parts or ".." in path.parts:
        raise ValueError("Artifact path must be relative and remain inside the product")
    candidate = root / path
    if not candidate.resolve().is_relative_to(root):
        raise ValueError("Artifact path escapes the product")
    current = root
    for part in path.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("Product artifacts must not depend on symlinks")
    return candidate


def _load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def verify_product(bundle: str | Path, *, source_dir: str | Path | None = None) -> dict[str, Any]:
    """Reload and deeply verify a completed product without any model calls.

    Optional ``source_dir`` additionally matches every original input byte and
    source key. Returned counts and structural evaluation establish fidelity and
    internal consistency, not semantic truth, recall or publication approval.
    Raises ValueError (or a typed SDK validation error) on invalid artifacts.
    """
    root = Path(bundle).resolve()
    if any(path.is_symlink() for path in root.rglob("*")):
        raise ValueError("Product artifacts must not depend on symlinks")
    if not (root / "manifest.json").is_file():
        raise ValueError("Completed product manifest is missing")
    manifest = _load(root / "manifest.json")
    if "schema_validation" not in manifest and any(
        str(a.get("path", "")).startswith("schema/") for a in manifest.get("artifacts", [])
    ):
        raise ValueError("Schema validation protocol marker is missing")
    if manifest.get("schema_version") != "1.0" or not manifest.get("documents"):
        raise ValueError("Unsupported or empty product manifest")
    if manifest.get("mode") not in {"local", "live"} or manifest.get("fixture_providers") != (
        manifest["mode"] == "local"
    ):
        raise ValueError("Product execution mode and fixture markers differ")
    declared = set()
    for artifact in manifest["artifacts"]:
        relative = artifact["path"]
        path = _path(root, relative)
        if relative in declared or relative == "manifest.json":
            raise ValueError("Duplicate or invalid manifest artifact")
        if not path.is_file() or _sha(path) != artifact["sha256"]:
            raise ValueError("Artifact checksum mismatch: " + relative)
        declared.add(relative)
    present = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    if present != declared | {"manifest.json"}:
        raise ValueError("Product contains unlisted or missing artifacts")
    original = Path(source_dir).resolve() if source_dir is not None else None
    documents = []
    source_keys, document_ids, run_ids = set(), set(), set()
    for entry in manifest["documents"]:
        base = _path(root, entry["path"])
        if (
            entry["document_id"] in document_ids
            or entry["run_id"] in run_ids
            or entry["source_key"] in source_keys
        ):
            raise ValueError("Product document, run or source identities are duplicated")
        document_ids.add(entry["document_id"])
        run_ids.add(entry["run_id"])
        source_keys.add(entry["source_key"])
        required = (
            "source.bin",
            "source-event.json",
            "parsed.json",
            "chunks.json",
            "embeddings.json",
            "extraction.json",
            "evaluation.json",
            "graphrag.json",
            "update.json",
            "orchestration.json",
            "lineage.json",
        )
        if any((base / name).relative_to(root).as_posix() not in declared for name in required):
            raise ValueError("Document is missing a required declared artifact")
        event = SourceChangeEvent.model_validate(_load(base / "source-event.json"))
        if event.artifact is None:
            raise ValueError("Captured source event has no artifact")
        if event.document_id != entry["document_id"] or event.key != entry["source_key"]:
            raise ValueError("Source event differs from manifest identity")
        if (
            _sha(base / "source.bin") != event.artifact.sha256
            or (base / "source.bin").stat().st_size != event.artifact.size_bytes
        ):
            raise ValueError("Captured source differs from immutable source event")
        if original is not None and _sha(_path(original, event.key)) != event.artifact.sha256:
            raise ValueError("Exported source differs from original input")
        parsed = ParseResult.model_validate(_load(base / "parsed.json"))
        chunks = SourceRichChunkingResult.model_validate(_load(base / "chunks.json"))
        if (
            parsed.document.document_id != event.document_id
            or parsed.document.source.sha256 != event.artifact.sha256
            or parsed.document.source.byte_size != event.artifact.size_bytes
        ):
            raise ValueError("Parsed document differs from immutable source identity")
        if chunks.source_status != parsed.document.quality.status:
            raise ValueError("Chunk source quality differs from parsed source")
        raw_chunks = _load(base / "chunks.json")
        if "source_findings" in raw_chunks and list(raw_chunks["source_findings"]) != [
            f.model_dump(mode="json") for f in parsed.document.quality.findings
        ]:
            raise ValueError("Chunk source findings differ from parsed source")
        if "source_pages_complete" in raw_chunks and chunks.source_pages_complete != all(
            p.status == "accepted" for p in parsed.document.pages
        ):
            raise ValueError("Chunk source page completeness differs from parsed source")
        source = parsed.to_chunk_document()
        if chunks.source_document != source:
            raise ValueError("Chunk source differs from parsed document")
        validate_chunk_set(
            source, chunks.chunk_set, options=chunks.resolved_config.legacy_options()
        ).raise_for_errors()
        embedded = _load(base / "embeddings.json")
        ids = [c.chunk_id for c in chunks.chunk_set.chunks]
        if (
            len(embedded["vectors"]) != len(ids)
            or [i["chunk_id"] for i in embedded["items"]] != ids
        ):
            raise ValueError("Vectors do not map to the original ordered chunks")
        dimensions = embedded.get("dimensions") or embedded["profile"]["dimensions"]
        if not ids or not isinstance(dimensions, int) or dimensions <= 0:
            raise ValueError("Embedding shape is missing")
        for vector in embedded["vectors"]:
            if len(vector) != dimensions or any(
                not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v)
                for v in vector
            ):
                raise ValueError("Embedding dimension or numeric value is invalid")
        result = ExtractionResult.model_validate(_load(base / "extraction.json"))
        if (
            result.document != source
            or result.state != "complete"
            or not result.assertions
            or not result.entities
        ):
            raise ValueError("Extraction is incomplete or belongs to another source")
        validate_grounding(result)
        projected = GraphRAGExport.model_validate(_load(base / "graphrag.json"))
        restored = ProjectionClient().import_graphrag(projected, source=result.document)
        if restored != result:
            raise ValueError("GraphRAG projection does not round-trip the extraction")
        evaluation = load_report(base / "evaluation.json")
        snapshot = from_extraction(result)
        if (
            evaluation.status != "complete"
            or not evaluation.passed
            or len(evaluation.cases) != 1
            or evaluation.cases[0].snapshot != snapshot
        ):
            raise ValueError("Evaluation is failed, incomplete or stale")
        if (
            evaluation.provenance.execution.context.parent_run_id
            != result.provenance.context.run_id
            or entry["evaluation_id"] != evaluation.id
        ):
            raise ValueError("Evaluation producer lineage differs")
        metrics = (reference_integrity(), source_span_fidelity(), processing_coverage())
        recomputed = KnowledgeEvaluator(
            EvaluationSuite(
                metrics=metrics,
                thresholds=tuple(
                    Threshold(metric_id=m.definition.id, minimum=1.0) for m in metrics
                ),
            )
        ).evaluate(
            [EvaluationCase(id=result.id, snapshot=snapshot)],
            context=EvaluationContext(
                tenant_id=snapshot.tenant_id,
                workspace_id=snapshot.workspace_id,
                corpus_id=snapshot.corpus_id,
                parent_run_id=result.provenance.context.run_id,
            ),
        )
        if not recomputed.passed or {a.metric_id: a.value for a in recomputed.aggregates} != {
            a.metric_id: a.value for a in evaluation.aggregates
        }:
            raise ValueError("Structural evaluation does not reproduce")
        run = _load(base / "orchestration.json")
        report = run["report"]
        if run["captures"] != report["captures"] or run["provenance"] != report["provenance"]:
            raise ValueError("Run capture or provenance inventory differs from its report")
        capture_ids = {
            capture["artifact"]["id"] for capture in run["captures"] if capture.get("artifact")
        }
        if set(run["payloads"]) != capture_ids:
            raise ValueError("Captured payload inventory is incomplete or contains extras")
        if (
            report["run_id"] != entry["run_id"]
            or report["execution_status"] != "complete"
            or report["capture_status"] != "complete"
        ):
            raise ValueError("Orchestration is incomplete or belongs to another run")
        for capture in run["captures"]:
            artifact = capture.get("artifact")
            if artifact:
                payload = run["payloads"].get(artifact["id"])
                if artifact["id"] not in run["payloads"]:
                    raise ValueError("Referenced captured payload is missing")
                raw = (
                    base64.b64decode(payload["$bytes"], validate=True)
                    if isinstance(payload, dict) and set(payload) == {"$bytes"}
                    else encode(payload)
                )
                if (
                    len(raw) != artifact["size_bytes"]
                    or hashlib.sha256(raw).hexdigest() != artifact["sha256"]
                ):
                    raise ValueError("Captured payload integrity mismatch")
        source_captures = [
            c for c in run["captures"] if c["kind"] == "source" and c.get("artifact")
        ]
        if len(source_captures) != 1:
            raise ValueError("Original run source capture is missing or duplicated")
        source_payload = run["payloads"][source_captures[0]["artifact"]["id"]]
        if (
            not isinstance(source_payload, dict)
            or set(source_payload) != {"$bytes"}
            or base64.b64decode(source_payload["$bytes"], validate=True)
            != (base / "source.bin").read_bytes()
        ):
            raise ValueError("Original run capture differs from exported source bytes")
        configurations = [
            run["payloads"][c["artifact"]["id"]]
            for c in run["captures"]
            if c["kind"] == "configuration" and c.get("artifact")
        ]
        if len(configurations) != 1 or configurations[0]["product"]["id"] != manifest["product_id"]:
            raise ValueError("Product identity differs from captured workflow configuration")
        annotations = configurations[0]["product"].get("annotations", {})
        observed_mode = annotations.get("execution_mode") or (
            "live" if any(c["kind"] == "request.http" for c in run["captures"]) else "local"
        )
        if observed_mode != manifest["mode"]:
            raise ValueError("Product mode differs from execution evidence")
        for producer in (
            parsed.provenance.context,
            chunks.provenance.context,
            result.provenance.context,
        ):
            if (
                producer.tenant_id != event.tenant_id
                or producer.workspace_id != event.workspace_id
                or producer.corpus_id != event.corpus_id
            ):
                raise ValueError("Producer scope differs from captured source scope")
        for port, filename in (
            ("parse.result", "parsed.json"),
            ("chunk.result", "chunks.json"),
            ("embed.result", "embeddings.json"),
            ("extract.result", "extraction.json"),
        ):
            ref = report["selected"]["outputs"][port]
            if run["payloads"].get(ref["id"]) != _load(base / filename):
                raise ValueError("Export differs from the selected orchestration output")
        update = _load(base / "update.json")
        if (
            update["state"] != "staged"
            or update["run_id"] != entry["run_id"]
            or entry["acknowledgement"]["run_id"] != entry["run_id"]
        ):
            raise ValueError("Staging and acknowledgement identities differ")
        expected_receipt = {
            "run_id": entry["run_id"],
            "update_id": update["update_id"],
            "evaluation_id": evaluation.id,
            "bundle_path": entry["path"],
        }
        if "schema_validation" in manifest:
            expected_receipt["schema_validation_id"] = manifest["schema_validation"][
                "validation_id"
            ]
        if (
            entry["acknowledgement"] != expected_receipt
            or update["document_id"] != entry["document_id"]
        ):
            raise ValueError("Acknowledgement receipt differs from exported processing outcome")
        lineage = _load(base / "lineage.json")
        grounding = [
            run["payloads"][capture["artifact"]["id"]]
            for capture in run["captures"]
            if capture["kind"] == "grounding.alignment" and capture.get("artifact")
        ]
        rejected_entities = sum(len(item.get("rejected_entity_ids", [])) for item in grounding)
        rejected_assertions = sum(
            len(item.get("rejected_assertion_indices", [])) for item in grounding
        )
        documents.append(
            {
                "source": event.key,
                "document_id": event.document_id,
                "run_id": entry["run_id"],
                "pages": len(parsed.document.pages),
                "chunks": len(ids),
                "vectors": len(ids),
                "dimensions": dimensions,
                "entities": len(result.entities),
                "claims": len(result.assertions),
                "windows": len(result.coverage),
                "extraction_model": result.model,
                "embedding_model": embedded.get("model") or embedded["profile"]["model"],
                "provider_attempts": report["provider_attempts"],
                "usage": report["usage"],
                "lineage_truncated": lineage.get("truncated", False),
                "source_sha256": event.artifact.sha256,
                "rejected_model_entities": rejected_entities,
                "rejected_model_claims": rejected_assertions,
            }
        )
    if original is not None:
        inputs = {
            p.relative_to(original).as_posix()
            for p in original.rglob("*")
            if p.is_file() and not p.is_symlink()
        }
        if inputs != source_keys:
            raise ValueError("Product does not cover the complete original source directory")
    if not _load(root / "audit.json") or not _load(root / "observations.json"):
        raise ValueError("Product audit or monitoring evidence is missing")
    review = None
    structured = None
    if "structured_revision" in manifest:
        if manifest["structured_revision"] != "structured-v1" or "semantic_review" in manifest:
            raise ValueError("Unsupported or ambiguous structured product policy")
        from .structured import verify_structured

        structured = verify_structured(root, manifest)
    elif "semantic_review" in manifest:
        from .reviews import verify_review

        review = verify_review(root, manifest)
    elif any("knowledge_view" in entry for entry in manifest["documents"]):
        raise ValueError("Knowledge view requires a bound semantic review")
    from .schema import verify_schema

    shacl = verify_schema(root, manifest)
    return {
        "shacl": shacl,
        **({"review": review} if review else {}),
        **({"structured": structured} if structured is not None else {}),
        "status": "verified",
        "product_id": manifest["product_id"],
        "mode": manifest["mode"],
        "document_count": len(documents),
        "artifact_count": len(declared),
        "documents": documents,
        "evaluation_status": "passed_structural_checks",
        "semantic_quality": "structured_fixture_checks"
        if structured is not None and manifest.get("fixture_providers")
        else "structured_model_assessed"
        if structured is not None
        else "model_assisted_review_with_known_limits"
        if review
        else "unassessed",
    }
