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


def script_line(line):
    """Keep geometric superscripts/subscripts explicit in canonical text."""
    spans = line["spans"]
    # PyMuPDF may mark body-font prose following a formula as superscript.
    # Establish body geometry independently of that heuristic flag.
    ordinary = [s for s in spans if s["text"].strip()]
    largest = max((s["size"] for s in ordinary), default=10)
    baseline = (
        median([s["origin"][1] for s in ordinary if s["size"] >= largest * 0.9]) if ordinary else 0
    )
    output: list[str] = []
    script: str | None = None
    content: list[str] = []

    def flush():
        nonlocal content
        if content:
            output.append((script + "(" + "".join(content) + ")") if script else "".join(content))
            content = []

    for span in spans:
        text = span["text"]
        kind = (
            "^"
            if text.strip() and span["size"] < largest * 0.9 and span["origin"][1] < baseline - 0.5
            else "_"
            if text.strip() and span["size"] < largest * 0.9 and span["origin"][1] > baseline + 0.5
            else None
        )
        if kind != script:
            flush()
            script = kind
        content.append(text)
    flush()
    return "".join(output)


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
        original_texts: dict[tuple[float, float, float, float], str] = {}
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
                image_ocr = options.ocr_images and bool(page.get_images())
                if image_ocr:
                    import shutil
                    from pathlib import Path

                    tessdata = options.ocr_tessdata_path
                    if tessdata is None:
                        executable = shutil.which("tesseract")
                        if executable:
                            candidate = (
                                Path(executable).resolve().parent.parent / "share" / "tessdata"
                            )
                            if candidate.is_dir():
                                tessdata = str(candidate)
                    textpage = page.get_textpage_ocr(
                        language=options.ocr_language,
                        dpi=options.ocr_dpi,
                        full=False,
                        tessdata=tessdata,
                    )
                    data = page.get_text("dict", sort=True, textpage=textpage)
                    findings.append(
                        QualityFinding(
                            code="ocr_text_requires_review",
                            severity="warning",
                            message="Image text was recovered with local OCR; recognition and figure interpretation require source review.",
                            page_number=number,
                        )
                    )
                else:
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
                glyph_recoveries = {}
                table_identifier_recoveries = {}
                inline_fragments = {}
                if options.recover_native_glyphs:
                    from .native_glyphs import (
                        font_glyph_maps,
                        merge_inline_fragments,
                        recover_lines,
                        recover_table_identifiers,
                    )

                    glyph_maps = font_glyph_maps(pdf, page)
                    data = {**data, "blocks": merge_inline_fragments(data["blocks"], glyph_maps)}
                ocr_rectangles = set()
                for b in data["blocks"]:
                    if b["type"] != 0:
                        continue
                    rect = fitz.Rect(b["bbox"])
                    if image_ocr and any(
                        s.get("font", "") == "GlyphLessFont"
                        for line in b["lines"]
                        for s in line["spans"]
                    ):
                        ocr_rectangles.add((rect.x0, rect.y0, rect.x1, rect.y1))
                    if any(r.contains((rect.tl + rect.br) / 2) for r in rectangles):
                        continue
                    coordinates = (rect.x0, rect.y0, rect.x1, rect.y1)
                    if b.get("native_inline_fragments"):
                        inline_fragments[coordinates] = b["native_inline_fragments"]
                    original_texts[coordinates] = "\n".join(
                        "".join(span["text"] for span in line["spans"]) for line in b["lines"]
                    )
                    lines = b["lines"]
                    if options.recover_native_glyphs:
                        lines, recovered = recover_lines(lines, glyph_maps)
                        if recovered:
                            glyph_recoveries[coordinates] = recovered
                    text = "\n".join(
                        script_line(line)
                        if options.preserve_math_scripts
                        else "".join(s["text"] for s in line["spans"])
                        for line in lines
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
                    table_rect = tuple(table.bbox)
                    original_texts[table_rect] = "\n".join(
                        "\t".join(
                            value if value is not None else "⟦unresolved cell⟧" for value in row
                        )
                        for row in rows
                    )
                    if options.recover_native_glyphs:
                        rows, recovered_identifiers = recover_table_identifiers(page, table, rows)
                        if recovered_identifiers:
                            table_identifier_recoveries[table_rect] = recovered_identifiers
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
                            raw_text=original_texts.get((rect.x0, rect.y0, rect.x1, rect.y1), text),
                            reading_order=len(blocks),
                            page_number=number,
                            section_path=list(section),
                            evidence_refs=[eid],
                            policy_refs=source.policy_refs,
                            extensions={
                                "normalization": "pdf-geometric-scripts-v2"
                                if options.preserve_math_scripts
                                else "identity",
                                **(
                                    {
                                        "native_glyph_recoveries": glyph_recoveries[
                                            (rect.x0, rect.y0, rect.x1, rect.y1)
                                        ]
                                    }
                                    if (rect.x0, rect.y0, rect.x1, rect.y1) in glyph_recoveries
                                    else {}
                                ),
                                **(
                                    {
                                        "native_inline_fragments": inline_fragments[
                                            (rect.x0, rect.y0, rect.x1, rect.y1)
                                        ]
                                    }
                                    if (rect.x0, rect.y0, rect.x1, rect.y1) in inline_fragments
                                    else {}
                                ),
                                **(
                                    {
                                        "native_table_identifier_recoveries": table_identifier_recoveries[
                                            (rect.x0, rect.y0, rect.x1, rect.y1)
                                        ]
                                    }
                                    if (rect.x0, rect.y0, rect.x1, rect.y1)
                                    in table_identifier_recoveries
                                    else {}
                                ),
                                "image_ocr_requested": image_ocr,
                                "ocr_derived": (rect.x0, rect.y0, rect.x1, rect.y1)
                                in ocr_rectangles,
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
