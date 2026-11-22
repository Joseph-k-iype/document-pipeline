"""Seed explicit source counts and declared parameter values for normal assessment."""

import re

from ..errors import ValidationFailure
from ..source_review import source_units
from .quantities import NUMBER, QUALIFIER
from .wire import ContextField, GroundedText, LiteralCandidate, Term

UNIT = r"question-answer\s+pairs|questions|documents|chunks|pages|samples|examples|files|records"
SCALAR_END = r"(?!\w|[.,]\d|[ \t\u00a0\u202f\u2009]*(?:\d|[/+*^−–-]))"
MODIFIER = r"private|internal|test|training|relevant|most|additional|original|retrieved|synthetic|total|input|output|unique"
COUNT = re.compile(
    r"(?<![\w.,+*/^−-])(?P<value>"
    + NUMBER
    + r")(?![\w,])\s+(?P<noun>(?:(?:"
    + MODIFIER
    + r")\s+){0,4}(?P<unit>"
    + UNIT
    + r"))\b",
    re.I,
)
CHUNK = re.compile(
    r"(?P<noun>\b(?:chunks?|segments?|windows?))\s+of\s+(?P<value>"
    + NUMBER
    + r")\s+(?P<unit>characters|tokens|words)\b",
    re.I,
)

TOP = re.compile(
    r"\btop[-\s]+(?P<value>"
    + NUMBER
    + r")\s+(?P<noun>(?:(?:"
    + MODIFIER
    + r")\s+){0,4}(?P<unit>"
    + UNIT
    + r"))\b",
    re.I,
)


def sentence_bounds(text, position):
    begin, end = 0, len(text)
    for match in re.finditer(r"(?<=[.!?])\s+", text):
        if re.search(r"(?:et\s+al|w\.r\.t|e\.g|i\.e)\.$", text[: match.start()], re.I):
            continue
        if match.end() <= position:
            begin = match.end()
        else:
            end = match.start()
            break
    return begin, end


def quantified_candidates(document, primary, catalog):
    owned = {piece["block_id"] for piece in primary if piece["start"] == 0}
    labels: set[str] = set()
    for table in document.tables:
        cells = {(cell.row, cell.column): cell.text for cell in table.cells}
        if cells.get((0, 0), "").strip().casefold() == "parameter":
            labels.update(
                " ".join(re.findall(r"[A-Za-z0-9]+", value))
                for (row, col), value in cells.items()
                if row and col == 0
            )
    candidates, skipped = [], []
    for uid, unit in source_units(document).items():
        if unit["kind"] == "table" or unit["spans"][0]["block_id"] not in owned:
            continue
        text = unit["text"]
        conditional, conditional_values = _conditional_parameters(unit, uid, catalog)
        candidates.extend(conditional)
        facts: list[tuple[str, str, int, int, int, int, tuple[int, int] | None]] = []
        seen_counts = set()
        for pattern in (CHUNK, TOP, COUNT):
            for match in pattern.finditer(text):
                sentence_start, sentence_end = sentence_bounds(text, match.start())
                value_start, value_end = match.span("value")
                if value_start in seen_counts:
                    continue
                if re.search(
                    r"\d[, \t\u00a0\u202f\u2009]+$", text[max(0, value_start - 40) : value_start]
                ):
                    continue
                if re.search(
                    r"\d+\s*(?:to|or|and|[-–])\s*$",
                    text[max(0, value_start - 40) : value_start],
                    re.I,
                ) or re.match(r"\s*(?:to|[-–])\s*\d", text[value_end:]):
                    continue
                if re.match(
                    r"^\s*(?:[-–•]\s*)?(?:For|If|When)\b.{0,100}\b(?:with|having|over|under)\b",
                    text[sentence_start:sentence_end],
                    re.I,
                ):
                    continue
                if re.match(r"\s+or\s+(?:fewer|more|less|greater)\b", text[match.end() :], re.I):
                    continue
                seen_counts.add(value_start)
                subject_start, subject_end = match.span("noun")
                subject_kind = "concept" if pattern is CHUNK else "dataset"
                if pattern is not CHUNK:
                    owners = list(
                        re.finditer(
                            r"\b(?:dataset|test\s+set|training\s+set|corpus)\b",
                            text[sentence_start : match.start()],
                            re.I,
                        )
                    )
                    if owners:
                        subject_start = sentence_start + owners[-1].start()
                        subject_end = sentence_start + owners[-1].end()
                facts.append(
                    (
                        "has-size",
                        subject_kind,
                        subject_start,
                        subject_end,
                        *match.span("value"),
                        match.span("unit"),
                    )
                )
        for label in sorted(labels):
            if not label:
                continue
            pattern = re.compile(
                r"\b(?P<name>"
                + r"[\s_]+".join(map(re.escape, label.split()))
                + r")\b\s*(?:(?:is|of|was|set|to|at|value)\s+|[=:]\s*){0,3}(?P<value>"
                + NUMBER
                + r")"
                + SCALAR_END,
                re.I,
            )
            for match in pattern.finditer(text):
                if match.start("value") in conditional_values:
                    continue
                facts.append(
                    ("has-value", "parameter", *match.span("name"), *match.span("value"), None)
                )
        for index, (
            predicate,
            kind,
            subject_start,
            subject_end,
            value_start,
            value_end,
            unit_range,
        ) in enumerate(facts):
            begin, end = sentence_bounds(text, value_start)
            if predicate == "has-size":
                begin, end = _count_clause_bounds(text, value_start, begin, end)
            if end - begin > 2000:
                skipped.append(
                    {
                        "unit_id": uid,
                        "reason": "Explicit quantity sentence exceeds source context limit",
                    }
                )
                continue
            try:
                subject_ids = catalog.add_unit_range(unit, subject_start, subject_end)
                value_ids = catalog.add_unit_range(unit, value_start, value_end)
                scope_ids = catalog.add_unit_range(unit, begin, end)
                context = [
                    ContextField(role="scope", value=text[begin:end], evidence_ids=scope_ids)
                ]
                qualifier = re.search(r"(" + QUALIFIER + r")\s+$", text[begin:value_start], re.I)
                if qualifier:
                    left = begin + qualifier.start(1)
                    right = begin + qualifier.end(1)
                    context.append(
                        ContextField(
                            role="scope",
                            value=text[left:right],
                            evidence_ids=catalog.add_unit_range(unit, left, right),
                        )
                    )
                if unit_range:
                    left, right = unit_range
                    context.append(
                        ContextField(
                            role="unit",
                            value=text[left:right],
                            evidence_ids=catalog.add_unit_range(unit, left, right),
                        )
                    )
                else:
                    context.append(
                        ContextField(
                            role="parameter",
                            value=text[subject_start:subject_end],
                            evidence_ids=subject_ids,
                        )
                    )
                    role = re.search(
                        r"\b(default|configured|reported)\b",
                        text[max(begin, subject_start - 60) : value_start],
                        re.I,
                    )
                    if role:
                        context.append(
                            ContextField(role="value_role", value=role[0], evidence_ids=scope_ids)
                        )
                candidates.append(
                    LiteralCandidate(
                        id=f"quantity-{uid}-{index}",
                        subject=Term(
                            label=text[subject_start:subject_end],
                            kind=kind,
                            evidence_ids=subject_ids,
                        ),
                        predicate=predicate,
                        object=None,
                        literal=GroundedText(
                            value=text[value_start:value_end], evidence_ids=value_ids
                        ),
                        conditions=(),
                        context=tuple(context),
                        evidence_ids=scope_ids,
                        polarity="positive",
                        modality="asserted",
                    )
                )
            except (ValueError, ValidationFailure):
                skipped.append(
                    {
                        "unit_id": uid,
                        "reason": "Explicit quantity lies outside admitted original source",
                    }
                )
    return candidates, skipped


