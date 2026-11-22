"""Prioritize explicit scientific bounds/limitations and retain their source scope."""

import re

from ..errors import ValidationFailure
from .source import sentence_boundaries
from .wire import ContextField, GroundedText

PROCESSING = re.compile(r"\b(?:embedded|encoded|stored|segmented)\s+(?:by|using|with|into)\b", re.I)
SIGNAL = re.compile(
    r"\b(?:quadratic|exponential|polynomial|at most|cannot|sampling|latency)\b|\b(?:not satisfied|might not|may not|can be verbose)\b",
    re.I,
)


def bibliography_blocks(document):
    selected = set()
    active = False
    for block in document.blocks:
        text = block.text.strip()
        if text.casefold() in {"references", "bibliography"}:
            active = True
        elif active and (
            block.type == "heading"
            or re.match(r"^(?:[A-Z](?:\.\d+)?\s*\n|Appendix\s+[A-Z]\b)", text)
        ):
            active = False
        if active:
            selected.add(block.block_id)
    return selected


def focus_targets(catalog):
    targets = []
    seen = set()
    for row in catalog.rows:
        if (
            not row["primary"]
            or not (SIGNAL.search(row["text"]) or PROCESSING.search(row["text"]))
            or row["block_id"] in seen
        ):
            continue
        if re.match(r"\W*Proof\b", row["text"], re.I):
            continue
        seen.add(row["block_id"])
        targets.append(
            {
                "evidence_id": row["id"],
                "task": (
                    "Recover explicit processing operations: input processed-with the named embedding/storage instrument; preserve each named instrument and input. Separate operations. Never use a whole source sentence as either endpoint."
                    if PROCESSING.search(row["text"])
                    else "Extract the explicit bound/complexity or limitation, preserving the named example/family, all conditions and scope. Growth words are has-complexity, never has-size. Do not return a proof heading."
                ),
            }
        )
    return targets[:12]


def qualify_scope(candidate, catalog):
    proof = " ".join(s.quote for s in catalog.selected(candidate.evidence_ids))
    if (
        candidate.predicate
        in {"has-capability", "used-for", "uses", "processed-with", "implements"}
        and re.search(r"\bcase study\b", proof, re.I)
        and len(proof) <= 2000
    ):
        if not any(c.role == "example" and c.value == proof for c in candidate.context):
            candidate = candidate.model_copy(
                update={
                    "context": (
                        *candidate.context,
                        ContextField(
                            role="example", value=proof, evidence_ids=candidate.evidence_ids
                        ),
                    )
                }
            )
    if candidate.predicate in {"has-accuracy", "has-similarity", "has-measurement"} and re.search(
        r"\bTable\s+\d+\b", proof
    ):
        if len(proof) <= 2000 and not any(
            c.role == "experiment" and c.value == proof for c in candidate.context
        ):
            candidate = candidate.model_copy(
                update={
                    "context": (
                        *candidate.context,
                        ContextField(
                            role="experiment", value=proof, evidence_ids=candidate.evidence_ids
                        ),
                    )
                }
            )
    if candidate.predicate not in {"has-bound", "has-complexity", "has-limitation"}:
        return candidate
    spans = catalog.selected(candidate.evidence_ids)
    block = next(b for b in catalog.document.blocks if b.block_id == spans[0].block_id)
    if len(block.text) > 2000:
        return candidate
    try:
        scope_ids = tuple(
            catalog.add(
                s.model_copy(update={"start": 0, "end": len(block.text), "quote": block.text})
            )
            for s in spans[:1]
        )
    except ValidationFailure:
        return candidate
    context = list(candidate.context)
    if not any(c.role == "scope" and c.value == block.text for c in context):
        context.append(ContextField(role="scope", value=block.text, evidence_ids=scope_ids))
    basis = " ".join(s.quote for s in spans)
    if candidate.literal is not None:
        try:
            value = catalog.copied(candidate.literal.value, candidate.literal.evidence_ids)
        except ValidationFailure:
            return candidate  # Assembly supplies the field-specific source error.
        cuts = [0, *sentence_boundaries(basis), len(basis)]
        sentences = [basis[a:b].strip() for a, b in zip(cuts, cuts[1:], strict=False)]
        matched = [
            sentence
            for sentence in sentences
            if " ".join(value.split()) in " ".join(sentence.split())
        ]
        if len(sentences) > 1:
            basis = matched[0] if len(matched) == 1 else value
    conditions = list(candidate.conditions)
    dropped = ()
    if candidate.literal is not None:
        dropped = forward_fixed_conditions(value, [c.value or "" for c in conditions], block.text)
        conditions = [c for i, c in enumerate(conditions) if i not in dropped]

    prefix = re.match(r"\W*(?:Remark\s+[A-Z]?\.?\d+\.\s*)?(For\b[^,\n]{1,300}),", basis)
    conditions_text = [prefix[1]] if prefix else []
    conditions_text += [
        m[0] for m in re.finditer(r"\bfor\s+(?:an?\s+)?fixed\s+[A-Za-z]\b", basis, re.I)
    ]
    for value in conditions_text:
        if not any(c.value and value.casefold() in c.value.casefold() for c in conditions):
            conditions.append(GroundedText(value=value, evidence_ids=scope_ids))
    return candidate.model_copy(
        update={
            "conditions": tuple(conditions),
            "context": tuple(context),
            "modality": "asserted"
            if dropped and not conditions and candidate.modality == "conditional"
            else (
                "conditional"
                if conditions and candidate.modality == "asserted"
                else candidate.modality
            ),
        }
    )


def forward_fixed_conditions(literal, conditions, text):
    """Find qualifiers whose only local occurrence follows a different fact."""
    text = " ".join(text.split()).casefold()
    literal = " ".join(literal.split()).casefold()
    if not literal or text.count(literal) != 1:
        return ()
    begin = text.index(literal)
    end = next((b for b in sentence_boundaries(text) if b > begin), len(text))
    bad = []
    for i, condition in enumerate(conditions):
        fixed = re.search(r"\bfixed\s+([a-z])\b", condition, re.I)
        if fixed:
            occurrences = list(
                re.finditer(r"\bfixed\s+" + re.escape(fixed[1].casefold()) + r"\b", text)
            )
            if occurrences and all(m.start() >= end for m in occurrences):
                bad.append(i)
    return tuple(bad)
