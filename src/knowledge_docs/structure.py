"""Read-only, ontology-neutral section and citation inspection.

Rules detect citation syntax and optionally associate unique bibliography entries.
They never establish scholarly validity, entailment, or original PDF coordinates.
Offsets are half-open Python Unicode positions in retained block.text.
"""

import heapq
import re
from collections import defaultdict
from collections.abc import Iterator
from typing import Literal

from pydantic import Field

from .contracts import Contract, DocumentArtifact
from .errors import ValidationFailure
from .identity import identifier

ALGORITHM = "document-structure-native-v1"


CitationKind = Literal["author_year", "numeric", "doi"]


class CitationAnnotation(Contract):
    id: str
    kind: CitationKind
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    text: str
    target_block_ids: list[str] = Field(default_factory=list)
    status: Literal["detected", "matched"] = "detected"


class BlockStructure(Contract):
    block_id: str
    role: str
    section_id: str
    section_path: list[str] = Field(default_factory=list)
    citations: list[CitationAnnotation] = Field(default_factory=list)


class DocumentSection(Contract):
    id: str
    title: str
    path: list[str] = Field(default_factory=list)
    heading_block_id: str | None = None
    block_ids: list[str] = Field(default_factory=list)
    page_numbers: list[int] = Field(default_factory=list)
    role: Literal["body", "references", "appendix"] = "body"


class StructureInspection(Contract):
    document_id: str
    generation_id: str
    algorithm: str = Field(default=ALGORITHM, min_length=1, max_length=256)
    sections: list[DocumentSection] = Field(default_factory=list)
    blocks: list[BlockStructure] = Field(default_factory=list)
    complete: bool = True
    diagnostics: list[str] = Field(default_factory=list)


_NAME = r"[A-ZÀ-ÖØ-Þ][^\W\d_]*(?:[-’'][^\W\d_]+)*"
_YEAR = r"(?:18|19|20)\d{2}[a-z]?"
_AUTHOR_YEAR = re.compile(
    rf"(?<!\w)(?P<author>{_NAME})"
    rf"(?:\s+(?:et\s+al\.?|(?:and|&)\s+{_NAME}))?"
    rf"\s*(?:,\s*(?P<plain>{_YEAR})|\[\s*(?P<square>{_YEAR})\s*\]|"
    rf"\(\s*(?P<round>{_YEAR})\s*\))"
    r"(?!\w)"
)
_NUMERIC = re.compile(r"\[(?P<numbers>[1-9]\d{0,2}(?:\s*(?:[,;–—-])\s*[1-9]\d{0,2})*)\]")
_DOI = re.compile(r"(?:(?:https?://(?:dx\.)?doi\.org/)|(?:doi:\s*))?10\.\d{4,9}/[^\s<>\"{}]+", re.I)
_ENTRY_NUMBER = re.compile(r"^\s*(?:\[(\d{1,3})\]|(\d{1,3})[.)])\s+")
_YEARS = re.compile(rf"\b{_YEAR}\b")
_WORDS = re.compile(r"[^\W\d_]+(?:[-’'][^\W\d_]+)*", re.UNICODE)
_EXCLUDED = {"heading", "reference_entry", "table", "figure", "code", "formula", "header", "footer"}


def _role(block_type):
    return {
        "section_header": "heading",
        "title": "heading",
        "picture": "figure",
        "list": "list_item",
        "text": "paragraph",
        "reference": "reference_entry",
        "bibliography": "reference_entry",
    }.get(block_type, block_type)


def _section_role(title):
    title = re.sub(r"^\s*\d+(?:\.\d+)*[.)]?\s+", "", title).strip().casefold()
    if re.match(r"^(?:references?|bibliography|works cited|literature cited|sources)\b", title):
        return "references"
    if re.match(r"^(?:appendi(?:x|ces)|annex|supplementary)\b", title):
        return "appendix"
    return "body"


def _numbers(text):
    numbers: set[int] = set()
    for part in re.split(r"[,;]", text):
        values = re.split(r"\s*[–—-]\s*", part.strip())
        start = int(values[0])
        end = int(values[-1])
        if end < start or end - start > 50:
            return []
        numbers.update(range(start, end + 1))
    return sorted(numbers)


