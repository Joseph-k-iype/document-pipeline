"""Explicitly configured structured engines and their CIR normalization seam.

No engine is instantiated and no model is downloaded by importing this module.
Coordinates passed here are engine displayed-page coordinates. Callers whose
engine emits unrotated coordinates must transform them before normalization.
The original engine coordinates remain in each evidence locator.
"""

import io
from html.parser import HTMLParser

from ..contracts import (
    ContentBlock,
    DocumentArtifact,
    EvidenceRegion,
    Page,
    ParseQualityReport,
    ParserCapabilities,
    QualityFinding,
    TableArtifact,
    TableCell,
)
from ..errors import EngineUnavailableError, EvidenceIntegrityError, ParserError, ResourceLimitError
from ..identity import digest, identifier
from ..native import generation


def _table_text(cells):
    rows: dict[int, list[TableCell]] = {}
    for cell in cells:
        rows.setdefault(cell.row, []).append(cell)
    return "\n".join(
        "\t".join(c.text for c in sorted(row, key=lambda c: c.column))
        for _, row in sorted(rows.items())
    )


def _finish(items, source, options, engine, version, pages):
    if len(pages) > options.max_pages:
        raise ResourceLimitError("Structured parser exceeds page budget")
    gen = generation(source, options, engine, version)
    blocks: list[ContentBlock] = []
    evidence: list[EvidenceRegion] = []
    tables: list[TableArtifact] = []
    findings: list[QualityFinding] = []
    section: list[str] = []
    for index, item in enumerate(items):
        text = item["text"]
        if not text and not item.get("cells"):
            continue
        bid = identifier("block", gen, index, item.get("ref"), text)
        refs = []
        for j, prov in enumerate(item.get("provenance", [])):
            number = prov.get("page")
            if number is None or number not in pages:
                continue
            bbox = prov.get("bbox")
            if bbox:
                width, height = pages[number]
                if bbox[0] < 0 or bbox[1] < 0 or bbox[2] > width + 0.5 or bbox[3] > height + 0.5:
                    raise EvidenceIntegrityError("Engine region lies outside the displayed page")
            eid = identifier("ev", bid, j)
            evidence.append(
                EvidenceRegion(
                    evidence_id=eid,
                    source_version_id=source.source_version_id,
                    page_number=number,
                    precision="region" if bbox else "page",
                    bbox=tuple(bbox) if bbox else None,
                    coordinate_system="displayed_top_left_pdf_points" if bbox else None,
                    locator={
                        "engine_locator": prov.get("original", {}),
                        "coordinate_transform": prov.get("transform", "identity"),
                        "text_space": "engine_canonical",
                    },
                    engine=engine,
                )
            )
            refs.append(eid)
        if not refs:
            if source.media_type == "application/pdf":
                raise EvidenceIntegrityError("PDF element has no verified page provenance")
            eid = identifier("ev", bid)
            evidence.append(
                EvidenceRegion(
                    evidence_id=eid,
                    source_version_id=source.source_version_id,
                    precision="text",
                    locator={"element_index": index, "text_space": "engine_canonical"},
                    engine=engine,
                )
            )
            refs = [eid]
        kind = item["kind"]
        if kind == "heading":
            level = item.get("level", 1)
            section = section[: max(0, level - 1)] + [text]
        blocks.append(
            ContentBlock(
                block_id=bid,
                type=kind,
                text=text,
                raw_text=item.get("original_text", text),
                reading_order=len(blocks),
                page_number=item.get("provenance", [{}])[0].get("page")
                if item.get("provenance")
                else None,
                parent_section_id=identifier("section", gen, section) if section else None,
                section_path=list(section),
                evidence_refs=refs,
                policy_refs=source.policy_refs,
                extensions={
                    "normalization": "identity"
                    if item.get("original_text", text) == text
                    else "engine_normalized; original-offset-map-unavailable",
                    "engine_ref": item.get("ref"),
                    "engine_label": item.get("engine_label"),
                },
            )
        )
        if item.get("cells"):
            cells = [TableCell(**{**c, "evidence_refs": refs}) for c in item["cells"]]
            tables.append(
                TableArtifact(
                    table_id=identifier("table", bid),
                    block_id=bid,
                    cells=cells,
                    evidence_refs=refs,
                    caption=item.get("caption", ""),
                    units=item.get("units"),
                )
            )
        if item.get("table_unstructured"):
            findings.append(
                QualityFinding(
                    code="table_structure_missing",
                    severity="error",
                    message="Engine returned a table without exact cell structure",
                )
            )
    if not blocks:
        raise ParserError("Structured engine returned no usable blocks")
    if options.require_regions and any(e.precision != "region" for e in evidence):
        raise EvidenceIntegrityError(
            "Strict region profile requires actual regions for every block"
        )
    if options.require_tables and any(item.get("table_unstructured") for item in items):
        raise EvidenceIntegrityError("Strict table profile cannot accept unstructured table text")
    covered = {e.page_number for e in evidence}
    for number in sorted(set(pages) - covered):
        findings.append(
            QualityFinding(
                code="uncovered_page",
                severity="error",
                message="Page has no evidenced content; review blank/scanned pages",
                page_number=number,
            )
        )
    return DocumentArtifact(
        document_id=source.document_id,
        generation_id=gen,
        source=source,
        parser_id=engine,
        parser_version=version,
        config_digest=digest(options),
        pages=[
            Page(
                page_number=n,
                width_pt=w,
                height_pt=h,
                status="accepted" if n in covered else "review_required",
            )
            for n, (w, h) in sorted(pages.items())
        ],
        blocks=blocks,
        tables=tables,
        evidence=evidence,
        quality=ParseQualityReport(status="partial" if findings else "complete", findings=findings),
        extensions={"normalization_contract": "displayed-page-v1"},
    )


