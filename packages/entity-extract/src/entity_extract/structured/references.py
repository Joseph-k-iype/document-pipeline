"""Typed local references; explicitly cited external results are not local targets."""

import re
from collections import defaultdict

from ..source_review import source_units

KINDS = r"Assumptions?|Theorems?|Corollar(?:y|ies)|Definitions?|Lemmas?|Propositions?"
NUMBER = r"(?:[A-Z]?\d*(?:\.\d+)+|\d+)"
HEADING = re.compile(
    r"^\W*(Assumption|Theorem|Corollary|Definition|Lemma|Proposition)\s+("
    + NUMBER
    + r")(?:\.(?:\s|$)|:(?:\s|$)|$)"
)
REFERENCE = re.compile(
    r"\b(" + KINDS + r")\s+(" + NUMBER + r"(?:(?:,\s*(?:and\s+)?|\s+and\s+)" + NUMBER + r")*)"
)


def typed_references(text):
    found: set[tuple[str, str]] = set()
    for match in REFERENCE.finditer(text):
        opening = text.rfind("[", 0, match.start())
        closing = text.rfind("]", 0, match.start())
        if opening > closing and re.match(r"\[\s*\d+[,;:]", text[opening : match.start()]):
            continue
        kind = "Corollary" if match[1] == "Corollaries" else match[1].removesuffix("s")
        found.update((kind, number) for number in re.findall(NUMBER, match[2]))
    return found


def reference_diagnostics(document, text):
    targets: dict[tuple[str, str], set[str]] = defaultdict(set)
    for unit in source_units(document).values():
        heading = HEADING.match(unit["text"])
        if heading:
            targets[(heading[1], heading[2])].add(" ".join(unit["text"].split()))
    return [
        {
            "kind": kind,
            "number": number,
            "status": "missing" if not targets[(kind, number)] else "ambiguous",
        }
        for kind, number in sorted(typed_references(text))
        if len(targets[(kind, number)]) != 1
    ]
