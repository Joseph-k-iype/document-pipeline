"""Semantic validation shared by built-in and injected adapters.

Only SDK contracts and native Unicode/UTF-8 operations are used here. A valid
report verifies internal correspondence, not that an engine saw real pixels;
real-engine qualification is a separate deployment gate.
"""

from pydantic import Field, ValidationError

from .contracts import (
    ChunkOptions,
    ChunkSet,
    Contract,
    DocumentArtifact,
    ParseOptions,
    ParserCapabilities,
    SourceDescriptor,
)
from .errors import EvidenceIntegrityError
from .identity import digest, identifier


class ContractIssue(Contract):
    code: str
    path: str
    message: str


class ContractReport(Contract):
    issues: list[ContractIssue] = Field(default_factory=list)

    @property
    def valid(self) -> bool:
        return not self.issues

    def raise_for_errors(self) -> None:
        if self.issues:
            raise EvidenceIntegrityError(
                "Adapter output violates the canonical semantic contract",
                details={"issues": [issue.model_dump() for issue in self.issues]},
            )


def _check(issues, condition, code, path, message):
    if not condition:
        issues.append(ContractIssue(code=code, path=path, message=message))


def _typed(value, contract, issues):
    # model_copy/model_construct deliberately bypass Pydantic validation. Re-read
    # typed adapter outputs too, so frozen DTOs do not become a trust boundary.
    try:
        return contract.model_validate(value.model_dump(mode="python"))
    except (ValidationError, AttributeError, TypeError, ValueError):
        issues.append(
            ContractIssue(code="invalid_shape", path="$", message="Invalid canonical DTO")
        )
        return None


