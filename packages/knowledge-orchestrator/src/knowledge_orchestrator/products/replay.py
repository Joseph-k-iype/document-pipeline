"""Rebuild reviewed exports from captured provider responses without new calls."""

import shutil
from pathlib import Path

from entity_extract import ExtractionResult
from entity_extract.source_review import replay_source_review

from .builder import reserve_output, write_json
from .review_context import ISSUE_POLICY, review_document
from .reviews import _prepare_review, _write_review_views
from .verification import _load, _sha, verify_product


def replay_product_review(bundle: str | Path, output: str | Path) -> dict:
    """Apply the current export policy to a verified automatic review recording.

    Original sources, processing receipts and provider responses remain intact.
    No source acknowledgement or provider request is issued during replay.
    """
    root, destination = Path(bundle).resolve(), Path(output).resolve()
    if root == destination or destination.is_relative_to(root) or root.is_relative_to(destination):
        raise ValueError("Replay output must be separate from its original bundle")
    verify_product(root)
    manifest = _load(root / "manifest.json")
    if "automatic_review" not in manifest:
        raise ValueError("Bundle has no automatic review recording")
    automatic = _load(root / manifest["automatic_review"])
    review = _load(root / manifest["semantic_review"])
    documents = []
    for entry in manifest["documents"]:
        original_path = root / entry["path"] / "extraction.json"
        original = ExtractionResult.model_validate(_load(original_path))
        recorded = next(
            d for d in automatic["documents"] if d["document_id"] == entry["document_id"]
        )
        reviewed = replay_source_review(
            original, recorded["provider_calls"], config=automatic["config"]
        )
        documents.append(
            review_document(
                reviewed,
                original,
                _sha(original_path),
                _load(root / entry["path"] / "parsed.json"),
                issue_policy=ISSUE_POLICY,
            )
        )
    automatic["issue_policy"] = ISSUE_POLICY
    review["documents"] = documents
    note = "Model consistency comments remain candidates in provider traces; exported source issues contain reproducible numeric observations and parser findings only."
    if note not in review["limitations"]:
        review["limitations"].append(note)
    validated, amended = _prepare_review(root, manifest, review)
    with reserve_output(destination):
        if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
            raise ValueError("Replay destination must be absent or empty")
        shutil.copytree(root, destination, dirs_exist_ok=True)
        (destination / "manifest.json").unlink()
        write_json(destination / manifest["automatic_review"], automatic)
        _write_review_views(destination, manifest, validated, amended)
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
