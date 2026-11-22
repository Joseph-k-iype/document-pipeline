"""Carry explicit section-wide declarations into numbered conclusion qualifiers."""

import re
from dataclasses import dataclass

from ..models import EvidenceSpan
from .source import sentence_boundaries
from .wire import GroundedText

DECLARATION = re.compile(
    r"\bthroughout\s+this\s+section\b|\bwe\s+continue\s+to\s+work\s+under\s+Assumptions?\b|\bfor\s+the\s+(?:rest|remainder)\s+of\s+(?:this|the)\s+section\b",
    re.I,
)


@dataclass(frozen=True)
class AmbientCondition:
    text: str
    spans: tuple[EvidenceSpan, ...]


def _section(block, previous):
    heading = re.match(r"^(\d+)\s*\n(?=[A-Z][A-Za-z -]{3,})", block.text.strip())
    if not heading and block.type == "heading":
        heading = re.match(r"^(\d+)\s+(?=[A-Z])", block.text.strip())
    if heading:
        return heading[1]
    if block.text.strip().casefold() in {"references", "bibliography"}:
        return None
    return previous


def ambient_conditions(document, block_id):
    blocks = list(document.blocks)
    target = next(i for i, b in enumerate(blocks) if b.block_id == block_id)
    section = None
    declarations: list[AmbientCondition] = []
    for index, block in enumerate(blocks[:target]):
        current = _section(block, section)
        if current != section:
            declarations = []
            section = current
        marker = DECLARATION.search(block.text)
        if marker is None or section is None:
            continue
        selected = [block]
        for following in blocks[index + 1 : index + 4]:
            if _section(following, section) != section or following.type == "heading":
                break
            selected.append(following)
        text = " ".join(b.text for b in selected)
        stop = next((m.start() for m in re.finditer(r"(?<=[.!?])\s+", text[marker.end() :])), None)
        if stop is None:
            # An incomplete declaration cannot become an invented condition.
            end = len(block.text) if block.text.rstrip().endswith(".") else None
        else:
            end = marker.end() + stop
        if end is None:
            continue
        start = (
            0
            if re.match(r"^\W*Assumption\s+", block.text)
            else max((b for b in sentence_boundaries(text) if b <= marker.start()), default=0)
        )
        spans = []
        offset = 0
        for source in selected:
            left, right = max(start, offset), min(end, offset + len(source.text))
            if left < right:
                spans.append(
                    EvidenceSpan(
                        block_id=source.block_id,
                        start=left - offset,
                        end=right - offset,
                        quote=source.text[left - offset : right - offset],
                        evidence_refs=tuple(source.evidence_refs),
                    )
                )
            offset += len(source.text) + 1
        value = " ".join(s.quote for s in spans).strip()
        if value and len(value) <= 2000:
            declarations.append(AmbientCondition(value, tuple(spans)))
    if _section(blocks[target], section) != section:
        return ()
    return tuple(declarations)


def qualify_ambient(candidate, catalog):
    if candidate.predicate != "concludes":
        return candidate
    subject_spans = catalog.selected(candidate.subject.evidence_ids)
    conditions = list(candidate.conditions)
    for declaration in ambient_conditions(catalog.document, subject_spans[0].block_id):
        if any(
            c.value and " ".join(c.value.split()) == " ".join(declaration.text.split())
            for c in conditions
        ):
            continue
        ids = tuple(catalog.add(span) for span in declaration.spans)
        conditions.append(GroundedText(value=declaration.text, evidence_ids=ids))
    return candidate.model_copy(update={"conditions": tuple(conditions)})
