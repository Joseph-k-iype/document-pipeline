"""LiteParse Python spatial output normalized without Markdown round-tripping."""

import dataclasses
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as installed_version
from pathlib import Path

from chunk_embed.identity import digest, identifier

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
from ..errors import EngineUnavailableError, EvidenceIntegrityError, ResourceLimitError
from ..native import generation


def data(value):
    if dataclasses.is_dataclass(value):
        return {f.name: data(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, dict):
        return {k: data(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [data(v) for v in value]
    return value


def bbox(value):
    if value is None:
        return None
    if isinstance(value, (tuple, list)) and len(value) == 4:
        return tuple(value)
    try:
        return (
            float(value["x"]),
            float(value["y"]),
            float(value["x"]) + float(value["width"]),
            float(value["y"]) + float(value["height"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise EvidenceIntegrityError("Unsupported LiteParse bounding box") from exc


def normalize_liteparse(raw, source, config, *, engine, version):
    raw = data(raw)
    gen = generation(source, config, engine, version)
    blocks: list[ContentBlock] = []
    evidence: list[EvidenceRegion] = []
    tables: list[TableArtifact] = []
    pages: list[Page] = []
    findings: list[QualityFinding] = []
    total = raw.get("total_pages", 0)
    expected = set(config.target_pages or range(1, total + 1))
    seen = set()
    for page in raw.get("pages", ()):
        number = page["page_num"]
        if number in seen or number not in expected:
            raise EvidenceIntegrityError("LiteParse returned duplicate/unrequested page")
        seen.add(number)
        width, height = float(page["width"]), float(page["height"])
        if width <= 0 or height <= 0:
            raise EvidenceIntegrityError("LiteParse page dimensions are invalid")
        items = page.get("text_items", [])
        entries = page.get("blocks") or [
            dict(item, kind="paragraph", bbox=item, text_item_indices=[i])
            for i, item in enumerate(items)
        ]
        count = len(blocks)
        for index, entry in enumerate(entries):
            kind = entry.get("kind", "paragraph")
            text = entry.get("text") or "\n".join(
                items[i]["text"] for i in entry.get("text_item_indices", []) if 0 <= i < len(items)
            )
            rows = entry.get("rows", [])
            header = entry.get("header", [])
            if kind == "table":
                text = "\n".join(
                    "\t".join(c.get("text", "") for c in row)
                    for row in ([header] if header else []) + rows
                )
            if not text.strip():
                continue
            box = bbox(entry.get("bbox"))
            if box is None or not (
                0 <= box[0] < box[2] <= width + 0.5 and 0 <= box[1] < box[3] <= height + 0.5
            ):
                raise EvidenceIntegrityError("LiteParse region cannot be verified against its page")
            bid = identifier("block", gen, number, index)
            eid = identifier("evidence", bid)
            evidence.append(
                EvidenceRegion(
                    evidence_id=eid,
                    source_version_id=source.source_version_id,
                    page_number=number,
                    precision="region",
                    bbox=box,
                    coordinate_system="displayed_top_left_pdf_points",
                    engine=engine,
                    locator={
                        "text_space": "engine_canonical",
                        "text_item_indices": entry.get("text_item_indices", []),
                        "coordinate_origin": "liteparse_top_left_72dpi",
                    },
                )
            )
            blocks.append(
                ContentBlock(
                    block_id=bid,
                    type="table" if kind == "table" else kind,
                    text=text,
                    raw_text=text,
                    reading_order=len(blocks),
                    page_number=number,
                    evidence_refs=[eid],
                    policy_refs=source.policy_refs,
                    extensions={
                        "normalization": "identity",
                        "structure_origin": "rule_based",
                        "text_items": entry.get("text_item_indices", []),
                    },
                )
            )
            if kind == "table":
                cells = []
                refs = [eid]
                tid = identifier("table", bid)
                for r, row in enumerate(([header] if header else []) + rows):
                    for c, cell in enumerate(row):
                        cell_box = bbox(cell.get("bbox"))
                        # Ragged-grid padding has no ink and is not promoted to exact region evidence.
                        if cell_box is not None:
                            if not (
                                0 <= cell_box[0] < cell_box[2] <= width + 0.5
                                and 0 <= cell_box[1] < cell_box[3] <= height + 0.5
                            ):
                                raise EvidenceIntegrityError("LiteParse cell lies outside its page")
                            cid = identifier("evidence", tid, r, c)
                            evidence.append(
                                EvidenceRegion(
                                    evidence_id=cid,
                                    source_version_id=source.source_version_id,
                                    page_number=number,
                                    precision="region",
                                    bbox=cell_box,
                                    coordinate_system="displayed_top_left_pdf_points",
                                    engine=engine,
                                    locator={
                                        "table_id": tid,
                                        "row": r,
                                        "column": c,
                                        "text_space": "engine_canonical",
                                    },
                                )
                            )
                            refs.append(cid)
                        else:
                            cid = eid
                        cells.append(
                            TableCell(
                                row=r,
                                column=c,
                                text=cell.get("text", ""),
                                is_header=bool(header and r == 0),
                                evidence_refs=[cid],
                            )
                        )
                tables.append(
                    TableArtifact(table_id=tid, block_id=bid, cells=cells, evidence_refs=refs)
                )
        if len(blocks) == count:
            findings.append(
                QualityFinding(
                    code="empty_page",
                    severity="error",
                    page_number=number,
                    message="No native text; OCR or blank-page review required",
                )
            )
        pages.append(
            Page(
                page_number=number,
                width_pt=width,
                height_pt=height,
                status="accepted" if len(blocks) > count else "review_required",
            )
        )
    for missing in sorted(expected - seen):
        findings.append(
            QualityFinding(
                code="uncovered_page",
                severity="error",
                page_number=missing,
                message="Requested page was not returned",
            )
        )
    for _error in raw.get("page_errors") or []:
        findings.append(
            QualityFinding(
                code="page_error", severity="error", message="LiteParse reported a page error"
            )
        )
    if total > config.max_pages:
        raise ResourceLimitError("LiteParse source exceeds page budget")
    return DocumentArtifact(
        schema_version="1.1",
        document_id=source.document_id,
        generation_id=gen,
        source=source,
        parser_id=engine,
        parser_version=version,
        config_digest=digest(config),
        pages=pages,
        blocks=blocks,
        tables=tables,
        evidence=evidence,
        quality=ParseQualityReport(status="partial" if findings else "complete", findings=findings),
    )


class LiteParseParser:
    requires_offline_sandbox = True

    def __init__(self, *, ocr=False, tessdata_path=None, qualification=None):
        if qualification is not None:
            raise EvidenceIntegrityError("Qualification requires a verified ParserProfile manifest")
        try:
            version = installed_version("liteparse")
        except PackageNotFoundError:
            version = "not_installed"
        self.ocr, self.tessdata_path = ocr, str(tessdata_path) if tessdata_path else None
        self.capabilities = ParserCapabilities(
            engine_id="liteparse_tesseract" if ocr else "liteparse_native",
            version=version,
            formats=["application/pdf", "image/png", "image/jpeg", "image/tiff"]
            if ocr
            else ["application/pdf"],
            ocr=ocr,
            tables=True,
            bounding_boxes=True,
            available=version != "not_installed",
            qualification="pending",
        )

    def parse(self, payload, source, options):
        if self.ocr:
            if not self.tessdata_path:
                raise EngineUnavailableError("Local Tesseract model directory is required")
            for language in options.ocr_languages:
                if not (Path(self.tessdata_path) / (language + ".traineddata")).is_file():
                    raise EngineUnavailableError("Requested local OCR language asset is missing")
        try:
            from liteparse import LiteParse
        except ImportError as exc:
            raise EngineUnavailableError("Install document-parser[liteparse]") from exc
        parser = LiteParse(
            ocr_enabled=self.ocr,
            ocr_server_url=None,
            tessdata_path=self.tessdata_path,
            ocr_language="+".join(options.ocr_languages),
            extract_blocks=True,
            output_format="json",
            max_pages=options.max_pages,
            target_pages=",".join(map(str, options.target_pages)) or None,
            continue_on_page_error=False,
            num_workers=1,
            pool_size=None,
            quiet=True,
            extract_images=False,
            extract_screenshots=False,
            keep_headers_footers=True,
            keep_clipped_text=options.include_hidden,
        )
        if source.media_type.startswith("image/"):
            import tempfile

            suffix = {"image/png": ".png", "image/jpeg": ".jpg", "image/tiff": ".tiff"}[
                source.media_type
            ]
            with tempfile.TemporaryDirectory(prefix="document-parser-image-") as directory:
                path = Path(directory) / ("source" + suffix)
                path.write_bytes(payload)
                result = parser.parse(path)
        else:
            result = parser.parse(payload)
        return normalize_liteparse(
            result,
            source,
            options,
            engine=self.capabilities.engine_id,
            version=self.capabilities.version,
        )