def _doi_end(text, start, end):
    while end > start:
        value = text[start:end]
        if value[-1] in ".,;:":
            end -= 1
        elif value[-1] in ")]" and value.count(value[-1]) > value.count(
            {")": "(", "]": "["}[value[-1]]
        ):
            end -= 1
        else:
            break
    return end


def _doi_key(text):
    text = text[: _doi_end(text, 0, len(text))]
    return re.sub(r"^.*?(?=10\.)", "", text).casefold()


CitationMatch = tuple[int, int, CitationKind, list[str]]


def _author_matches(text, word_index, year_index) -> Iterator[CitationMatch]:
    for match in _AUTHOR_YEAR.finditer(text):
        start, end = match.span()
        if start and text[start - 1] == "(" and text[end : end + 1] == ")":
            start, end = start - 1, end + 1
        year = match.group("plain") or match.group("square") or match.group("round")
        targets = word_index.get(match.group("author").casefold(), set()) & year_index.get(
            year, set()
        )
        yield start, end, "author_year", sorted(targets) if len(targets) == 1 else []


def _numeric_matches(text, number_index) -> Iterator[CitationMatch]:
    for match in _NUMERIC.finditer(text):
        numbers = _numbers(match.group("numbers"))
        if not numbers:
            continue
        targets = [number_index.get(number, set()) for number in numbers]
        linked = (
            sorted({next(iter(target)) for target in targets})
            if all(len(target) == 1 for target in targets)
            else []
        )
        yield match.start(), match.end(), "numeric", linked


def _doi_matches(text, doi_index) -> Iterator[CitationMatch]:
    for match in _DOI.finditer(text):
        end = _doi_end(text, match.start(), match.end())
        targets = doi_index.get(_doi_key(match.group()), set())
        yield match.start(), end, "doi", sorted(targets) if len(targets) == 1 else []


def inspect_structure(
    document: DocumentArtifact,
    *,
    max_citations: int = 10000,
    max_blocks: int = 100000,
    max_text_chars: int = 5000000,
) -> StructureInspection:
    """Inspect retained text locally; leave source, chunks and generations unchanged.

    Limits truncate inspection with explicit partial diagnostics. An ambiguous or
    missing bibliography target stays detected, with no fabricated reference link.
    """
    if min(max_citations, max_blocks, max_text_chars) <= 0:
        raise ValueError("Structure inspection budgets must be positive")
    sections: list[DocumentSection] = []
    annotations: list[BlockStructure] = []
    diagnostics = []
    ordered = sorted(document.blocks, key=lambda block: block.reading_order)
    blocks = ordered[:max_blocks]
    if len(ordered) > max_blocks:
        diagnostics.append("Structure block budget reached; later blocks were not inspected.")
    active = None
    for block in blocks:
        role = _role(block.type)
        if active is None or role == "heading":
            heading = role == "heading"
            title = block.text.strip() if heading else "Document opening"
            path = list(block.section_path)
            if heading and (not path or path[-1] != title):
                path = [*path, title]
            active = DocumentSection(
                id=identifier("section", document.generation_id, block.block_id),
                title=title,
                path=path,
                heading_block_id=block.block_id if heading else None,
                role=_section_role(title) if heading else "body",
            )
            sections.append(active)
        if active.role == "references" and role not in _EXCLUDED:
            role = "reference_entry"
        active.block_ids.append(block.block_id)
        if block.page_number is not None and block.page_number not in active.page_numbers:
            active.page_numbers.append(block.page_number)
        annotations.append(
            BlockStructure(
                block_id=block.block_id,
                role=role,
                section_id=active.id,
                section_path=list(block.section_path) or list(active.path),
            )
        )

    references = {item.block_id for item in annotations if item.role == "reference_entry"}
    number_index: dict[int, set[str]] = defaultdict(set)
    word_index: dict[str, set[str]] = defaultdict(set)
    year_index: dict[str, set[str]] = defaultdict(set)
    doi_index: dict[str, set[str]] = defaultdict(set)
    scanned_chars = 0
    permitted = set()
    for block in blocks:
        if scanned_chars + len(block.text) > max_text_chars:
            diagnostics.append(
                "Structure text budget reached; later citation text was not inspected."
            )
            break
        scanned_chars += len(block.text)
        permitted.add(block.block_id)
        if block.block_id not in references:
            continue
        match = _ENTRY_NUMBER.match(block.text)
        if match:
            number_index[int(match.group(1) or match.group(2))].add(block.block_id)
        years = set(_YEARS.findall(block.text))
        words = {word.casefold() for word in _WORDS.findall(block.text)}
        for year in years:
            year_index[year].add(block.block_id)
        for word in words:
            word_index[word].add(block.block_id)
        for match in _DOI.finditer(block.text):
            doi_index[_doi_key(match.group())].add(block.block_id)

    count = 0
    for block, annotation in zip(blocks, annotations, strict=True):
        if block.block_id not in permitted or annotation.role in _EXCLUDED or block.synthetic:
            continue
        matches = heapq.merge(
            _author_matches(block.text, word_index, year_index),
            _numeric_matches(block.text, number_index),
            _doi_matches(block.text, doi_index),
            key=lambda item: (item[0], -item[1]),
        )
        previous_end = -1
        for start, end, kind, target_ids in matches:
            if start < previous_end:
                continue
            if count >= max_citations:
                if not any("citation budget" in message.lower() for message in diagnostics):
                    diagnostics.append(
                        "Citation budget reached; additional markers were not inspected."
                    )
                break
            annotation.citations.append(
                CitationAnnotation(
                    id=identifier(
                        "citation", document.generation_id, block.block_id, start, end, kind
                    ),
                    kind=kind,
                    start=start,
                    end=end,
                    text=block.text[start:end],
                    target_block_ids=target_ids,
                    status="matched" if target_ids else "detected",
                )
            )
            previous_end = end
            count += 1
    return StructureInspection(
        document_id=document.document_id,
        generation_id=document.generation_id,
        sections=sections,
        blocks=annotations,
        complete=not diagnostics,
        diagnostics=diagnostics,
    )