def normalize_docling(export, source, options, *, version):
    pages = {
        int(n): (float(p["size"]["width"]), float(p["size"]["height"]))
        for n, p in export.get("pages", {}).items()
    }
    lookup = {
        item["self_ref"]: item
        for group in ["texts", "tables", "pictures", "groups"]
        for item in export.get(group, [])
        if "self_ref" in item
    }
    ordered = []
    seen = set()

    def walk(ref):
        if ref in seen:
            return
        seen.add(ref)
        item = lookup.get(ref)
        if item is None:
            raise EvidenceIntegrityError("Docling reading order refers to a missing element")
        if item.get("label") not in ["list", "section", "group"]:
            ordered.append(item)
        for child in item.get("children", []):
            walk(child["$ref"])

    for child in export.get("body", {}).get("children", []):
        walk(child["$ref"])
    if not ordered:
        raise EvidenceIntegrityError("Docling export lacks a canonical body reading order")
    items = []
    table_refs = {item.get("self_ref") for item in export.get("tables", [])}
    labels = {
        "section_header": "heading",
        "title": "heading",
        "list_item": "list_item",
        "table": "table",
        "picture": "figure",
        "page_header": "header",
        "page_footer": "footer",
        "caption": "caption",
    }
    for raw in ordered:
        cells = []
        for c in raw.get("data", {}).get("table_cells", []):
            cells.append(
                {
                    "row": c.get("start_row_offset_idx", 0),
                    "column": c.get("start_col_offset_idx", 0),
                    "text": c["text"],
                    "row_span": c.get("row_span", 1),
                    "column_span": c.get("col_span", 1),
                    "is_header": bool(c.get("column_header") or c.get("row_header")),
                }
            )
        provenance = []
        for prov in raw.get("prov", []):
            number = int(prov["page_no"])
            if number not in pages:
                raise EvidenceIntegrityError(
                    "Docling provenance page is missing from page geometry"
                )
            box = prov.get("bbox")
            bbox = None
            transform = "identity"
            if box:
                left, t, right, b = (float(box[k]) for k in ["l", "t", "r", "b"])
                if box.get("coord_origin", "TOPLEFT") == "BOTTOMLEFT":
                    t, b = pages[number][1] - t, pages[number][1] - b
                    transform = "y_displayed = page_height - y_bottom_left"
                bbox = [min(left, right), min(t, b), max(left, right), max(t, b)]
            provenance.append(
                {"page": number, "bbox": bbox, "original": prov, "transform": transform}
            )
        # Docling TableItem can carry semantic labels such as document_index.
        # Its structural collection, rather than that label, determines the CIR
        # table identity. Keep the original label for inspection.
        kind = (
            "table"
            if raw.get("self_ref") in table_refs
            else labels.get(raw.get("label"), "paragraph")
        )
        text = _table_text([TableCell(**c) for c in cells]) if cells else raw.get("text", "")
        items.append(
            {
                "text": text,
                "original_text": raw.get("orig", text),
                "kind": kind,
                "level": raw.get("level", 1),
                "ref": raw.get("self_ref"),
                "engine_label": raw.get("label"),
                "cells": cells,
                "provenance": provenance,
                "table_unstructured": kind == "table" and not cells,
            }
        )
    return _finish(items, source, options, "docling", version, pages)


