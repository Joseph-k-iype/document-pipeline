"""Source-selected candidates for explicit named usage and atomic limitations.

These candidates receive normal assessment and repair; source rules do not confer
semantic support. Unresolved aliases and clipped/ambiguous source remain reviewable.
"""

import re

from .wire import Candidate, GroundedText, LiteralCandidate, ResourceCandidate, Term

USAGE = re.compile(
    r"^\s*(?:The\s+)?(?P<task>[a-z][a-z -]{0,90}\w+ing)(?:\s+in\s+(?:our|the)\s+(?:project|pipeline|system))?\s+(?:uses?|utilizes?|employs?)\s+(?:the\s+)?(?P<model>[A-Z][A-Za-z0-9_/-]{1,80}(?:\s*\([^)]{1,180}\))?\s+model)\b"
)
LIMIT = re.compile(
    r"^\s*(?:The\s+)?(?P<subject>[A-Za-z][\w’\'() -]{1,140}?\b(?P<kind>algorithm|model|system|method|framework|tools?))\b(?:\s+performance\b[^.!?]{0,180}?)?\s+(?P<cue>(?:might|may|could|can)\s+not(?:\s+always)?|cannot|fails?\s+to)\b",
    re.I,
)
LATENCY = re.compile(
    r"^\s*(?:Additionally,\s*)?(?P<subject>our\s+system)\s+always\b[^.!?]{0,200}\bleading\s+to\s+potentially\b[^.!?]{0,120}\b(?:latency|overhead)\b",
    re.I,
)

SYSTEM_LIMIT = re.compile(
    r"\bbut\s+(?P<subject>[A-Za-z][\w -]{0,70}\bsystems?)\s+(?:in practice\s+)?(?:often\s+)?cannot\b",
    re.I,
)
UNSATISFIED = re.compile(
    r"(?P<value>Assumption\s+[A-Z]?\d+(?:\.\d+)*\s+is\s+not\s+satisfied\s+for\s+(?P<subject>(?:the\s+)?given\s+[^.!?]{1,140}))",
    re.I,
)


def prose_candidates(catalog):
    candidates: list[Candidate] = []
    for row in catalog.rows:
        if not row["primary"]:
            continue
        text = row["text"].strip()
        eid = (row["id"],)
        usage = USAGE.match(text)
        if usage:
            candidates.append(
                ResourceCandidate(
                    id="usage-" + row["id"],
                    subject=Term(label=usage["task"], kind="task", evidence_ids=eid),
                    predicate="uses",
                    object=Term(label=usage["model"], kind="model", evidence_ids=eid),
                    evidence_ids=eid,
                    polarity="positive",
                    modality="asserted",
                )
            )
        practical = SYSTEM_LIMIT.search(text)
        unsatisfied = UNSATISFIED.search(text)
        for match, subject_kind in [(practical, "system"), (unsatisfied, "concept")]:
            if match is None:
                continue
            value = text[match.start("subject") :] if match is practical else match["value"]
            candidates.append(
                LiteralCandidate(
                    id=("practical-" if match is practical else "assumption-limit-") + row["id"],
                    subject=Term(
                        label=match["subject"].strip(), kind=subject_kind, evidence_ids=eid
                    ),
                    predicate="has-limitation",
                    literal=GroundedText(value=value.strip(), evidence_ids=eid),
                    evidence_ids=eid,
                    polarity="positive",
                    modality="asserted",
                )
            )
        limit = LIMIT.match(text)
        latency = LATENCY.match(text)
        match = limit or latency
        if match is not None and text.endswith("."):
            kind = limit["kind"].casefold() if limit else "system"
            candidates.append(
                LiteralCandidate(
                    id="limitation-" + row["id"],
                    subject=Term(
                        label=match["subject"],
                        kind="software" if kind in {"tool", "tools"} else kind,
                        evidence_ids=eid,
                    ),
                    predicate="has-limitation",
                    literal=GroundedText(value=text, evidence_ids=eid),
                    evidence_ids=eid,
                    polarity="positive",
                    modality="asserted"
                    if limit and re.match(r"cannot|fails?", limit["cue"], re.I)
                    else "possible",
                )
            )
    return candidates