def _conditional_parameters(unit, uid, catalog):
    """Select explicit `For condition: name = number` clauses without inference."""
    text = unit["text"]
    pattern = re.compile(
        r"(?P<condition>\b(?:For|If|When)\b[^\n:;]{1,180})\s*:\s*"
        r"(?P<name>[A-Za-z][A-Za-z0-9_]*)\s*=\s*(?P<value>" + NUMBER + r")" + SCALAR_END,
        re.I,
    )
    candidates, positions = [], set()
    for index, match in enumerate(pattern.finditer(text)):
        try:
            selected = {
                group: catalog.add_unit_range(unit, *match.span(group))
                for group in ("name", "condition", "value")
            }
            subject_ids = selected["name"]
            condition_ids = selected["condition"]
            scope_ids = catalog.add_unit_range(unit, match.start(), match.end())
            candidates.append(
                LiteralCandidate(
                    id=f"conditional-parameter-{uid}-{index}",
                    subject=Term(label=match["name"], kind="parameter", evidence_ids=subject_ids),
                    predicate="has-value",
                    literal=GroundedText(value=match["value"], evidence_ids=selected["value"]),
                    conditions=(
                        GroundedText(value=match["condition"], evidence_ids=condition_ids),
                    ),
                    context=(
                        ContextField(
                            role="parameter", value=match["name"], evidence_ids=subject_ids
                        ),
                        ContextField(role="scope", value=match[0], evidence_ids=scope_ids),
                    ),
                    evidence_ids=scope_ids,
                    polarity="positive",
                    modality="conditional",
                )
            )
            positions.add(match.start("value"))
        except ValidationFailure:
            # A non-admitted clause cannot supply a candidate or replace generation.
            continue
    return candidates, positions


def _count_clause_bounds(text, value_start, begin, end):
    """Keep parallel, explicitly counted cohorts from sharing one undivided scope."""
    if len(list(COUNT.finditer(text, begin, end))) < 2:
        return begin, end
    delimiters = list(
        re.finditer(
            r";\s*|(?:,\s*(?:(?:and|or|but)\s+)?|\b(?:and|or|but)\s+)"
            r"(?=(?:(?:another|additional)\s+)?" + COUNT.pattern + r")",
            text[begin:end],
            re.I,
        )
    )
    left, right = begin, end
    for delimiter in delimiters:
        if begin + delimiter.end() <= value_start:
            left = begin + delimiter.end()
        elif begin + delimiter.start() > value_start:
            right = begin + delimiter.start()
            break
    return left, right
