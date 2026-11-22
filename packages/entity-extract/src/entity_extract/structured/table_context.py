"""Select explicit caption, dataset and owner wording for native tables."""

import re

from ..models import EvidenceSpan


def table_context(document, table, *, parameter):
    blocks = list(document.blocks)
    index = next(i for i, b in enumerate(blocks) if b.block_id == table.block_id)
    page = blocks[index].page_number
    nearby = blocks[max(0, index - 4) : index] + blocks[index + 1 : index + 4]
    nearby = [
        b
        for b in nearby
        if b.page_number == page and b.block_id not in {t.block_id for t in document.tables}
    ]
    caption = next(
        (
            b
            for b in blocks[index + 1 : index + 4]
            if b.page_number == page and re.match(r"^Table\s+\d+", b.text)
        ),
        None,
    )
    if caption is None:
        caption = next(
            (
                b
                for b in reversed(blocks[max(0, index - 2) : index])
                if b.page_number == page and re.match(r"^Table\s+\d+", b.text)
            ),
            None,
        )
    selected = []

    def add(role, value, block):
        if len(value) > 2000:
            return
        span = EvidenceSpan(
            block_id=block.block_id,
            start=0,
            end=len(block.text),
            quote=block.text,
            evidence_refs=tuple(block.evidence_refs),
        )
        selected.append((role, value, span))

    if caption:
        add("experiment", caption.text, caption)
        owner = re.search(r"\bAll\s+(.+?)\s+configurations\b", caption.text, re.I)
        if parameter and owner:
            add("owner", owner[1], caption)
    if not parameter:
        for block in reversed(blocks[max(0, index - 4) : index]):
            if block not in nearby:
                continue
            value = re.search(r"\b\d+\s+(?:test\s+)?questions\b", block.text, re.I)
            if value:
                add("dataset", value[0], block)
                model = re.search(
                    r"\b([A-Z][A-Za-z0-9_.-]*\d[A-Za-z0-9_.-]*)\s+model\b", block.text
                )
                if model:
                    add("model", model[1], block)
                break
    elif caption:
        matched_number = re.match(r"^Table\s+(\d+)", caption.text)
        if matched_number is None:
            return selected
        number = matched_number[1]
        for block in blocks:
            if block is caption or not re.search(
                r"\bTable\s+" + re.escape(number) + r"\b", block.text
            ):
                continue
            owner = re.search(
                r"\bfor\s+(?:our\s+|the\s+)?([A-Z][A-Za-z0-9_.-]*\d[A-Za-z0-9_.-]*)\b", block.text
            )
            if owner:
                add("owner", owner[1], block)
                break
    return selected
