"""Local HTML and OOXML extraction with source-native locators; no rendering."""

import posixpath
from html.parser import HTMLParser
from typing import Any
from xml.etree import ElementTree as ET

from chunk_embed.identity import digest, identifier

from ..contracts import (
    ContentBlock,
    DocumentArtifact,
    EvidenceRegion,
    ParseQualityReport,
    ParserCapabilities,
    QualityFinding,
    TableArtifact,
    TableCell,
)
from ..errors import EvidenceIntegrityError, InputValidationError
from ..native import generation
from ..sources import OFFICE, safe_archive


def xml(archive, name):
    data = archive.read(name)
    if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        raise InputValidationError("Document XML declarations are not permitted")
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise InputValidationError("Malformed document XML") from exc


def local(tag):
    return tag.rsplit("}", 1)[-1]


def attr(node, key, default=None):
    return next((v for k, v in node.attrib.items() if local(k) == key), default)


def text_of(node):
    return "".join(n.text or "" for n in node.iter() if local(n.tag) in {"t", "delText"})


def visible_word_text(node, options):
    tag = local(node.tag)
    if tag in {"del", "moveFrom"} and not options.include_deleted_revisions:
        return ""
    if (
        tag == "r"
        and not options.include_hidden
        and any(
            local(c.tag) in {"vanish", "webHidden"}
            and attr(c, "val", "1").lower() not in {"0", "false", "off"}
            for props in node
            if local(props.tag) == "rPr"
            for c in props
        )
    ):
        return ""
    if tag in {"t", "delText"}:
        return node.text or ""
    if tag == "tab":
        return "\t"
    if tag in {"br", "cr"}:
        return "\n"
    return "".join(visible_word_text(child, options) for child in node)


def cell_position(address):
    import re

    match = re.fullmatch(r"([A-Za-z]+)([1-9][0-9]*)", address)
    if not match:
        raise EvidenceIntegrityError("Invalid worksheet cell address")
    column = 0
    for ch in match[1].upper():
        column = column * 26 + ord(ch) - 64
    return int(match[2]) - 1, column - 1


def relationship_parts(archive, path, relpath):
    if relpath not in archive.namelist():
        return {}
    return {
        attr(n, "Id"): posixpath.normpath(
            attr(n, "Target", "").lstrip("/")
            if attr(n, "Target", "").startswith("/")
            else posixpath.join(posixpath.dirname(path), attr(n, "Target", ""))
        )
        for n in xml(archive, relpath)
        if attr(n, "TargetMode") != "External"
    }


def build(items, source, options, engine, *, version="1", findings=()):
    gen = generation(source, options, engine, version)
    blocks: list[ContentBlock] = []
    evidence, tables = [], []
    path: list[str] = []
    for index, item in enumerate(items):
        cells = item.get("cells", [])
        text = item.get("text", "")
        if not text and not cells:
            continue
        bid, eid = identifier("block", gen, index), identifier("evidence", gen, index)
        locator = {"text_space": "engine_canonical", **item.get("locator", {})}
        precision = item.get("precision", "element")
        evidence.append(
            EvidenceRegion(
                evidence_id=eid,
                source_version_id=source.source_version_id,
                precision=precision,
                engine=engine,
                locator=locator,
            )
        )
        if item.get("kind") == "heading":
            level = item.get("level", 1)
            path = path[: level - 1] + [text]
        blocks.append(
            ContentBlock(
                block_id=bid,
                type=item.get("kind", "paragraph"),
                text=text,
                raw_text=text,
                reading_order=len(blocks),
                section_path=list(path),
                evidence_refs=[eid],
                policy_refs=list(source.policy_refs),
                extensions={"normalization": "identity", **item.get("extensions", {})},
            )
        )
        if cells:
            tid = identifier("table", bid)
            normalized = []
            table_refs = [eid]
            for cell in cells:
                values = {
                    k: v
                    for k, v in cell.items()
                    if k in {"row", "column", "text", "row_span", "column_span", "is_header"}
                }
                cid = identifier("cell-evidence", tid, values["row"], values["column"])
                evidence.append(
                    EvidenceRegion(
                        evidence_id=cid,
                        source_version_id=source.source_version_id,
                        precision=cell.get("precision", "cell"),
                        engine=engine,
                        locator={
                            "table_id": tid,
                            "row": values["row"],
                            "column": values["column"],
                            **cell.get("locator", {}),
                        },
                    )
                )
                table_refs.append(cid)
                normalized.append(TableCell(**values, evidence_refs=[cid]))
            tables.append(
                TableArtifact(
                    table_id=tid, block_id=bid, cells=normalized, evidence_refs=table_refs
                )
            )
    if not blocks:
        raise EvidenceIntegrityError("Document contains no supported visible content")
    return DocumentArtifact(
        schema_version="1.1",
        document_id=source.document_id,
        generation_id=gen,
        source=source,
        parser_id=engine,
        parser_version=version,
        config_digest=digest(options),
        blocks=blocks,
        evidence=evidence,
        tables=tables,
        quality=ParseQualityReport(
            status="partial" if any(f.severity == "error" for f in findings) else "complete",
            findings=list(findings),
        ),
        extensions={
            "source_text_space": "engine_canonical",
            "exclusions": {
                "notes": not options.include_notes,
                "comments": not options.include_comments,
                "hidden": not options.include_hidden,
                "deleted_revisions": not options.include_deleted_revisions,
            },
        },
    )