def validate_document_artifact(
    document: DocumentArtifact,
    *,
    source: SourceDescriptor,
    requirements: ParseOptions,
    producer: ParserCapabilities | None = None,
) -> ContractReport:
    issues: list[ContractIssue] = []
    doc = _typed(document, DocumentArtifact, issues)
    if doc is None:
        return ContractReport(issues=issues)

    def check(value, code, path, message):
        _check(issues, value, code, path, message)

    check(
        doc.source == source and doc.document_id == source.document_id,
        "source_identity",
        "document_id",
        "Document and access identity must match the source",
    )
    check(
        doc.config_digest == digest(requirements),
        "configuration",
        "config_digest",
        "Stale parse configuration",
    )
    expected = identifier(
        "parse", source, doc.parser_id, doc.parser_version, requirements, "cir-1.0"
    )
    check(doc.generation_id == expected, "generation", "generation_id", "Stale parse generation")
    if producer:
        check(
            (doc.parser_id, doc.parser_version) == (producer.engine_id, producer.version),
            "producer",
            "parser_version",
            "Output must match the configured producer version",
        )
        check(
            producer.bounding_boxes or all(e.precision != "region" for e in doc.evidence),
            "precision",
            "evidence",
            "Producer does not support region evidence",
        )
    check(
        bool(doc.blocks) and bool(doc.evidence),
        "empty_output",
        "blocks",
        "A parse requires grounded canonical content",
    )
    pages = {p.page_number: p for p in doc.pages}
    refs = {e.evidence_id: e for e in doc.evidence}
    blocks = {b.block_id: b for b in doc.blocks}
    check(len(pages) == len(doc.pages), "duplicate_page", "pages", "Page numbers must be unique")
    check(len(pages) <= requirements.max_pages, "page_budget", "pages", "Page budget exceeded")
    for index, ev in enumerate(doc.evidence):
        path = f"evidence[{index}]"
        check(
            ev.source_version_id == source.source_version_id,
            "evidence_source",
            path,
            "Evidence source differs",
        )
        check(ev.engine == doc.parser_id, "evidence_producer", path, "Evidence producer differs")
        if ev.page_number is not None:
            check(ev.page_number in pages, "evidence_page", path, "Evidence page is absent")
        if ev.precision in {"page", "region"}:
            check(
                ev.page_number in pages,
                "evidence_page",
                path,
                "Page evidence requires a canonical page",
            )
        if ev.precision == "region":
            check(
                ev.coordinate_system == "displayed_top_left_pdf_points",
                "coordinates",
                path,
                "Region coordinates require the displayed-page coordinate system",
            )
            if ev.page_number in pages and ev.bbox:
                page = pages[ev.page_number]
                x0, y0, x1, y1 = ev.bbox
                check(
                    0 <= x0 < x1 <= page.width_pt + 0.5 and 0 <= y0 < y1 <= page.height_pt + 0.5,
                    "region_bounds",
                    path,
                    "Region must lie inside its displayed page",
                )
        if ev.precision == "cell":
            linked = any(
                table.table_id == ev.locator.get("table_id")
                and any(
                    cell.row == ev.locator.get("row")
                    and cell.column == ev.locator.get("column")
                    and ev.evidence_id in cell.evidence_refs
                    for cell in table.cells
                )
                for table in doc.tables
            )
            check(linked, "cell_precision", path, "Cell precision requires a linked canonical cell")
        if ev.locator.get("text_space") == "source_utf8" and ev.end is not None:
            # Unicode offsets cannot exceed the UTF-8 byte length. Exact source
            # correspondence also needs the original bytes at evidence retrieval.
            check(
                ev.end <= source.byte_size,
                "source_range",
                path,
                "Source text offset exceeds source size",
            )
        if ev.precision == "text":
            check(
                ev.start is not None and ev.end is not None and ev.start < ev.end,
                "text_offsets",
                path,
                "Exact text evidence requires a nonempty offset range",
            )
        if requirements.require_regions:
            check(
                ev.precision == "region",
                "required_regions",
                path,
                "Required region evidence absent",
            )
    for index, block in enumerate(doc.blocks):
        path = f"blocks[{index}]"
        check(
            block.synthetic or bool(block.evidence_refs),
            "block_evidence",
            path,
            "Source block requires evidence",
        )
        check(
            set(block.evidence_refs) <= refs.keys(),
            "block_evidence",
            path,
            "Unknown block evidence",
        )
        check(
            block.page_number is None or block.page_number in pages,
            "block_page",
            path,
            "Unknown block page",
        )
        if block.page_number is not None:
            check(
                any(
                    refs[e].page_number == block.page_number
                    for e in block.evidence_refs
                    if e in refs
                ),
                "block_page",
                path,
                "Block page must have supporting evidence",
            )
        check(
            set(source.policy_refs) <= set(block.policy_refs),
            "block_policy",
            path,
            "Source policies must survive parsing",
        )
        if block.extensions.get("normalization") == "identity":
            check(
                block.raw_text == block.text,
                "normalization",
                path,
                "Identity normalization changed source text",
            )
        if block.extensions.get("exact_raw_offsets"):
            mapping = block.extensions.get("normalization_map")
            valid = isinstance(mapping, list) and len(mapping) == len(block.text) + 1
            valid = valid and all(
                isinstance(n, int) and 0 <= n <= len(block.raw_text) for n in mapping
            )
            valid = valid and all(a <= b for a, b in zip(mapping, mapping[1:], strict=False))
            check(
                block.text == block.raw_text or valid,
                "normalization_map",
                path,
                "Exact raw offsets require a valid normalized-to-raw boundary map",
            )
    table_blocks = set()
    table_ids = set()
    for index, table in enumerate(doc.tables):
        path = f"tables[{index}]"
        check(
            table.table_id not in table_ids and table.block_id not in table_blocks,
            "duplicate_table",
            path,
            "Table and table block identities must be unique",
        )
        table_ids.add(table.table_id)
        table_blocks.add(table.block_id)
        check(
            table.block_id in blocks and blocks[table.block_id].type == "table",
            "table_block",
            path,
            "Table must refer to its canonical table block",
        )
        check(
            bool(table.evidence_refs) and set(table.evidence_refs) <= refs.keys(),
            "table_evidence",
            path,
            "Table requires resolvable source evidence",
        )
        occupied: list[tuple[int, int, int, int]] = []
        for cell in table.cells:
            check(
                bool(cell.evidence_refs) and set(cell.evidence_refs) <= set(table.evidence_refs),
                "cell_evidence",
                path,
                "Cell evidence must resolve within its table",
            )
            rectangle = (
                cell.row,
                cell.column,
                cell.row + cell.row_span,
                cell.column + cell.column_span,
            )
            check(
                not any(
                    rectangle[0] < old[2]
                    and old[0] < rectangle[2]
                    and rectangle[1] < old[3]
                    and old[1] < rectangle[3]
                    for old in occupied
                ),
                "cell_overlap",
                path,
                "Table cells overlap",
            )
            occupied.append(rectangle)
    if requirements.require_tables:
        check(
            all(b.block_id in table_blocks for b in doc.blocks if b.type == "table"),
            "required_tables",
            "tables",
            "A table block lacks structured cells",
        )
    return ContractReport(issues=issues)