class _HTMLTable(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.cells = []
        self.row = -1
        self.column = 0
        self.current = None
        self.occupied = set()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "tr":
            self.row += 1
            self.column = 0
        if tag in ["td", "th"]:
            while (max(0, self.row), self.column) in self.occupied:
                self.column += 1
            self.current = {
                "row": max(0, self.row),
                "column": self.column,
                "text": "",
                "is_header": tag == "th",
                "row_span": int(attrs.get("rowspan", "1")),
                "column_span": int(attrs.get("colspan", "1")),
            }

    def handle_data(self, data):
        if self.current is not None:
            self.current["text"] += data

    def handle_endtag(self, tag):
        if tag in ["td", "th"] and self.current is not None:
            for r in range(self.current["row"], self.current["row"] + self.current["row_span"]):
                for c in range(self.column, self.column + self.current["column_span"]):
                    self.occupied.add((r, c))
            self.cells.append(self.current)
            self.column += self.current["column_span"]
            self.current = None


def normalize_unstructured(elements, source, options, *, version, pages):
    items = []
    for i, raw in enumerate(elements):
        raw = raw.to_dict() if hasattr(raw, "to_dict") else raw
        meta = raw.get("metadata", {})
        number = meta.get("page_number")
        provenance = []
        coords = meta.get("coordinates") or {}
        bbox = None
        if coords.get("points") and number in pages:
            system = coords.get("system")
            if system not in ["PixelSpace", "PointSpace", "RelativeCoordinateSystem"]:
                raise EvidenceIntegrityError("Unsupported Unstructured coordinate system")
            width, height = pages[number]
            sw, sh = (
                (1.0, 1.0)
                if system == "RelativeCoordinateSystem"
                else (coords.get("layout_width"), coords.get("layout_height"))
            )
            if not sw or not sh:
                raise EvidenceIntegrityError("Coordinate dimensions are missing")
            points = [
                (float(p[0]) * width / sw, float(p[1]) * height / sh) for p in coords["points"]
            ]
            bbox = [
                min(x for x, y in points),
                min(y for x, y in points),
                max(x for x, y in points),
                max(y for x, y in points),
            ]
        if number:
            provenance = [
                {
                    "page": int(number),
                    "bbox": bbox,
                    "original": meta,
                    "transform": "engine_top_left_scaled_to_pdf_points" if bbox else "page_only",
                }
            ]
        cells = []
        if raw.get("type") == "Table" and meta.get("text_as_html"):
            parser = _HTMLTable()
            parser.feed(meta["text_as_html"])
            cells = parser.cells
        kind = {
            "Title": "heading",
            "ListItem": "list_item",
            "Table": "table",
            "Header": "header",
            "Footer": "footer",
            "Image": "figure",
        }.get(raw.get("type"), "paragraph")
        text = _table_text([TableCell(**c) for c in cells]) if cells else raw.get("text", "")
        items.append(
            {
                "text": text,
                "kind": kind,
                "ref": raw.get("element_id", str(i)),
                "provenance": provenance,
                "cells": cells,
                "table_unstructured": kind == "table" and not cells,
            }
        )
    return _finish(items, source, options, "unstructured", version, pages)


class DoclingParser:
    def __init__(
        self,
        *,
        converter=None,
        version="configured",
        offline_configured=False,
        ocr_enabled=False,
        tables_enabled=True,
    ):
        self.converter, self.version, self.offline_configured = (
            converter,
            version,
            offline_configured,
        )
        self.capabilities = ParserCapabilities(
            engine_id="docling",
            version=version,
            formats=["application/pdf"],
            ocr=ocr_enabled,
            tables=tables_enabled,
            bounding_boxes=True,
            available=converter is not None and offline_configured,
        )

    def parse(self, payload, source, options):
        if not self.capabilities.available:
            raise EngineUnavailableError(
                "Register DoclingParser with an explicitly configured local converter and pinned offline models"
            )
        from docling.datamodel.base_models import DocumentStream

        result = self.converter.convert(
            DocumentStream(name=source.filename or "source.pdf", stream=io.BytesIO(payload)),
            max_num_pages=options.max_pages,
        )
        return normalize_docling(
            result.document.export_to_dict(), source, options, version=self.version
        )


class UnstructuredParser:
    def __init__(
        self,
        *,
        partition=None,
        version="configured",
        offline_configured=False,
        strategy="hi_res",
        tables_enabled=True,
    ):
        self.partition, self.version, self.strategy = partition, version, strategy
        self.capabilities = ParserCapabilities(
            engine_id="unstructured",
            version=version,
            formats=["application/pdf"],
            ocr=strategy in ["hi_res", "ocr_only"],
            tables=tables_enabled,
            bounding_boxes=True,
            available=partition is not None and offline_configured,
        )

    def parse(self, payload, source, options):
        if not self.capabilities.available:
            raise EngineUnavailableError(
                "Register UnstructuredParser with an explicit local partition callable and offline models"
            )
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(payload))
        pages = {
            n: (float(p.cropbox.width), float(p.cropbox.height))
            if int(p.rotation) % 180 == 0
            else (float(p.cropbox.height), float(p.cropbox.width))
            for n, p in enumerate(reader.pages, 1)
        }
        elements = self.partition(
            file=io.BytesIO(payload),
            strategy=self.strategy,
            infer_table_structure=self.capabilities.tables,
            include_page_breaks=True,
        )
        return normalize_unstructured(elements, source, options, version=self.version, pages=pages)


