"""Automatic source review composed before product publication/acknowledgement."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from uuid import uuid4

from entity_extract import ExtractionResult
from entity_extract.providers import HTTPCompletionProvider
from entity_extract.source_review import SYSTEM, SourceReviewClient

from .builder import write_json
from .review_context import ISSUE_POLICY, review_document
from .reviews import _prepare_review, _write_review_views
from .verification import _load


def review_product_outputs(output, manifest, config, *, allow_remote, on_event=None):
    if not allow_remote:
        raise PermissionError("Automatic live review requires explicit remote consent")
    provider = HTTPCompletionProvider(**config.completion.model_dump())
    reviewer = SourceReviewClient(
        provider=provider, config=config.automatic_review, allow_remote=True, on_event=on_event
    )
    review_id = "automatic-source-review-" + uuid4().hex
    documents, records = [], []
    for entry in manifest["documents"]:
        path = output / entry["path"] / "extraction.json"
        original = ExtractionResult.model_validate(_load(path))
        try:
            reviewed = reviewer.review(original)
        except Exception:
            records.append(
                {
                    "document_id": entry["document_id"],
                    "original_result_id": original.id,
                    "model": config.completion.model,
                    "provider_calls": getattr(reviewer, "last_calls", []),
                    "status": "failed",
                }
            )
            write_json(
                output / "automatic-review.json",
                {
                    "revision": reviewer.revision,
                    "review_id": review_id,
                    "system": SYSTEM,
                    "config": reviewer.config,
                    "issue_policy": ISSUE_POLICY,
                    "documents": records,
                },
            )
            raise
        parsed = _load(output / entry["path"] / "parsed.json")
        document = review_document(
            reviewed,
            original,
            hashlib.sha256(path.read_bytes()).hexdigest(),
            parsed,
            issue_policy=ISSUE_POLICY,
        )
        documents.append(document)
        records.append(
            {
                "document_id": entry["document_id"],
                "original_result_id": original.id,
                "model": reviewed.model,
                "provider_calls": reviewed.provider_calls,
                "status": "complete",
            }
        )
        # Persist evidence as each document finishes; failed review has no final
        # manifest and no source acknowledgement, but diagnostic calls survive.
        write_json(
            output / "automatic-review.json",
            {
                "revision": reviewer.revision,
                "review_id": review_id,
                "system": SYSTEM,
                "config": reviewer.config,
                "issue_policy": ISSUE_POLICY,
                "documents": records,
            },
        )
    review = {
        "id": review_id,
        "reviewer": "automatic-source-review",
        "reviewed_at": datetime.now(UTC),
        "method": "model_assisted_source_review",
        "model": config.completion.model,
        "limitations": [
            "Automatic entity/claim review and per-page coverage selection, assisted by the configured model; not human expert approval.",
            "Source-selected tables and numbered statements preserve original wording, hypotheses and numeric context. Sources may themselves be wrong or inconsistent.",
            "Every original item and represented page is reviewed; this is not an exhaustive gold reference and does not establish global precision or recall.",
            "Local OCR and geometric script normalization preserve additional PDF content but do not formally verify diagrams, recognition or scientific proofs.",
            "The same configured completion model performs extraction and review; deterministic checks supplement its decisions. Remaining source issues require adjudication.",
            "The default source_reports policy exports attributed complete source statements; original normalized relations remain candidates, not certified facts.",
            "Model consistency comments remain candidates in provider traces; exported source issues contain reproducible numeric observations and parser findings only.",
        ],
        "documents": documents,
    }
    validated, amended = _prepare_review(output, manifest, review)
    _write_review_views(output, manifest, validated, amended)
    manifest["automatic_review"] = "automatic-review.json"