def validate_chunk_set(
    document: DocumentArtifact,
    chunks: ChunkSet,
    *,
    options: ChunkOptions,
) -> ContractReport:
    issues: list[ContractIssue] = []
    result = _typed(chunks, ChunkSet, issues)
    if result is None:
        return ContractReport(issues=issues)

    def check(value, code, path, message):
        _check(issues, value, code, path, message)

    check(
        result.document_generation_id == document.generation_id,
        "generation",
        "document_generation_id",
        "Wrong document generation",
    )
    check(result.options == options, "configuration", "options", "Wrong chunk configuration")
    check(
        result.sizing_method == "native_characters_and_utf8_bytes",
        "sizing",
        "sizing_method",
        "Native sizing is required",
    )
    blocks = {b.block_id: b for b in document.blocks}
    refs = {e.evidence_id for e in document.evidence}
    parents = {p.parent_id: p for p in result.parents}
    ids = {c.chunk_id for c in result.chunks}
    check(
        len(ids) == len(result.chunks),
        "duplicate_chunk",
        "chunks",
        "Chunk identifiers must be unique",
    )
    check(
        len(parents) == len(result.parents),
        "duplicate_parent",
        "parents",
        "Parent identifiers must be unique",
    )
    ranges: dict[str, list[tuple[int, int]]] = {bid: [] for bid in blocks}
    actual_covered = set()
    for index, parent in enumerate(result.parents):
        path = f"parents[{index}]"
        check(
            set(parent.block_ids) <= blocks.keys(), "parent_blocks", path, "Unknown parent blocks"
        )
        check(set(parent.evidence_refs) <= refs, "parent_evidence", path, "Unknown parent evidence")
        if set(parent.block_ids) <= blocks.keys():
            check(
                parent.text == "\n\n".join(blocks[bid].text for bid in parent.block_ids),
                "parent_text",
                path,
                "Parent text must preserve canonical blocks",
            )
            policies = {p for bid in parent.block_ids for p in blocks[bid].policy_refs}
            check(
                policies <= set(parent.policy_refs),
                "parent_policy",
                path,
                "Parent dropped source policies",
            )
    for index, chunk in enumerate(result.chunks):
        path = f"chunks[{index}]"
        check(
            (chunk.document_id, chunk.source_version_id, chunk.generation_id)
            == (document.document_id, document.source.source_version_id, result.generation_id),
            "chunk_identity",
            path,
            "Chunk refers to a different source or generation",
        )
        check(chunk.parent_id in parents, "parent", path, "Unknown parent")
        check(bool(chunk.spans), "spans", path, "Chunks require exact canonical spans")
        span_blocks = list(dict.fromkeys(s.block_id for s in chunk.spans))
        check(
            chunk.block_ids == span_blocks,
            "block_ids",
            path,
            "Chunk block IDs must match its spans",
        )
        if chunk.parent_id in parents:
            check(
                set(span_blocks) <= set(parents[chunk.parent_id].block_ids),
                "parent_membership",
                path,
                "Chunk spans must belong to its referenced parent",
            )
        valid_spans = all(
            s.block_id in blocks and 0 <= s.start < s.end <= len(blocks[s.block_id].text)
            for s in chunk.spans
        )
        check(valid_spans, "span_bounds", path, "Unknown, reversed or out-of-range canonical span")
        if valid_spans:
            check(
                chunk.display_text
                == "\n\n".join(blocks[s.block_id].text[s.start : s.end] for s in chunk.spans),
                "source_text",
                path,
                "Display text must equal the cited canonical spans",
            )
            expected_refs = {e for bid in span_blocks for e in blocks[bid].evidence_refs}
            check(
                set(chunk.evidence_refs) == expected_refs,
                "evidence",
                path,
                "Chunk evidence differs from cited blocks",
            )
            expected_policies = {p for bid in span_blocks for p in blocks[bid].policy_refs}
            check(
                expected_policies <= set(chunk.policy_refs),
                "policy",
                path,
                "Chunk dropped source policies",
            )
            for span in chunk.spans:
                ranges[span.block_id].append((span.start, span.end))
                actual_covered.add(span.block_id)
        check(set(chunk.evidence_refs) <= refs, "evidence", path, "Unknown chunk evidence")
        check(
            chunk.char_count == len(chunk.display_text)
            and chunk.byte_count == len(chunk.display_text.encode("utf-8")),
            "native_sizes",
            path,
            "Native character or byte count differs",
        )
        check(
            len(chunk.embedding_text) <= options.max_chars
            and len(chunk.embedding_text.encode("utf-8")) <= options.max_bytes,
            "budget",
            path,
            "Embedding text exceeds the native input budget",
        )
        check(
            chunk.embedding_text
            == (
                f"{chunk.context_prefix}\n\n{chunk.display_text}"
                if chunk.context_prefix
                else chunk.display_text
            ),
            "embedding_text",
            path,
            "Embedding text must preserve source text and explicit context",
        )
        check(
            set(chunk.dependencies) <= ids - {chunk.chunk_id},
            "dependencies",
            path,
            "Unknown or self-referencing dependency",
        )
    covered, excluded = set(result.covered_block_ids), set(result.excluded_block_ids)
    check(
        covered == actual_covered
        and covered | excluded == blocks.keys()
        and not covered & excluded,
        "coverage",
        "covered_block_ids",
        "Coverage must partition all canonical blocks",
    )
    for bid in excluded:
        check(
            bid in blocks
            and not options.include_headers_footers
            and blocks[bid].type in {"header", "footer"},
            "exclusion",
            "excluded_block_ids",
            "Only configured headers and footers may be excluded",
        )
    for bid in covered & blocks.keys():
        end = 0
        for start, stop in sorted(ranges[bid]):
            check(
                start <= end, "coverage_gap", "chunks", "Canonical block contains an uncovered span"
            )
            end = max(end, stop)
        check(
            end == len(blocks[bid].text),
            "coverage_gap",
            "chunks",
            "Canonical block is not fully covered",
        )
    return ContractReport(issues=issues)
