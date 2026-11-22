"""Keep source descriptions in context, and explicit hypotheses in conditions."""

import re

from ..errors import ValidationFailure
from .wire import ContextField

INTRO = re.compile(
    r"^\s*(?:if|for|when|unless|given|let|assumptions?|assuming|under|provided)\b", re.I
)


def is_hypothesis(value, proof=""):
    if INTRO.match(value) or re.search(r"\bfor\s+(?:an?\s+)?fixed\b", value, re.I):
        return True
    value = " ".join(value.split())
    proof = " ".join(proof.split())
    position = proof.find(value)
    return bool(
        position > 0
        and re.search(
            r"\b(?:if|when|unless|given|assuming|under|provided)\b[^.!?;]{0,100}$",
            proof[:position],
            re.I,
        )
    )


def qualify_conditions(candidate, catalog):
    if candidate.predicate == "concludes":
        return candidate
    conditions = []
    context = list(candidate.context)
    for condition in candidate.conditions:
        try:
            value = catalog.copied(condition.value, condition.evidence_ids)
        except ValidationFailure:
            return candidate
        proof = " ".join(s.quote for s in catalog.selected(condition.evidence_ids))
        if is_hypothesis(value, proof):
            conditions.append(condition)
        elif not any(c.role == "scope" and c.value == value for c in context):
            context.append(
                ContextField(role="scope", value=value, evidence_ids=condition.evidence_ids)
            )
    modality = candidate.modality
    if candidate.conditions and not conditions and modality == "conditional":
        modality = "asserted"
    return candidate.model_copy(
        update={"conditions": tuple(conditions), "context": tuple(context), "modality": modality}
    )
