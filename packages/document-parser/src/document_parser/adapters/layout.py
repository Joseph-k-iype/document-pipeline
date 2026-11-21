"""Optional native PDF layout adapter. No model framework or tokenizer."""

from statistics import median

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
from ..errors import EncryptedDocumentError, EvidenceIntegrityError, ResourceLimitError
from ..identity import digest, identifier
from ..native import generation


class PyMuPDFParser:
    def __init__(self):
        import pymupdf

        self.capabilities = ParserCapabilities(
            engine_id="pymupdf",
            version=pymupdf.VersionBind,
            formats=["application/pdf"],
            tables=True,
            bounding_boxes=True,
        )

    def parse(self, payload, source, options):
        import pymupdf as fitz

        gen = generation(source, options, "pymupdf", self.capabilities.version)
        blocks: list[ContentBlock] = []
        evidence: list[EvidenceRegion] = []
        pages: list[Page] = []
        tables: list[TableArtifact] = []
        findings: list[QualityFinding] = []
        section = []
        with fitz.open(stream=payload, filetype="pdf") as pdf:
            if pdf.needs_pass:
                raise EncryptedDocumentError(
                    "Encrypted PDF requires an explicitly decrypted source"
                )
            if len(pdf) > options.max_pages:
                raise ResourceLimitError("PDF exceeds page budget")
            for number, page in enumerate(pdf, 1):
                rotation = page.rotation
                rotation_matrix = page.rotation_matrix
                displayed_page = page.rect
                # find_tables uses displayed coordinates, get_text uses unrotated
                # coordinates. Run both in one native space, then transform once.
                page.set_rotation(0)
                data = page.get_text("dict", sort=True)
                sizes = [
                    s["size"]
                    for b in data["blocks"]
                    if b["type"] == 0
                    for line in b["lines"]
                    for s in line["spans"]
                ]
                normal = median(sizes) if sizes else 12
                detected = page.find_tables().tables
                rectangles = [fitz.Rect(t.bbox) for t in detected]
                entries = []
                for b in data["blocks"]:
                    if b["type"] != 0:
                        continue
                    rect = fitz.Rect(b["bbox"])
                    if any(r.contains((rect.tl + rect.br) / 2) for r in rectangles):
                        continue
                    text = "\n".join(
                        "".join(s["text"] for s in line["spans"]) for line in b["lines"]
                    )
                    size = max(
                        (s["size"] for line in b["lines"] for s in line["spans"]), default=normal
                    )
                    entries.append(
                        (
                            rect.y0,
                            rect.x0,
                            rect,
                            text,
                            "heading" if size >= normal * 1.25 and len(text) < 160 else "paragraph",
                            None,
                        )
                    )
                for table in detected:
                    rows = table.extract()
                    if any(value is None for row in rows for value in row):
                        findings.append(
                            QualityFinding(
                                code="ambiguous_table_cells",
                                severity="error",
                                message="Native table detector returned unresolved/merged cell positions",
                                page_number=number,
                            )
                        )
                        if options.require_tables:
                            raise EvidenceIntegrityError(
                                "Strict table profile requires an engine that resolves these merged cells"
                            )
                    text = "\n".join(
                        "\t".join(
                            value if value is not None else "⟦unresolved cell⟧" for value in row
                        )
                        for row in rows
                    )
                    rect = fitz.Rect(table.bbox)
                    entries.append((rect.y0, rect.x0, rect, text, "table", rows))
                count_before = len(blocks)
                for _, __, rect, text, kind, rows in sorted(
                    entries, key=lambda item: (item[0], item[1])
                ):
                    if not text.strip():
                        continue
                    displayed = rect * rotation_matrix
                    bbox = (
                        max(0, displayed.x0),
                        max(0, displayed.y0),
                        min(displayed_page.width, displayed.x1),
                        min(displayed_page.height, displayed.y1),
                    )
                    bid = identifier("block", gen, number, len(blocks), text)
                    eid = identifier("ev", bid)
                    evidence.append(
                        EvidenceRegion(
                            evidence_id=eid,
                            source_version_id=source.source_version_id,
                            page_number=number,
                            precision="region",
                            bbox=bbox,
                            coordinate_system="displayed_top_left_pdf_points",
                            engine="pymupdf",
                            locator={
                                "original_bbox": (rect.x0, rect.y0, rect.x1, rect.y1),
                                "original_rotation": rotation,
                                "rotation_matrix": tuple(rotation_matrix),
                                "crop_box": (
                                    page.cropbox.x0,
                                    page.cropbox.y0,
                                    page.cropbox.x1,
                                    page.cropbox.y1,
                                ),
                                "text_space": "engine_canonical",
                            },
                        )
                    )
                    if kind == "heading":
                        section = [text]
                    blocks.append(
                        ContentBlock(
                            block_id=bid,
                            type=kind,
                            text=text,
                            raw_text=text,
                            reading_order=len(blocks),
                            page_number=number,
                            section_path=list(section),
                            evidence_refs=[eid],
                            policy_refs=source.policy_refs,
                            extensions={
                                "normalization": "identity",
                                "heading_classifier": "font-size heuristic"
                                if kind == "heading"
                                else None,
                            },
                        )
                    )
                    if rows is not None:
                        cells = [
                            TableCell(
                                row=r, column=c, text=value, is_header=r == 0, evidence_refs=[eid]
                            )
                            for r, row in enumerate(rows)
                            for c, value in enumerate(row)
                            if value is not None
                        ]
                        tables.append(
                            TableArtifact(
                                table_id=identifier("table", bid),
                                block_id=bid,
                                cells=cells,
                                evidence_refs=[eid],
                            )
                        )
                if len(blocks) == count_before:
                    findings.append(
                        QualityFinding(
                            code="no_native_text",
                            severity="error",
                            message="Page requires OCR or blank-page review",
                            page_number=number,
                        )
                    )
                page.set_rotation(rotation)
                pages.append(
                    Page(
                        page_number=number,
                        width_pt=displayed_page.width,
                        height_pt=displayed_page.height,
                        rotation_degrees=rotation,
                        status="accepted" if len(blocks) > count_before else "review_required",
                    )
                )
        return DocumentArtifact(
            document_id=source.document_id,
            generation_id=gen,
            source=source,
            parser_id="pymupdf",
            parser_version=self.capabilities.version,
            config_digest=digest(options),
            pages=pages,
            blocks=blocks,
            tables=tables,
            evidence=evidence,
            quality=ParseQualityReport(
                status="partial" if findings else "complete", findings=findings
            ),
        )