class _VisibleHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ["script", "style"]:
            self.hidden += 1
        if tag in ["p", "br", "li", "div"] and self.parts:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ["script", "style"]:
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def normalize_mineru(export, source, options, *, version, pages):
    """MinerU 4 structured_content(); page evidence unless geometry is verified.

    MiddleJson and legacy content_list are different contracts and are rejected.
    Native bbox units vary across tiers; they are retained, never guessed.
    """
    if "schema" in export or not isinstance(export.get("pages"), list):
        raise EvidenceIntegrityError(
            "MinerU adapter requires the v4 structured_content representation"
        )
    items = []
    for page in export["pages"]:
        number = page["page_idx"] + 1
        if number not in pages:
            raise EvidenceIntegrityError("MinerU page index is outside the source PDF")
        for index, block in enumerate(page.get("blocks", [])):
            content = block.get("content", "")
            if not isinstance(content, str):
                raise EvidenceIntegrityError(
                    "Unsupported MinerU structured block content; use a versioned normalizer"
                )
            kind = {
                "title": "heading",
                "text": "paragraph",
                "table": "table",
                "image": "figure",
                "equation": "formula",
                "list": "list_item",
            }.get(block["type"], "paragraph")
            cells = []
            if kind == "table" and "<table" in content.lower():
                parser = _HTMLTable()
                parser.feed(content)
                cells = parser.cells
            text = _table_text([TableCell(**c) for c in cells]) if cells else content
            items.append(
                {
                    "text": text,
                    "kind": kind,
                    "cells": cells,
                    "ref": f"page/{number}/block/{index}",
                    "provenance": [
                        {
                            "page": number,
                            "original": {"engine_block": block, "geometry_precision": "page_only"},
                        }
                    ],
                    "table_unstructured": kind == "table" and not cells,
                }
            )
    return _finish(items, source, options, "mineru", version, pages)


