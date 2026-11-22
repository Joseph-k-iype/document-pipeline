"""Construct public candidates from checked source fields, not model offsets."""

import re

from ..errors import ValidationFailure
from ..models import AssertionProposal, EntityProposal, ModelOutput
from ..semantic import AssertionQualifiers, ClaimContext, FieldSupport
from .vocabulary import CLASS, KINDS, PROPERTY


def assemble(candidate, catalog, *, status="supported"):
    entities = []
    selected = []
    fields = {}

    def field(name, ids):
        indices = []
        for span in catalog.selected(ids):
            if span not in selected:
                selected.append(span)
            indices.append(selected.index(span))
        fields[name] = tuple(dict.fromkeys(indices))

    def copy_value(name, value, ids):
        try:
            return catalog.copied(value, ids)
        except ValidationFailure as error:
            quotes = " | ".join(s.quote for s in catalog.selected(ids))
            raise ValidationFailure(
                f"Structured {name} value {value!r} is not an exact source surface. Select a verbatim value from: {quotes[:1800]}"
            ) from error

    def term(value, suffix):
        if value.kind not in KINDS:
            raise ValidationFailure("Unknown structured entity kind")
        label = copy_value("entity label", value.label, value.evidence_ids)
        spans = catalog.selected(value.evidence_ids)
        if value.kind != "publication" and re.match(
            r"^(?:We|I)\s+(?:use|employ|fine[- ]?tune|propose|show|provide|find|construct|derive|consider|study|perform)\b",
            label,
            re.I,
        ):
            raise ValidationFailure(
                "A source sentence is not an entity name; select the actual noun/name surface"
            )
        if not any(re.search(r"(?<!\w)" + re.escape(label) + r"(?!\w)", s.quote) for s in spans):
            raise ValidationFailure("Structured entity is a partial token")
        if value.kind == "person" and " and " in label:
            raise ValidationFailure("A coordinated author list is not one person")
        local = candidate.id + suffix
        entities.append(
            EntityProposal(
                local_id=local, label=label, class_uri=CLASS + value.kind, evidence=spans
            )
        )
        field("/subject" if suffix == ":s" else "/object", value.evidence_ids)
        return local

    subject = term(candidate.subject, ":s")
    object_id = term(candidate.object, ":o") if candidate.object else None
    literal = (
        copy_value("literal", candidate.literal.value, candidate.literal.evidence_ids)
        if candidate.literal
        else None
    )
    if candidate.literal:
        field("/literal", candidate.literal.evidence_ids)
    for name in ("/predicate", "/polarity", "/modality"):
        field(name, candidate.evidence_ids)
    conditions = []
    for index, condition in enumerate(candidate.conditions):
        conditions.append(copy_value("condition", condition.value, condition.evidence_ids))
        field(f"/conditions/{index}", condition.evidence_ids)
    context = []
    for index, value in enumerate(candidate.context):
        if value.entity_id is not None:
            raise ValidationFailure("Wire context cannot invent canonical entity identities")
        context.append(
            ClaimContext(
                role=value.role, value=copy_value("context", value.value, value.evidence_ids)
            )
        )
        field(f"/context/{index}", value.evidence_ids)
    q = AssertionQualifiers(
        polarity=candidate.polarity,
        modality=candidate.modality,
        conditions=conditions,
        context=tuple(context),
        scope_id=selected[0].block_id,
        semantic_status=status,
        field_support=tuple(FieldSupport(field=k, evidence_indices=v) for k, v in fields.items()),
    )
    assertion = AssertionProposal(
        subject=subject,
        predicate_uri=PROPERTY + candidate.predicate,
        object=object_id,
        literal=literal,
        evidence=tuple(selected),
        qualifiers=q,
    )
    return ModelOutput(entities=tuple(entities), assertions=(assertion,))