def validate_structure(
    inspection: StructureInspection, document: DocumentArtifact
) -> StructureInspection:
    """Conformance boundary for injected inspectors and UI-bound annotations."""
    if (inspection.document_id, inspection.generation_id) != (
        document.document_id,
        document.generation_id,
    ):
        raise ValidationFailure("Structure annotations belong to another document generation")
    blocks = {block.block_id: block for block in document.blocks}
    section_ids = {section.id for section in inspection.sections}
    if len(section_ids) != len(inspection.sections):
        raise ValidationFailure("Structure sections require unique identities")
    membership = {}
    for section in inspection.sections:
        for block_id in section.block_ids:
            if block_id in membership or block_id not in blocks:
                raise ValidationFailure("Structure sections require unique source membership")
            membership[block_id] = section.id
    recorded = set()
    citation_ids = set()
    for annotation in inspection.blocks:
        block = blocks.get(annotation.block_id)
        if (
            block is None
            or annotation.block_id in recorded
            or annotation.section_id not in section_ids
            or membership.get(annotation.block_id) != annotation.section_id
        ):
            raise ValidationFailure("Structure annotations contain invalid source identities")
        recorded.add(annotation.block_id)
        previous_end = 0
        for citation in annotation.citations:
            if (
                citation.id in citation_ids
                or not 0 <= citation.start < citation.end <= len(block.text)
                or citation.start < previous_end
                or block.text[citation.start : citation.end] != citation.text
                or not set(citation.target_block_ids) <= blocks.keys()
                or (citation.status == "matched") != bool(citation.target_block_ids)
            ):
                raise ValidationFailure("Citation annotation lacks exact retained source text")
            citation_ids.add(citation.id)
            previous_end = citation.end
    for section in inspection.sections:
        if not set(section.block_ids) <= recorded or (
            section.heading_block_id is not None
            and section.heading_block_id not in section.block_ids
        ):
            raise ValidationFailure("Structure section contains unavailable source blocks")
    if inspection.complete and recorded != blocks.keys():
        raise ValidationFailure("Complete structure inspection omits source blocks")
    return inspection