def normalize_marker(export, source, options, *, version, pages):
    """Normalize Marker JSONRenderer output using explicit page-space scaling."""
    items = []
    page_nodes = export.get("children", [])
    if len(page_nodes) != len(pages) or any(p.get("block_type") != "Page" for p in page_nodes):
        raise EvidenceIntegrityError("Marker JSON must contain one ordered Page per source page")
    for number, page in enumerate(page_nodes, 1):
        box = page.get("bbox")
        if not box or box[2] <= box[0] or box[3] <= box[1]:
            raise EvidenceIntegrityError("Marker page geometry is missing")
        width, height = pages[number]

        def walk(block, box=box, width=width, height=height, number=number):
            children = block.get("children") or []
            if children:
                for child in children:
                    walk(child)
                return
            html = block.get("html", "")
            if "<content-ref" in html:
                raise EvidenceIntegrityError("Unresolved Marker HTML content references")
            kind = {
                "SectionHeader": "heading",
                "Text": "paragraph",
                "ListItem": "list_item",
                "Table": "table",
                "Picture": "figure",
                "Figure": "figure",
                "Equation": "formula",
                "PageHeader": "header",
                "PageFooter": "footer",
            }.get(block.get("block_type"), "paragraph")
            cells = []
            if kind == "table":
                parser = _HTMLTable()
                parser.feed(html)
                cells = parser.cells
            visible = _VisibleHTML()
            visible.feed(html)
            text = (
                _table_text([TableCell(**c) for c in cells])
                if cells
                else "".join(visible.parts).strip()
            )
            b = block.get("bbox")
            if not b:
                raise EvidenceIntegrityError("Marker block lacks geometry")
            bbox = [
                (b[0] - box[0]) * width / (box[2] - box[0]),
                (b[1] - box[1]) * height / (box[3] - box[1]),
                (b[2] - box[0]) * width / (box[2] - box[0]),
                (b[3] - box[1]) * height / (box[3] - box[1]),
            ]
            items.append(
                {
                    "text": text,
                    "kind": kind,
                    "ref": block.get("id"),
                    "cells": cells,
                    "provenance": [
                        {
                            "page": number,
                            "bbox": bbox,
                            "original": {
                                "bbox": b,
                                "page_bbox": box,
                                "polygon": block.get("polygon"),
                            },
                            "transform": "marker_page_space_scaled_to_displayed_pdf_points",
                        }
                    ],
                    "table_unstructured": kind == "table" and not cells,
                }
            )

        for child in page.get("children", []):
            walk(child)
    return _finish(items, source, options, "marker", version, pages)


class StructuredExportParser:
    """Inject a pinned engine runner returning its native structured export.

    The callable owns model provisioning. It receives immutable PDF bytes and
    ParseOptions, and returns a dictionary. No engine downloads on import.
    """

    def __init__(
        self,
        engine_id,
        runner=None,
        *,
        version="configured",
        offline_configured=False,
        ocr_enabled=False,
    ):
        if engine_id not in ["mineru", "marker"]:
            raise ValueError("Use the Docling/Unstructured adapter for that engine")
        self.runner = runner
        self.capabilities = ParserCapabilities(
            engine_id=engine_id,
            version=version,
            formats=["application/pdf"],
            ocr=ocr_enabled,
            tables=True,
            bounding_boxes=engine_id == "marker",
            available=runner is not None and offline_configured,
        )

    def parse(self, payload, source, options):
        if not self.capabilities.available:
            raise EngineUnavailableError(
                "Register a pinned engine runner with explicit offline model configuration"
            )
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(payload))
        if len(reader.pages) > options.max_pages:
            raise ResourceLimitError("PDF exceeds page budget")
        pages = {
            n: (float(p.cropbox.width), float(p.cropbox.height))
            if int(p.rotation) % 180 == 0
            else (float(p.cropbox.height), float(p.cropbox.width))
            for n, p in enumerate(reader.pages, 1)
        }
        normalize = {"mineru": normalize_mineru, "marker": normalize_marker}[
            self.capabilities.engine_id
        ]
        return normalize(
            self.runner(payload, options),
            source,
            options,
            version=self.capabilities.version,
            pages=pages,
        )