class _HTML(HTMLParser):
    def __init__(self, include_hidden=False):
        super().__init__(convert_charrefs=True)
        self.stack, self.items, self.current = [], [], []
        self.include_hidden = include_hidden
        self.kind, self.level, self.serial = "paragraph", 1, 0

    def flush(self):
        text = "".join(self.current).strip()
        if text:
            self.items.append(
                {
                    "text": text,
                    "kind": self.kind,
                    "level": self.level,
                    "locator": {"element_index": self.serial},
                }
            )
        self.current = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        hidden = tag in {"script", "style", "template"} or (
            not self.include_hidden
            and (
                "hidden" in attrs
                or "display:none" in attrs.get("style", "").replace(" ", "").lower()
            )
        )
        if tag in {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr"}:
            self.flush()
            self.serial += 1
            self.kind = (
                "heading"
                if tag.startswith("h") and len(tag) == 2
                else ("list_item" if tag == "li" else "paragraph")
            )
            self.level = int(tag[1]) if self.kind == "heading" else 1
        if tag not in {
            "br",
            "img",
            "meta",
            "link",
            "input",
            "hr",
            "source",
            "wbr",
            "area",
            "base",
            "embed",
            "param",
            "track",
            "col",
        }:
            self.stack.append((tag, hidden or any(s[1] for s in self.stack)))
        if tag == "br" and not any(s[1] for s in self.stack):
            self.current.append("\n")

    def handle_endtag(self, tag):
        if tag in {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr"}:
            self.flush()
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                self.stack = self.stack[:i]
                break

    def handle_data(self, data):
        if not any(s[1] for s in self.stack):
            self.current.append(data)


class NativeHTMLParser:
    capabilities = ParserCapabilities(
        engine_id="native_html",
        version="1",
        formats=["text/html"],
        readiness="ready",
        qualification="passed",
    )

    def parse(self, payload, source, options):
        try:
            parser = _HTML(options.include_hidden)
            parser.feed(payload.decode("utf-8"))
            parser.flush()
        except UnicodeDecodeError as exc:
            raise InputValidationError("HTML must be UTF-8") from exc
        return build(parser.items, source, options, "native_html")


class NativeOfficeParser:
    capabilities = ParserCapabilities(
        engine_id="native_office",
        version="1",
        formats=list(OFFICE.values()),
        tables=True,
        readiness="ready",
        qualification="passed",
    )

    def parse(self, payload, source, options):
        items: list[dict[str, Any]] = []
        findings: list[QualityFinding] = []
        with safe_archive(payload, options) as archive:
            if source.media_type == OFFICE["docx"]:
                self.docx(archive, options, items, findings)
            elif source.media_type == OFFICE["pptx"]:
                self.pptx(archive, options, items, findings)
            else:
                self.xlsx(archive, options, items, findings)
        if options.include_comments:
            findings.append(
                QualityFinding(
                    code="comments_unsupported",
                    severity="error",
                    message="Native Office comments require a supporting adapter",
                )
            )
        return build(items, source, options, "native_office", findings=findings)

    def docx(self, archive, options, items, findings):
        root = xml(archive, "word/document.xml")

        def walk(node, path):
            tag = local(node.tag)
            if tag == "del" and not options.include_deleted_revisions:
                return
            if not options.include_hidden and any(
                local(n.tag) == "vanish" and attr(n, "val", "1") not in {"0", "false"}
                for n in node
                if local(n.tag) == "rPr"
            ):
                return
            if tag == "p":
                value = visible_word_text(node, options)
                style = next(
                    (attr(n, "val", "") for n in node.iter() if local(n.tag) == "pStyle"), ""
                )
                heading = style.lower().startswith("heading")
                level = int(style[-1]) if heading and style[-1:].isdigit() else 1
                items.append(
                    {
                        "text": value,
                        "kind": "heading" if heading else "paragraph",
                        "level": level,
                        "locator": {"part": "word/document.xml", "element_path": path},
                    }
                )
                return
            if tag == "tbl":
                cells: list[dict[str, Any]] = []
                active: dict[int, dict[str, Any]] = {}
                for r, row in enumerate(c for c in node if local(c.tag) == "tr"):
                    col = int(
                        next(
                            (
                                attr(n, "val", "0")
                                for n in row.iter()
                                if local(n.tag) == "gridBefore"
                            ),
                            "0",
                        )
                    )
                    for cell in (c for c in row if local(c.tag) == "tc"):
                        span = int(
                            next(
                                (
                                    attr(n, "val", "1")
                                    for n in cell.iter()
                                    if local(n.tag) == "gridSpan"
                                ),
                                "1",
                            )
                        )
                        merge = next(
                            (
                                n
                                for p in cell
                                if local(p.tag) == "tcPr"
                                for n in p
                                if local(n.tag) == "vMerge"
                            ),
                            None,
                        )
                        if (
                            merge is not None
                            and attr(merge, "val", "continue") == "continue"
                            and col in active
                        ):
                            active[col]["row_span"] += 1
                        else:
                            value = "\n".join(
                                visible_word_text(p, options) for p in cell if local(p.tag) == "p"
                            )
                            item = {
                                "row": r,
                                "column": col,
                                "column_span": span,
                                "row_span": 1,
                                "text": value,
                                "locator": {
                                    "part": "word/document.xml",
                                    "element_path": path,
                                    "row": r,
                                    "column": col,
                                },
                            }
                            cells.append(item)
                            if merge is not None:
                                active[col] = item
                            else:
                                active.pop(col, None)
                        col += span
                        for _nested in (n for n in cell if local(n.tag) == "tbl"):
                            findings.append(
                                QualityFinding(
                                    code="nested_table",
                                    severity="error",
                                    message="Nested table requires explicit hierarchical table support",
                                )
                            )
                items.append(
                    {
                        "text": "\n".join(c["text"] for c in cells),
                        "kind": "table",
                        "cells": cells,
                        "locator": {"part": "word/document.xml", "element_path": path},
                    }
                )
                return
            for i, child in enumerate(node):
                walk(child, path + "/" + str(i))

        walk(root, "/0")
        if options.include_notes:
            for part in ("word/footnotes.xml", "word/endnotes.xml"):
                if part in archive.namelist():
                    for note in xml(archive, part):
                        if int(attr(note, "id", "0")) > 0:
                            items.append(
                                {
                                    "text": visible_word_text(note, options),
                                    "kind": "note",
                                    "locator": {"part": part, "note_id": attr(note, "id")},
                                }
                            )

    def pptx(self, archive, options, items, findings):
        def shapes(node, hidden=False):
            tag = local(node.tag)
            if tag in {"sp", "graphicFrame", "grpSp"}:
                hidden = hidden or any(
                    attr(c, "hidden", "0") in {"1", "true"}
                    for nv in node
                    if local(nv.tag) in {"nvSpPr", "nvGraphicFramePr", "nvGrpSpPr"}
                    for c in nv.iter()
                    if local(c.tag) == "cNvPr"
                )
                if tag != "grpSp":
                    yield node, hidden
                    return
            for child in node:
                yield from shapes(child, hidden)

        rels = relationship_parts(
            archive, "ppt/presentation.xml", "ppt/_rels/presentation.xml.rels"
        )
        root = xml(archive, "ppt/presentation.xml")
        for slide_index, entry in enumerate(n for n in root.iter() if local(n.tag) == "sldId"):
            rid = next((v for k, v in entry.attrib.items() if k.endswith("}id")), None)
            part = rels.get(rid)
            if part is None:
                raise EvidenceIntegrityError("Slide relationship is missing")
            slide = xml(archive, part)
            if attr(slide, "show", "1") == "0" and not options.include_hidden:
                continue
            for shape_index, (shape, hidden) in enumerate(shapes(slide)):
                if hidden and not options.include_hidden:
                    continue
                value = "\n".join(text_of(n) for n in shape.iter() if local(n.tag) == "p")
                cells = []
                for table in (n for n in shape.iter() if local(n.tag) == "tbl"):
                    for r, row in enumerate(c for c in table if local(c.tag) == "tr"):
                        for c, cell in enumerate(n for n in row if local(n.tag) == "tc"):
                            if attr(cell, "hMerge", "0") == "1" or attr(cell, "vMerge", "0") == "1":
                                continue
                            cells.append(
                                {
                                    "row": r,
                                    "column": c,
                                    "text": text_of(cell),
                                    "row_span": int(attr(cell, "rowSpan", "1")),
                                    "column_span": int(attr(cell, "gridSpan", "1")),
                                }
                            )
                items.append(
                    {
                        "text": value,
                        "kind": "table" if cells else "paragraph",
                        "cells": cells,
                        "precision": "slide",
                        "locator": {
                            "part": part,
                            "slide_number": slide_index + 1,
                            "shape_index": shape_index,
                            "order_basis": "source_z_order",
                        },
                    }
                )
            if options.include_notes:
                note_rels = relationship_parts(
                    archive,
                    part,
                    posixpath.dirname(part) + "/_rels/" + posixpath.basename(part) + ".rels",
                )
                for note_part in note_rels.values():
                    if "/notesSlides/" in note_part and note_part in archive.namelist():
                        items.append(
                            {
                                "text": text_of(xml(archive, note_part)),
                                "kind": "note",
                                "precision": "slide",
                                "locator": {"part": note_part, "slide_number": slide_index + 1},
                            }
                        )

    def xlsx(self, archive, options, items, findings):
        strings = []
        if "xl/sharedStrings.xml" in archive.namelist():
            strings = [text_of(n) for n in xml(archive, "xl/sharedStrings.xml")]
        rels = relationship_parts(archive, "xl/workbook.xml", "xl/_rels/workbook.xml.rels")
        for sheet in (n for n in xml(archive, "xl/workbook.xml").iter() if local(n.tag) == "sheet"):
            if attr(sheet, "state", "visible") != "visible" and not options.include_hidden:
                continue
            rid = next((v for k, v in sheet.attrib.items() if k.endswith("}id")), None)
            part = rels.get(rid)
            if part not in archive.namelist():
                raise EvidenceIntegrityError("Worksheet relationship is missing")
            root = xml(archive, part)
            cells, formulas = [], []
            hidden_columns = (
                [
                    (int(attr(n, "min")), int(attr(n, "max")))
                    for n in root.iter()
                    if local(n.tag) == "col" and attr(n, "hidden", "0") == "1"
                ]
                if not options.include_hidden
                else []
            )
            merges = []
            for merged in (n for n in root.iter() if local(n.tag) == "mergeCell"):
                start, end = attr(merged, "ref", "").split(":")
                r0, c0 = cell_position(start)
                r1, c1 = cell_position(end)
                if r1 < r0 or c1 < c0:
                    raise EvidenceIntegrityError("Invalid merged cell range")
                merges.append((r0, c0, r1, c1))
            for row in (n for n in root.iter() if local(n.tag) == "row"):
                if attr(row, "hidden", "0") == "1" and not options.include_hidden:
                    continue
                for cell in (c for c in row if local(c.tag) == "c"):
                    address = attr(cell, "r", "")
                    if not address:
                        raise EvidenceIntegrityError("Worksheet cell address missing")
                    row_number, column = cell_position(address)
                    if any(start <= column + 1 <= end for start, end in hidden_columns):
                        continue
                    merged = next(
                        (
                            m
                            for m in merges
                            if m[0] <= row_number <= m[2] and m[1] <= column <= m[3]
                        ),
                        None,
                    )
                    if merged and (row_number, column) != merged[:2]:
                        continue
                    value = next((n.text or "" for n in cell if local(n.tag) == "v"), "")
                    if attr(cell, "t") == "s":
                        value = strings[int(value)]
                    elif attr(cell, "t") == "inlineStr":
                        value = text_of(cell)
                    formula = next((n.text or "" for n in cell if local(n.tag) == "f"), None)
                    if formula is not None:
                        formulas.append(
                            {"cell": address, "formula": formula, "cached_value": value or None}
                        )
                        value = "=" + formula if not value else value
                    cells.append(
                        {
                            "row": row_number,
                            "column": column,
                            "row_span": merged[2] - merged[0] + 1 if merged else 1,
                            "column_span": merged[3] - merged[1] + 1 if merged else 1,
                            "text": value,
                            "locator": {
                                "part": part,
                                "sheet_id": attr(sheet, "sheetId"),
                                "cell": address,
                            },
                        }
                    )
            items.append(
                {
                    "kind": "table",
                    "text": "\n".join(c["text"] for c in cells),
                    "cells": cells,
                    "locator": {"part": part, "sheet_id": attr(sheet, "sheetId")},
                    "extensions": {
                        "formulas": formulas,
                        "values": "raw_or_last_cached_not_recalculated",
                    },
                }
            )
