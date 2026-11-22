"""Select explicit prose growth/inequality facts without inventing formulas."""

import re

from .wire import GroundedText, LiteralCandidate, Term

GROWTH = re.compile(
    r"(?P<subject>(?:resulting\s+)?test suite)\s+(?:(?:is|will\s+be)\s+)?(?P<value>(?:quadratic|linear|polynomial|exponential)\b[^.!?]{0,150})",
    re.I,
)
BOUND = re.compile(
    r"(?P<subject>(?:the\s+)?(?:size|number)\s+of\s+[^.;:]{1,200}?)\s+is\s+(?P<value>(?:at most|at least|no more than)\s+[^.!?]{1,120})",
    re.I,
)


def bound_candidates(catalog):
    found = []
    for row in catalog.rows:
        if not row["primary"]:
            continue
        for pattern, predicate, kind in [
            (GROWTH, "has-complexity", "test-suite"),
            (BOUND, "has-bound", "concept"),
        ]:
            for match in pattern.finditer(row["text"]):
                eid = (row["id"],)
                found.append(
                    LiteralCandidate(
                        id=f"bound-{row['id']}-{match.start()}",
                        subject=Term(label=match["subject"].strip(), kind=kind, evidence_ids=eid),
                        predicate=predicate,
                        literal=GroundedText(value=match["value"].strip(), evidence_ids=eid),
                        evidence_ids=eid,
                        polarity="positive",
                        modality="asserted",
                    )
                )
    return found
