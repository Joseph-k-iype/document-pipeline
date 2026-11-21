"""Anydoc typed Office model. Hosted Markdown/PDF conversion is never invoked."""

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as installed_version
from typing import Any

from chunk_embed.identity import digest, identifier

from ..contracts import ParserCapabilities
from ..errors import EngineUnavailableError, EvidenceIntegrityError
from ..sources import OFFICE, safe_archive
from .formats import attr, build, local, xml


def value(obj, key, default=None):
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


def inline_text(inlines):
    out = []
    for item in inlines or ():
        kind = value(item, "kind")
        if kind in {"text", "math"}:
            out.append(value(item, "text", "") or "")
        elif kind == "line_break":
            out.append("\n")
        elif kind == "link":
            out.append(inline_text(value(item, "content", ())))
        elif kind == "image":
            out.append(value(item, "alt", "") or "")
        elif kind == "checkbox":
            out.append("[x]" if value(item, "checked") else "[ ]")
    return "".join(out)


def block_text(blocks):
    return "\n".join(
        value(b, "text")
        or inline_text(value(b, "content", ()))
        or block_text(value(b, "blocks", ()))
        for b in blocks
    )


def normalize_anydoc(document, source, config, *, version):
    items: list[dict[str, Any]] = []
    assets = [
        {
            "asset_ref": identifier(
                "anydoc-asset", source.source_version_id, value(asset, "id", i)
            ),
            "upstream_asset_id": value(asset, "id", i),
            "media_type": value(asset, "media_type"),
            "origin_part": value(asset, "origin_part"),
            "content_sha256": digest(value(asset, "data"))
            if isinstance(value(asset, "data"), bytes)
            else None,
        }
        for i, asset in enumerate(value(document, "assets", ()))
    ]

    def asset_refs(inlines):
        refs = []
        for inline in inlines or ():
            image = value(inline, "source")
            if value(inline, "kind") == "image" and value(image, "kind") == "asset":
                index = value(image, "asset_id")
                match = next((a for a in assets if a["upstream_asset_id"] == index), None)
                if match is None:
                    raise EvidenceIntegrityError("Anydoc inline asset reference does not resolve")
                refs.append(match["asset_ref"])
            refs.extend(asset_refs(value(inline, "content", ())))
        return refs

    def walk(blocks, path, context=None):
        for index, block in enumerate(blocks):
            location = path + [index]
            kind = value(block, "kind")
            locator = {
                "text_space": "engine_canonical",
                "parser_output_path": location,
                "source_locator_precision": "document",
            }
            if kind == "table":
                table = value(block, "table")
                cells = []
                for r, row in enumerate(value(table, "grid", ())):
                    for c, slot in enumerate(row):
                        if value(slot, "kind") == "covered":
                            continue
                        cell = value(slot, "cell")
                        if cell is None:
                            continue
                        cells.append(
                            {
                                "row": r,
                                "column": c,
                                "text": block_text(value(cell, "blocks", ())),
                                "row_span": value(cell, "row_span", 1),
                                "column_span": value(cell, "col_span", 1),
                                "is_header": r < value(table, "header_rows", 0),
                                "precision": "document",
                                "locator": {
                                    "source_locator_precision": "document",
                                    "parser_output_path": location + [r, c],
                                },
                            }
                        )
                items.append(
                    {
                        "kind": "table",
                        "text": "\n".join(c["text"] for c in cells),
                        "cells": cells,
                        "precision": "document",
                        "locator": locator,
                    }
                )
            elif kind == "list":
                listing = value(block, "list")
                for ordinal, li in enumerate(value(listing, "items", ())):
                    walk(
                        value(li, "blocks", ()),
                        location + ["items", ordinal],
                        {
                            "list_marker": value(listing, "marker"),
                            "list_start": value(listing, "start", 1),
                            "list_ordinal": ordinal,
                            "marker_label": value(li, "marker_label"),
                        },
                    )
            elif kind == "block_quote":
                walk(value(block, "blocks", ()), location, context)
            else:
                items.append(
                    {
                        "kind": "list_item"
                        if context and "list_ordinal" in context and kind == "paragraph"
                        else kind
                        if kind in {"heading", "paragraph", "code_block", "math"}
                        else "paragraph",
                        "text": value(block, "text") or inline_text(value(block, "content", ())),
                        "level": value(block, "level", 1) or 1,
                        "precision": "document",
                        "locator": locator,
                        "extensions": {
                            **(context or {}),
                            "asset_refs": asset_refs(value(block, "content", ())),
                        },
                    }
                )

    walk(value(document, "blocks", ()), [])
    if config.include_notes:
        for index, note in enumerate(value(document, "notes", ())):
            walk(
                value(note, "blocks", ()),
                ["notes", index],
                {"note_id": value(note, "id"), "note_kind": value(note, "kind")},
            )
    result = build(items, source, config, "anydoc_native", version=version)
    return result.model_copy(
        update={
            "extensions": {
                **result.extensions,
                "source_locator_precision": "document",
                "asset_count": len(value(document, "assets", ())),
                "assets": assets,
                "normalization": "upstream_resolved_presentation_not_original_byte_offsets",
            }
        }
    )


