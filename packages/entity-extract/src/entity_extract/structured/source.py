"""Bounded original context with explicit local evidence catalogs."""

import re

from ..errors import ValidationFailure
from ..grounding import _locate
from ..models import EvidenceSpan
from ..source_review import source_units
from .references import reference_diagnostics, typed_references


class SourceContext(list):
    reference_diagnostics: list[dict]


def contextual_source(document, primary, *, limit=12000):
    selected = SourceContext(primary)
    seen = {(p["block_id"], p["start"], p["text"]) for p in selected}
    units = source_units(document)
    local_ids = {p["block_id"] for p in primary}
    local_text = " ".join(p["text"] for p in primary)
    refs = typed_references(local_text)
    selected.reference_diagnostics = reference_diagnostics(document, local_text)
    positions = {b.block_id: i for i, b in enumerate(document.blocks)}
    first_primary = min((positions[p["block_id"]] for p in primary), default=0)
    from .ambient import ambient_conditions

    ambient_budget = 0
    for block_id in sorted(local_ids, key=positions.__getitem__):
        for declaration in ambient_conditions(document, block_id):
            refs.update(typed_references(declaration.text))
            for span in declaration.spans:
                key = (span.block_id, span.start, span.quote)
                if key not in seen and ambient_budget + len(span.quote) <= limit:
                    selected.append(
                        {"block_id": span.block_id, "start": span.start, "text": span.quote}
                    )
                    seen.add(key)
                    ambient_budget += len(span.quote)
    if re.search(r"\bour\s+(?:system|model|framework|method|algorithm)\b", local_text, re.I):
        from .identity import named_declarations

        for declaration in named_declarations(document):
            span = declaration.span
            key = (span.block_id, span.start, span.quote)
            if key not in seen and ambient_budget + len(span.quote) <= limit:
                selected.append(
                    {"block_id": span.block_id, "start": span.start, "text": span.quote}
                )
                seen.add(key)
                ambient_budget += len(span.quote)
    # Layout can split a qualifying sentence across paragraph/page blocks. Admit
    # its immediate continuation without treating context as primary facts.
    for block_id in sorted(local_ids, key=positions.__getitem__):
        index = positions[block_id]
        block = document.blocks[index]
        if block.type != "paragraph" or re.search(r"[.!?][\"')\]]*\s*$", block.text):
            continue
        for following in document.blocks[index + 1 : index + 3]:
            if following.type != "paragraph" or following.page_number not in {
                block.page_number,
                (block.page_number or 0) + 1,
            }:
                break
            key = (following.block_id, 0, following.text)
            if key not in seen and ambient_budget + len(following.text) <= limit:
                selected.append(
                    {"block_id": following.block_id, "start": 0, "text": following.text}
                )
                seen.add(key)
                ambient_budget += len(following.text)
            if re.search(r"[.!?][\"')\]]*\s*$", following.text):
                break
    ranked = []
    for unit in units.values():
        heading = re.match(
            r"^\W*(Assumption|Theorem|Corollary|Definition|Lemma|Proposition)\s+([A-Z]?\d*(?:\.\d+)+|\d+)",
            unit["text"],
        )
        local = any(s["block_id"] in local_ids for s in unit["spans"])
        explicit = bool(heading and (heading[1], heading[2]) in refs)
        ambient = bool(
            heading
            and heading[1] == "Assumption"
            and positions[unit["spans"][0]["block_id"]] < first_primary
        )
        if local or explicit or ambient:
            ranked.append(
                (
                    0 if local else 1 if explicit else 2,
                    -positions[unit["spans"][0]["block_id"]] if ambient else 0,
                    unit,
                )
            )
    budget = ambient_budget
    for _, _, unit in sorted(ranked, key=lambda entry: entry[:2]):
        for span in unit["spans"]:
            piece = {"block_id": span["block_id"], "start": span["start"], "text": span["quote"]}
            key = (piece["block_id"], piece["start"], piece["text"])
            if key not in seen and budget + len(piece["text"]) <= limit:
                selected.append(piece)
                seen.add(key)
                budget += len(piece["text"])
    # A title enables an evidenced publication endpoint for the first author list.
    if document.blocks:
        b = document.blocks[0]
        key = (b.block_id, 0, b.text)
        if key not in seen and len(b.text) + budget <= limit:
            selected.append({"block_id": b.block_id, "start": 0, "text": b.text})
    return selected


