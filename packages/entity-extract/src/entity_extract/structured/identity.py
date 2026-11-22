"""Bind source-owned aliases only to unique explicit first-person declarations."""

import re
from dataclasses import dataclass

from ..models import EvidenceSpan

DECLARATION = re.compile(
    r"\bWe\s+(?:(?:also|now|here|then|further|[A-Za-z]+ly)\s+){0,3}(?:propose|present|introduce|develop)\s+[A-Z][\w\s-]{1,180}?\s*\((?P<label>[A-Z][A-Z0-9-]{1,30})\)\s+(?P<kind>system|model|framework|method|algorithm)\b"
)


@dataclass(frozen=True)
class NamedDeclaration:
    label: str
    kind: str
    span: EvidenceSpan


def named_declarations(document):
    found = []
    for block in document.blocks:
        for match in DECLARATION.finditer(block.text):
            found.append(
                NamedDeclaration(
                    match["label"],
                    match["kind"],
                    EvidenceSpan(
                        block_id=block.block_id,
                        start=match.start(),
                        end=match.end(),
                        quote=match[0],
                        evidence_refs=tuple(block.evidence_refs),
                    ),
                )
            )
    return tuple(found)


def qualify_named_identity(candidate, catalog):
    def resolve(term):
        if term is None:
            return None
        alias = re.fullmatch(
            r"our\s+(system|model|framework|method|algorithm)", " ".join(term.label.split()), re.I
        )
        if alias is None:
            return term
        selected = [
            d for d in named_declarations(catalog.document) if d.kind == alias[1].casefold()
        ]
        if len(selected) != 1:
            return term
        declaration = selected[0]
        return term.model_copy(
            update={
                "label": declaration.label,
                "kind": declaration.kind,
                "evidence_ids": (catalog.add(declaration.span),),
            }
        )

    return candidate.model_copy(
        update={"subject": resolve(candidate.subject), "object": resolve(candidate.object)}
    )
