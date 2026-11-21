"""Version-aware semantic checks for canonical and composite artifacts."""

from chunk_embed.identity import digest

from .conformance import validate_document_artifact
from .contracts import DocumentArtifact
from .errors import EvidenceIntegrityError


def validate(document, source, config, caps, *, page_count=None):
    document = DocumentArtifact.model_validate(document.model_dump())
    if document.schema_version not in {"1.0", "1.1"}:
        raise EvidenceIntegrityError("Unsupported canonical document schema")
    if document.schema_version == "1.0":
        validate_document_artifact(
            document, source=source, requirements=config, producer=caps
        ).raise_for_errors()
    else:
        # Share the established semantic invariants. Only identities that have
        # explicitly versioned composite/rendition definitions differ in 1.1.
        shared = validate_document_artifact(
            document, source=source, requirements=config, producer=caps
        )
        exceptions = {"evidence_producer"} if document.parser_id == "hybrid" else set()
        if document.parser_id == "hybrid" or document.extensions.get("conversion"):
            exceptions.add("generation")
        unexpected = [issue for issue in shared.issues if issue.code not in exceptions]
        if unexpected:
            raise EvidenceIntegrityError(
                "Canonical semantic validation failed",
                details={"issue_codes": sorted({i.code for i in unexpected})},
            )
        if (
            document.source != source
            or document.document_id != source.document_id
            or document.config_digest != digest(config)
        ):
            raise EvidenceIntegrityError("Parser output identity/configuration mismatch")
        if document.parser_id != caps.engine_id or document.parser_version != caps.version:
            raise EvidenceIntegrityError("Parser output producer mismatch")
        evidence = {e.evidence_id: e for e in document.evidence}
        blocks = {b.block_id: b for b in document.blocks}
        pages = {p.page_number: p for p in document.pages}
        if len(pages) != len(document.pages) or not blocks or not evidence:
            raise EvidenceIntegrityError("Missing canonical content or duplicate pages")
        if source.media_type == "application/pdf" and page_count is not None:
            expected = set(config.target_pages or range(1, page_count + 1))
            if not set(pages) <= expected or (
                document.quality.status == "complete" and set(pages) != expected
            ):
                raise EvidenceIntegrityError(
                    "Complete output does not cover the requested source pages"
                )
        members = document.extensions.get("composite_producers", {})
        for ev in document.evidence:
            if ev.source_version_id != source.source_version_id:
                raise EvidenceIntegrityError("Evidence belongs to a different source version")
            if ev.engine != caps.engine_id and ev.engine not in members:
                raise EvidenceIntegrityError("Evidence producer lacks a composite receipt")
            if ev.page_number is not None and ev.page_number not in pages:
                raise EvidenceIntegrityError("Evidence page does not exist")
            if ev.precision == "region":
                page = pages.get(ev.page_number)
                if not page or ev.coordinate_system != "displayed_top_left_pdf_points":
                    raise EvidenceIntegrityError("Unsupported page coordinate system")
                x0, y0, x1, y1 = ev.bbox
                if not (
                    0 <= x0 < x1 <= page.width_pt + 0.5 and 0 <= y0 < y1 <= page.height_pt + 0.5
                ):
                    raise EvidenceIntegrityError("Region lies outside its displayed page")
        for block in document.blocks:
            if block.page_number is not None and block.page_number not in pages:
                raise EvidenceIntegrityError("Block page is missing")
            if not set(block.evidence_refs) <= evidence.keys() or not set(
                source.policy_refs
            ) <= set(block.policy_refs):
                raise EvidenceIntegrityError("Block evidence/policies do not resolve")
        occupied = {}
        for table in document.tables:
            if table.block_id not in blocks or blocks[table.block_id].type != "table":
                raise EvidenceIntegrityError("Table block is missing")
            slots: list[tuple[int, int, int, int]] = []
            for cell in table.cells:
                if (
                    not cell.evidence_refs
                    or not set(cell.evidence_refs) <= set(table.evidence_refs)
                    or not set(cell.evidence_refs) <= evidence.keys()
                ):
                    raise EvidenceIntegrityError("Table cell evidence does not resolve")
                rect = (
                    cell.row,
                    cell.column,
                    cell.row + cell.row_span,
                    cell.column + cell.column_span,
                )
                if any(
                    rect[0] < r[2] and r[0] < rect[2] and rect[1] < r[3] and r[1] < rect[3]
                    for r in slots
                ):
                    raise EvidenceIntegrityError("Canonical table cells overlap")
                slots.append(rect)
            if table.table_id in occupied:
                raise EvidenceIntegrityError("Duplicate table identity")
            occupied[table.table_id] = True
        if config.require_tables and any(
            b.type == "table" and b.block_id not in {t.block_id for t in document.tables}
            for b in document.blocks
        ):
            raise EvidenceIntegrityError("Structured table cells are missing")
    precision = "region" if config.require_regions else config.required_precision
    accepted = {
        "document": {"document", "element", "page", "region", "text", "slide", "cell"},
        "element": {"element", "region", "text", "slide", "cell"},
        "page": {"page", "region"},
        "region": {"region"},
        "slide": {"slide"},
        "cell": {"cell"},
    }[precision]
    block_refs = {ref for block in document.blocks for ref in block.evidence_refs}
    if precision == "cell":
        # A table container has element evidence. Cell precision applies to its
        # contents, whose source positions must each resolve independently.
        table_blocks = {t.block_id for t in document.tables if t.cells}
        block_refs = {
            ref
            for block in document.blocks
            if block.block_id not in table_blocks
            for ref in block.evidence_refs
        } | {ref for table in document.tables for cell in table.cells for ref in cell.evidence_refs}
    if any(
        ev.precision not in accepted for ev in document.evidence if ev.evidence_id in block_refs
    ):
        raise EvidenceIntegrityError("Output does not meet requested evidence precision")
    return document
