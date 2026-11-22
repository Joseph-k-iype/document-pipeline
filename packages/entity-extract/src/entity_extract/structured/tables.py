"""Materialize native table cells without asking a model to copy numbers."""

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from ..models import AssertionProposal, EntityProposal, EvidenceSpan, ModelOutput
from ..semantic import AssertionQualifiers, ClaimContext, FieldSupport
from .table_context import table_context
from .vocabulary import CLASS, PROPERTY


@dataclass
class TableBatch:
    output: ModelOutput
    cells: list[dict]
    admitted: list[dict] = field(default_factory=list)


def _label(text):
    # Native extraction sometimes places underscore glyphs on their own line.
    return text.splitlines()[0].strip()


def table_candidates(document, admitted):
    owned = {p["block_id"] for p in admitted if p["start"] == 0}
    blocks = {b.block_id: b for b in document.blocks}
    entities, assertions, accounting = [], [], []
    extra_admitted = {}
    for table in document.tables:
        if table.block_id not in owned:
            continue
        block = blocks[table.block_id]
        cells = {(c.row, c.column): c for c in table.cells}
        if not cells:
            continue
        rows, columns = max(r for r, _ in cells) + 1, max(c for _, c in cells) + 1
        reconstructed = (
            "\n".join("\t".join(cells[(r, c)].text for c in range(columns)) for r in range(rows))
            if len(cells) == rows * columns
            else ""
        )
        exact = reconstructed == block.text and all(
            c.row_span == c.column_span == 1 for c in table.cells
        )
        offsets, offset = {}, 0
        for r in range(rows):
            for c in range(columns):
                cell = cells.get((r, c))
                if cell:
                    offsets[(r, c)] = offset
                    offset += len(cell.text) + 1
        headers = {c: _label(cells[(0, c)].text) for c in range(columns) if (0, c) in cells}
        parameter = headers.get(0, "").casefold() == "parameter"
        extra_context = table_context(document, table, parameter=parameter)
        for _, _, selected_span in extra_context:
            extra_admitted[selected_span.block_id] = {
                "block_id": selected_span.block_id,
                "start": selected_span.start,
                "text": selected_span.quote,
            }
        system_col = next((c for c, h in headers.items() if h.casefold() == "system"), None)
        subject_col = next(
            (
                c
                for c, h in headers.items()
                if h.casefold() in {"llm agent", "model", "algorithm", "task"}
            ),
            None,
        )
        if parameter:
            subject_col = 0

        def span(row, column, cells=cells, offsets=offsets, block=block):
            cell = cells[(row, column)]
            start = offsets[(row, column)]
            return EvidenceSpan(
                block_id=block.block_id,
                start=start,
                end=start + len(cell.text),
                quote=cell.text,
                evidence_refs=tuple(block.evidence_refs),
            )

        for row in range(1, rows):
            for column in range(columns):
                if parameter and column == 0:
                    continue
                if not parameter and column in {subject_col, system_col}:
                    continue
                if parameter and headers.get(column, "").casefold() in {
                    "description",
                    "notes",
                    "explanation",
                }:
                    continue  # Description is context, not another setting value.
                cell = cells.get((row, column))
                value = cell.text if cell else ""
                record = {
                    "table_id": table.table_id,
                    "row": row,
                    "column": column,
                    "value": value,
                    "status": "needs_review",
                    "reason": "Unresolved native layout or value",
                }
                if subject_col is None:
                    record["reason"] = (
                        "Unrecognized native subject header; no entity kind is inferred"
                    )
                    accounting.append(record)
                    continue
                if not exact or not value.strip():
                    accounting.append(record)
                    continue
                if not parameter:
                    try:
                        if not Decimal(value).is_finite():
                            raise InvalidOperation()
                    except InvalidOperation:
                        record["reason"] = "Unsupported nonnumeric result cell"
                        accounting.append(record)
                        continue
                subject_cell = (row, 0 if parameter else subject_col)
                label = _label(cells[subject_cell].text)
                subject_kind = (
                    "parameter"
                    if parameter
                    else "task"
                    if headers.get(subject_col, "").casefold() == "task"
                    else "algorithm"
                    if headers.get(subject_col, "").casefold() == "algorithm"
                    else "model"
                )
                spans = [span(*subject_cell), span(0, column), span(row, column)]
                context: list[ClaimContext] = []
                support: list[FieldSupport] = []

                def add_context(role, text, index, context=context, support=support):
                    context.append(ClaimContext(role=role, value=text))
                    support.append(
                        FieldSupport(
                            field=f"/context/{len(context) - 1}", evidence_indices=(index,)
                        )
                    )

                if parameter:
                    predicate = "has-value"
                    add_context("parameter", label, 0)
                    add_context("value_role", headers[column], 1)
                else:
                    add_context("task" if subject_kind == "task" else "model", label, 0)
                    if system_col is not None:
                        spans.append(span(row, system_col))
                        add_context("system", _label(cells[(row, system_col)].text), len(spans) - 1)
                    header = cells[(0, column)].text
                    threshold = re.search(r"@\s*(\d+(?:\.\d+)?)", header)
                    metric = header.split("@")[0].strip()
                    predicate = (
                        "has-accuracy"
                        if metric.casefold() == "accuracy"
                        else "has-similarity"
                        if metric.casefold() == "similarity"
                        else "has-measurement"
                    )
                    add_context("metric", metric, 1)
                    if threshold:
                        add_context("threshold", threshold[1], 1)
                local_id = f"table-{table.table_id}-{row}-{column}"
                for role, text, selected_span in extra_context:
                    if role == "model" and subject_kind == "model":
                        continue
                    if selected_span not in spans:
                        spans.append(selected_span)
                    add_context(role, text, spans.index(selected_span))
                entities.append(
                    EntityProposal(
                        local_id=local_id,
                        label=label,
                        class_uri=CLASS + subject_kind,
                        evidence=(spans[0],),
                    )
                )
                support.extend(
                    FieldSupport(field=f, evidence_indices=indices)
                    for f, indices in [
                        ("/subject", (0,)),
                        ("/literal", (2,)),
                        ("/predicate", (1,)),
                        ("/polarity", (1, 2)),
                        ("/modality", (1, 2)),
                    ]
                )
                q = AssertionQualifiers(
                    polarity="positive",
                    modality="asserted",
                    context=tuple(context),
                    field_support=tuple(support),
                    scope_id=table.table_id,
                    semantic_status="supported",
                )
                assertions.append(
                    AssertionProposal(
                        subject=local_id,
                        predicate_uri=PROPERTY + predicate,
                        literal=value,
                        evidence=tuple(spans),
                        qualifiers=q,
                    )
                )
                record.update(
                    status="supported",
                    reason="Exact native cell/header mapping",
                    proposal_index=len(assertions) - 1,
                )
                accounting.append(record)
    return TableBatch(
        ModelOutput(entities=tuple(entities), assertions=tuple(assertions)),
        accounting,
        list(extra_admitted.values()),
    )