def sentence_boundaries(text):
    return [
        m.end()
        for m in re.finditer(r"(?<=[.!?])\s+", text)
        if not re.search(r"(?:et\s+al|w\.r\.t|e\.g|i\.e)\.\s*$", text[: m.end()])
        and not re.match(r"[.,]", text[m.end() :])
        and not re.search(r"(?:\.\s*){2,}$", text[: m.end()])
    ]


class Catalog:
    def __init__(self, document, admitted, primary):
        blocks = {b.block_id: b for b in document.blocks}
        self.document = document
        self.admitted = admitted
        self.primary_ids = {p["block_id"] for p in primary}
        self.spans = {}
        self.rows = []
        primary_ids = {p["block_id"] for p in primary}
        for index, piece in enumerate(admitted):
            if not piece["text"].strip():
                continue
            block = blocks[piece["block_id"]]
            if block.text[piece["start"] : piece["start"] + len(piece["text"])] != piece["text"]:
                raise ValidationFailure("Catalog context differs from original source")
            text = piece["text"]
            boundaries = sentence_boundaries(text)
            begin = 0
            for part, end in enumerate([*boundaries, len(text)]):
                if not text[begin:end].strip():
                    begin = end
                    continue
                eid = f"e{index}_{part}"
                span = EvidenceSpan(
                    block_id=block.block_id,
                    start=piece["start"] + begin,
                    end=piece["start"] + end,
                    quote=text[begin:end],
                    evidence_refs=tuple(block.evidence_refs),
                )
                self.spans[eid] = span
                self.rows.append(
                    {
                        "id": eid,
                        "page": block.page_number,
                        "block_id": block.block_id,
                        "primary": block.block_id in primary_ids,
                        "text": span.quote,
                        "ocr_derived": bool(block.extensions.get("ocr_derived", False)),
                    }
                )
                begin = end

    def add(self, span):
        if not any(
            p["block_id"] == span.block_id
            and p["start"] <= span.start
            and span.end <= p["start"] + len(p["text"])
            for p in self.admitted
        ):
            raise ValidationFailure("Selected numbered span lies outside admitted original context")
        for eid, existing in self.spans.items():
            if existing == span:
                return eid
        block = next(b for b in self.document.blocks if b.block_id == span.block_id)
        if block.text[span.start : span.end] != span.quote:
            raise ValidationFailure("Selected numbered span differs from original source")
        eid = "n" + str(len(self.spans))
        self.spans[eid] = span
        self.rows.append(
            {
                "id": eid,
                "page": block.page_number,
                "block_id": block.block_id,
                "primary": block.block_id in self.primary_ids,
                "text": span.quote,
                "ocr_derived": bool(block.extensions.get("ocr_derived", False)),
            }
        )
        return eid

    def add_unit_range(self, unit, start, finish):
        ids = []
        offset = 0
        for source in unit["spans"]:
            left = max(start, offset)
            right = min(finish, offset + len(source["quote"]))
            if left < right:
                local_left = left - offset
                local_right = right - offset
                ids.append(
                    self.add(
                        EvidenceSpan(
                            block_id=source["block_id"],
                            start=source["start"] + local_left,
                            end=source["start"] + local_right,
                            quote=source["quote"][local_left:local_right],
                            evidence_refs=source["evidence_refs"],
                        )
                    )
                )
            offset += len(source["quote"]) + 1
        return tuple(ids)

    def selected(self, ids):
        if not ids or set(ids) - set(self.spans):
            raise ValidationFailure("Structured candidate selected unknown evidence")
        return tuple(self.spans[i] for i in dict.fromkeys(ids))

    def copied(self, value, ids):
        spans = self.selected(ids)
        if value is None:
            return " ".join(s.quote for s in spans).strip()
        if value in " ".join(s.quote for s in spans):
            return value
        ordered = sorted(spans, key=lambda span: span.start)
        if len({span.block_id for span in spans}) == 1 and list(spans) == ordered:
            block = next(b for b in self.document.blocks if b.block_id == spans[0].block_id)
            if all(
                left.end <= right.start and not block.text[left.end : right.start].strip()
                for left, right in zip(spans, spans[1:], strict=False)
            ):
                text = block.text[spans[0].start : spans[-1].end]
                return _locate(value, [{"block_id": block.block_id, "start": 0, "text": text}])[
                    "quote"
                ]
        return _locate(
            value, [{"block_id": str(i), "start": 0, "text": s.quote} for i, s in enumerate(spans)]
        )["quote"]