class AnydocParser:
    requires_offline_sandbox = True

    def __init__(self, *, qualification=None):
        if qualification is not None:
            raise EvidenceIntegrityError("Qualification requires a verified ParserProfile manifest")
        try:
            version = installed_version("firecrawl-anydoc")
        except PackageNotFoundError:
            version = "not_installed"
        self.capabilities = ParserCapabilities(
            engine_id="anydoc_native",
            version=version,
            formats=list(OFFICE.values()),
            tables=True,
            available=version != "not_installed",
            qualification="pending",
            readiness="configured",
        )

    def parse(self, payload, source, options):
        if source.media_type not in OFFICE.values():
            raise EngineUnavailableError("Anydoc canonical PDF parsing is unsupported")
        if options.required_precision not in {"document"} or options.require_regions:
            raise EvidenceIntegrityError(
                "Anydoc cannot establish original Office element/slide/cell coordinates"
            )
        if options.include_comments or options.include_hidden or options.include_deleted_revisions:
            raise EvidenceIntegrityError("Anydoc cannot establish requested inclusion policy")
        with safe_archive(payload, options) as archive:
            # Upstream typed output lacks these source inclusion controls. Refuse
            # files whose visible/final policy cannot be established.
            for name in archive.namelist():
                if name.endswith(".xml") and name.startswith(
                    ("word/", "ppt/slides/", "xl/worksheets/", "xl/workbook")
                ):
                    for node in xml(archive, name).iter():
                        tag = local(node.tag)
                        if source.media_type == OFFICE["docx"] and (
                            (tag in {"del", "moveFrom"} and not options.include_deleted_revisions)
                            or (
                                tag in {"vanish", "webHidden"}
                                and attr(node, "val", "1").lower() not in {"0", "false", "off"}
                            )
                        ):
                            raise EvidenceIntegrityError(
                                "Anydoc cannot establish final/visible revision policy"
                            )
                        if not options.include_hidden and (
                            attr(node, "hidden", "0") == "1"
                            or attr(node, "state", "visible") != "visible"
                            or (tag == "sld" and attr(node, "show", "1") == "0")
                        ):
                            raise EvidenceIntegrityError(
                                "Anydoc cannot establish hidden-content exclusion"
                            )
            if source.media_type == OFFICE["pptx"] and not options.include_notes:
                notes = [
                    n
                    for n in archive.namelist()
                    if n.startswith("ppt/notesSlides/notesSlide") and n.endswith(".xml")
                ]
                if any(
                    any(
                        local(e.tag) == "t" and (e.text or "").strip()
                        for e in xml(archive, n).iter()
                    )
                    for n in notes
                ):
                    raise EvidenceIntegrityError(
                        "Anydoc includes presentation notes; select a note-aware native adapter"
                    )
            if source.media_type == OFFICE["xlsx"] and any(
                b"<f" in archive.read(n)
                for n in archive.namelist()
                if n.startswith("xl/worksheets/") and n.endswith(".xml")
            ):
                raise EvidenceIntegrityError(
                    "Anydoc cannot preserve source formula/cached-value separation"
                )
        try:
            import anydoc

            # Native typed API has no hosted OCR option and never invokes Markdown fallback.
            result = anydoc.to_document(payload)
        except ImportError as exc:
            raise EngineUnavailableError("Install document-parser[anydoc]") from exc
        except Exception as exc:
            if type(exc).__name__ == "NeedsOcrError":
                raise EngineUnavailableError("Local OCR-capable parser required") from exc
            raise
        return normalize_anydoc(result, source, options, version=self.capabilities.version)
