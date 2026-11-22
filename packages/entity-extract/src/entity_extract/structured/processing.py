"""Select explicit passive embedding/storage operations before model assessment.

Only a sentence-initial input and a bounded named instrument are selected. These
are candidates, not automatically supported facts; normal field assessment and
repair still apply. Ambiguous multiword instruments are left to generation.
"""

import re

from .wire import ResourceCandidate, Term

INPUT = re.compile(
    r"^\s*(?:(?:The|A|An)\s+)?(?P<input>[A-Za-z][\w -]{1,100}?)\s+(?:is|are|was|were)\s+", re.I
)
OPERATION = re.compile(
    r"\b(?P<action>embedded|encoded|stored)\s+(?:by|using|with)\s+(?P<instrument>[A-Z][A-Za-z0-9_/-]{1,80})(?=\s+(?:[A-Z][a-z]+\s+et\s+al|et\s+al|for|and|with|to|in|which|that)\b|[,.;!?]|\s*$)"
)


def processing_candidates(catalog):
    candidates = []
    blocks = {b.block_id: b for b in catalog.document.blocks}
    for row in catalog.rows:
        if not row["primary"]:
            continue
        text = row["text"]
        if re.match(
            r"\s*(?:if|when|unless|provided|suppose|with|without|for|in|by|before|after|using|given|while|whereas|during|because|since)\b",
            text,
            re.I,
        ):
            continue
        cuts = [
            0,
            *[
                m.end()
                for m in re.finditer(
                    r"[,;]\s*(?:(?:and|but|while|whereas)\s+)?(?=[A-Za-z][\w -]{0,100}\s+(?:is|are|was|were)\b)",
                    text,
                    re.I,
                )
            ],
            len(text),
        ]
        for begin, end in zip(cuts, cuts[1:], strict=False):
            clause = text[begin:end]
            subject = INPUT.match(clause)
            if subject is None:
                continue
            for operation in OPERATION.finditer(clause, subject.end()):
                if re.search(
                    r"\b(?:not|never|may|might|could|will|would|expected|intended|planned|scheduled|proposed|anticipated|required|likely|if|unless|when)\b",
                    clause[: operation.start()],
                    re.I,
                ):
                    continue
                span = catalog.spans[row["id"]]
                instrument_end = span.start + begin + operation.end("instrument")
                original = blocks[span.block_id].text
                if instrument_end < len(original) and (
                    original[instrument_end].isalnum() or original[instrument_end] in "_-"
                ):
                    continue
                eid = (row["id"],)
                candidates.append(
                    ResourceCandidate(
                        id=f"processing-{row['id']}-{begin + operation.start()}",
                        subject=Term(label=subject["input"], kind="concept", evidence_ids=eid),
                        predicate="processed-with",
                        object=Term(
                            label=operation["instrument"],
                            kind="model"
                            if operation["action"] in {"embedded", "encoded"}
                            else "software",
                            evidence_ids=eid,
                        ),
                        evidence_ids=eid,
                        polarity="positive",
                        modality="asserted",
                    )
                )
    return candidates


def missing_processing_candidates(catalog, supported):
    def key(c):
        obj = c.get("object")
        if obj is None:
            return None

        def name(term):
            return re.sub(r"^(?:the|a|an)\s+", "", " ".join(term["label"].split()).casefold())

        return (c["predicate"], name(c["subject"]), name(obj), c["subject"]["evidence_ids"][0])

    represented = {key(c) for c in supported}
    return [
        c
        for c in processing_candidates(catalog)
        if key(c.model_dump(mode="json")) not in represented
    ]
