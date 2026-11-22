"""Select explicit conditional conclusions; interpretation still requires assessment."""

import re

from ..errors import ValidationFailure
from ..source_review import source_units
from .source import sentence_boundaries
from .wire import GroundedText, LiteralCandidate, Term


def numbered_candidates(document, primary, catalog):
    owned = (
        {p["block_id"] for p in primary if p["start"] == 0}
        if primary is not None
        else {b.block_id for b in document.blocks}
    )
    candidates, skipped = [], []
    for uid, unit in source_units(document).items():
        if unit["spans"][0]["block_id"] not in owned:
            continue
        text = unit["text"]
        heading = re.match(
            r"^\W*((Theorem|Corollary|Lemma|Proposition)\s+[A-Z]?\d*(?:\.\d+)+|((?:Theorem|Corollary|Lemma|Proposition))\s+\d+)(?:\.|\s)",
            text,
        )
        if not heading:
            continue
        label = heading[1]
        kind = label.split()[0].lower()
        then = re.search(r"\bThen\s+|(?<=,)\s*then\s+", text[heading.end() :])
        if not then:
            skipped.append({"unit_id": uid, "reason": "No unambiguous explicit then-conclusion"})
            continue
        begin = heading.end() + then.start()
        # Use the same citation-aware boundary rules as the evidence catalog.
        cuts = sentence_boundaries(text[begin:])
        end = begin + cuts[0] if cuts else len(text)
        premise = text[heading.end() : begin].strip(" ,\n")
        conclusion = text[begin:end].strip()
        if not premise or not conclusion or max(len(premise), len(conclusion)) > 1500:
            skipped.append(
                {
                    "unit_id": uid,
                    "reason": "Conclusion or conditions exceed atomic source selection limits",
                }
            )
            continue

        try:
            head_start = heading.start(1)
            head_ids = catalog.add_unit_range(unit, head_start, head_start + len(label))
            premise_start = text.index(premise, heading.end())
            premise_ids = catalog.add_unit_range(unit, premise_start, premise_start + len(premise))
            conclusion_start = text.index(conclusion, begin)
            conclusion_ids = catalog.add_unit_range(
                unit, conclusion_start, conclusion_start + len(conclusion)
            )
        except (ValueError, ValidationFailure):
            skipped.append(
                {
                    "unit_id": uid,
                    "reason": "Complete statement is outside admitted original context",
                }
            )
            continue
        candidates.append(
            LiteralCandidate(
                id="numbered-" + uid,
                subject=Term(label=label, kind=kind, evidence_ids=head_ids),
                predicate="concludes",
                object=None,
                literal=GroundedText(value=conclusion, evidence_ids=conclusion_ids),
                conditions=(GroundedText(value=premise, evidence_ids=premise_ids),),
                context=(),
                evidence_ids=tuple(dict.fromkeys((*head_ids, *conclusion_ids))),
                polarity="positive",
                modality="conditional",
            )
        )
    return candidates, skipped


def canonicalize_numbered(candidate, selected):
    """Replace a model interpretation with a unique, complete native statement."""
    matches = [c for c in selected if c.subject.label == candidate.subject.label]
    if len(matches) == 1:
        return matches[0].model_copy(update={"id": candidate.id})
    return candidate
