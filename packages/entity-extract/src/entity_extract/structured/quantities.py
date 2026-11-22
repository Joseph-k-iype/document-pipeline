"""Keep explicit source numeric qualifiers when selecting an atomic value."""

import re

from .wire import ContextField

NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
QUALIFIER = r"approximately|about|around|at least|at most|more than|less than|up to"


def qualify_numeric(candidate, catalog):
    if candidate.literal is None or candidate.literal.value is None:
        return candidate
    value = candidate.literal.value.strip()
    atom = re.fullmatch(r"(?:(?:" + QUALIFIER + r")\s+)?(" + NUMBER + r")", value, re.I)
    if atom is None:
        return candidate
    number = atom[1]
    pattern = r"(?<![\w.])" + re.escape(number) + r"(?![\w.]|\d)"
    occurrences = {}
    for span in catalog.selected(candidate.literal.evidence_ids):
        for match in re.finditer(pattern, span.quote):
            prefix = re.search(r"(" + QUALIFIER + r")\s+$", span.quote[: match.start()], re.I)
            occurrences[(span.block_id, span.start + match.start())] = prefix[1] if prefix else None
    if len(occurrences) != 1:
        return candidate
    qualifier = next(iter(occurrences.values()))
    if qualifier is None:
        return candidate
    context = list(candidate.context)
    if not any(qualifier.casefold() in c.value.casefold() for c in context) and not any(
        c.value and qualifier.casefold() in c.value.casefold() for c in candidate.conditions
    ):
        context.append(
            ContextField(role="scope", value=qualifier, evidence_ids=candidate.literal.evidence_ids)
        )
    return candidate.model_copy(
        update={
            "literal": candidate.literal.model_copy(update={"value": number}),
            "context": tuple(context),
        }
    )


def qualify_source_modality(candidate, catalog):
    if candidate.predicate in {"has-capability", "used-for"} and candidate.modality == "asserted":
        source = " ".join(
            " ".join(s.quote.split()) for s in catalog.selected(candidate.evidence_ids)
        )
        endpoint = " ".join(candidate.object.label.split()) if candidate.object is not None else ""
        clauses = re.split(r"[;.!?]\s+", source)
        relevant = [c for c in clauses if endpoint and endpoint in c]
        if any(
            re.search(
                r"\b(?:seek|aim|plan|intend)s?\s+to\b|\bwill\b|\bobjective\b[^;.!?]{0,200}\bdevelop(?:ing)?\b",
                c,
                re.I,
            )
            for c in relevant
        ):
            return candidate.model_copy(update={"modality": "planned"})
    if (
        candidate.predicate != "has-limitation"
        or candidate.modality != "asserted"
        or candidate.literal is None
    ):
        return candidate
    from ..errors import ValidationFailure

    try:
        literal = catalog.copied(candidate.literal.value, candidate.literal.evidence_ids)
    except ValidationFailure:
        return candidate  # Assembly reports the precise failed field and source surfaces.
    source = " ".join(" ".join(s.quote.split()) for s in catalog.selected(candidate.evidence_ids))
    if re.search(
        r"\b(?:can|may|might|could)\s+(?:not\s+)?(?:always\s+)?(?:be\s+)?" + re.escape(literal),
        source,
        re.I,
    ):
        return candidate.model_copy(update={"modality": "possible"})
    if re.search(
        r"\b(?:(?:can|could)\s+(?:not\s+)?(?:always\s+)?be|(?:might|may))\b", literal, re.I
    ):
        return candidate.model_copy(update={"modality": "possible"})
    return candidate
