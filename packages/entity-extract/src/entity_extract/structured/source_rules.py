"""Independent source admission for relation meanings, beyond agreeing models.

These intentionally narrow English patterns trade recall for automatic precision.
Unmatched interpretations remain reviewable; they are never promoted by overlap.
"""

import re

from ..errors import ValidationFailure
from .conditions import is_hypothesis
from .validation import SourceUncertainty
from .vocabulary import kind


class MeaningReview(SourceUncertainty):
    repairable = False


def normal(text):
    return " ".join(text.split())


def validate_source_meaning(assertion, spans, entities, document):
    q = assertion.qualifiers
    if q.semantic_status != "supported":
        return
    predicate = kind(assertion.predicate_uri)
    subject = entities[assertion.subject_id].label
    obj = entities[assertion.object_id].label if assertion.object_id else None
    fields = {f.field: f for f in q.field_support}
    proof = normal(" ".join(spans[i].quote for i in fields["/predicate"].evidence_indices))
    for i, value in enumerate(q.conditions):
        basis = " ".join(spans[j].quote for j in fields[f"/conditions/{i}"].evidence_indices)
        if predicate != "concludes" and not is_hypothesis(value, basis):
            raise ValidationFailure("A factual description is context, not a source hypothesis")
    if predicate in {"processed-with", "has-bound", "has-complexity", "has-limitation"}:
        from .bounds import bound_candidates
        from .identity import qualify_named_identity
        from .processing import processing_candidates
        from .prose import prose_candidates
        from .source import Catalog

        selected = {i for f in q.field_support for i in f.evidence_indices}
        pieces = list(
            {
                (spans[i].block_id, spans[i].start, spans[i].end): {
                    "block_id": spans[i].block_id,
                    "start": spans[i].start,
                    "text": spans[i].quote,
                }
                for i in sorted(selected)
            }.values()
        )
        catalog = Catalog(document, pieces, pieces)

        def bare(value):
            return re.sub(r"^(?:the|a|an)\s+", "", normal(value).casefold())

        native = (
            processing_candidates(catalog)
            if predicate == "processed-with"
            else bound_candidates(catalog)
            if predicate in {"has-bound", "has-complexity"}
            else prose_candidates(catalog)
        )
        found = False
        for proposed in native:
            proposed = qualify_named_identity(proposed, catalog)
            from .conditions import qualify_conditions
            from .focus import qualify_scope

            proposed = qualify_conditions(qualify_scope(proposed, catalog), catalog)
            original_subject_blocks = {
                spans[i].block_id for i in fields["/subject"].evidence_indices
            }
            proposed_subject_blocks = {
                s.block_id for s in catalog.selected(proposed.subject.evidence_ids)
            }
            if not original_subject_blocks.intersection(proposed_subject_blocks):
                continue
            if proposed.modality != q.modality or any(
                c.value
                and not any(
                    normal(c.value).casefold() in normal(v).casefold() for v in q.conditions
                )
                for c in proposed.conditions
            ):
                continue
            if proposed.predicate != predicate or bare(proposed.subject.label) != bare(subject):
                continue
            if predicate == "processed-with":
                found = bare(proposed.object.label) == bare(obj)
            elif predicate == "has-complexity":
                found = (
                    normal(proposed.literal.value)
                    .casefold()
                    .startswith(normal(assertion.literal).casefold())
                )
            else:
                found = normal(proposed.literal.value) == normal(assertion.literal)
            if found:
                break
        if not found:
            raise MeaningReview(
                "Automatic source admission requires an unambiguous atomic owner/value clause; unsupported relation interpretations remain reviewable"
            )
    if predicate in {"has-accuracy", "has-similarity", "has-measurement"}:
        if not native_table_match(assertion, spans, subject, document):
            raise MeaningReview(
                "A measurement requires matching native subject/value/metric/dataset/threshold roles; prose mentions alone do not establish the experiment"
            )
    if predicate == "has-size":
        units = [c.value for c in q.context if c.role == "unit"]
        valid = False
        for unit in units:
            number = re.escape(normal(assertion.literal))
            for match in re.finditer(
                r"(?<![\w.])"
                + number
                + r"\s+(?:[A-Za-z-]+\s+){0,3}"
                + re.escape(normal(unit))
                + r"(?!\w)",
                proof,
                re.I,
            ):
                if not re.search(
                    r"(?:\bto\s+|\d+\s*[-–]\s*)$",
                    proof[max(0, match.start() - 15) : match.start()],
                    re.I,
                ):
                    valid = True
        if not valid:
            raise MeaningReview(
                "A count requires an explicit source number/unit relationship, not a caption locator or an unqualified range endpoint"
            )
    if predicate in {"has-value", "has-parameter"}:
        if assertion.literal is not None:
            matched = native_table_match(assertion, spans, subject, document)
            if not matched:
                name = (
                    subject
                    if predicate == "has-value"
                    else next((c.value for c in q.context if c.role == "parameter"), "")
                )
                assignment = (
                    re.escape(normal(name))
                    + r"\s*(?:(?:is|of|was|set|to|at|value)\s+|[=:]\s*){1,3}"
                    + re.escape(normal(assertion.literal))
                    + r"(?!\w)"
                )
                if not name or not re.search(assignment, proof, re.I):
                    raise MeaningReview(
                        "A parameter/value relation needs an explicit source assignment or matching native row/column roles, not selection rationale"
                    )
        elif obj is not None:
            if not re.search(
                re.escape(normal(subject))
                + r"[^.!?;]{0,80}\b(?:has|uses|with)\b[^.!?;]{0,30}(?:parameter\s+)?"
                + re.escape(normal(obj)),
                proof,
                re.I,
            ):
                raise MeaningReview(
                    "Parameter ownership requires an explicit source owner/name relationship"
                )
    if predicate in {
        "works-at",
        "affiliated-with",
        "authored-by",
        "uses",
        "implements",
        "used-for",
        "accepts-language",
    }:
        left = re.escape(normal(subject))
        right = re.escape(normal(obj or assertion.literal or ""))
        operators = {
            "works-at": r"(?:works?\s+at|is\s+employed\s+(?:at|by))",
            "affiliated-with": r"(?:is\s+)?affiliated\s+with",
            "authored-by": r"(?:is\s+)?(?:authored|written)\s+by",
            "uses": r"(?:uses?|utilizes?|employs?)",
            "implements": r"implements?",
            "used-for": r"(?:(?:is\s+)?(?:used|applied|employed|utilized)\s+(?:for|to)|performs?|is\s+(?:a\s+)?(?:model|method|tool|system)\s+for)",
            "accepts-language": r"accepts?",
        }
        direct = re.search(
            left
            + r"\s+(?:[A-Za-z]+ly\s+){0,2}\b"
            + operators[predicate]
            + r"\b[^.!?;]{0,80}"
            + right,
            proof,
            re.I,
        )
        if direct is None and predicate == "authored-by":
            direct = re.search(right + r"\s+(?:authored|wrote)\s+" + left, proof, re.I)
        admitted_direct = direct is not None
        if not admitted_direct and predicate in {"uses", "used-for"}:
            from .prose import prose_candidates
            from .source import Catalog

            pieces = [{"block_id": s.block_id, "start": s.start, "text": s.quote} for s in spans]
            admitted_direct = any(
                c.predicate == "uses"
                and normal(c.subject.label) == normal(obj if predicate == "used-for" else subject)
                and normal(c.object.label) == normal(subject if predicate == "used-for" else obj)
                for c in prose_candidates(Catalog(document, pieces, pieces))
            )
        if not admitted_direct:
            raise MeaningReview(
                "The exact source relationship and direction must be explicit; nearby names or a different operation are insufficient"
            )
    if predicate == "defined-as":
        label = re.escape(normal(subject))
        binding = (
            label
            + r"[^.!?;]{0,100}\b(?:means?|denotes?|represents?|refers?\s+to|is\s+defined\s+(?:as|by))\b|\bdefine\s+(?:the\s+)?"
            + label
            + r"\s+(?:as|to\s+be)\b"
        )
        if not re.search(binding, proof, re.I):
            raise MeaningReview(
                "Defining language must bind this exact subject; defining a property of an object does not define the object"
            )
    if predicate == "part-of":
        if not re.search(
            re.escape(normal(subject))
            + r"\s+(?:is\s+)?(?:a\s+)?part\s+of\s+(?:the\s+)?"
            + re.escape(normal(obj)),
            proof,
            re.I,
        ):
            raise MeaningReview(
                "Composition requires an explicit source direction and component identity; a list of components does not make the whole part of each component"
            )
    if predicate == "has-capability":
        pattern = (
            re.escape(normal(subject))
            + r"\s+(?:(?:that|which|is|has|the)\s+|[A-Za-z]+ly\s+){0,3}\b(?:can|will|capable\s+of|capability\s+(?:of|to)|ability\s+to|responsible\s+for)\b\s+(?:[A-Za-z]+ly\s+){0,3}"
            + re.escape(normal(obj))
        )
        match = re.search(pattern, proof, re.I)
        if match is None:
            raise MeaningReview(
                "A capability requires the source to assign this action to this agent explicitly; processing performed on a model is not its capability"
            )
        if re.search(r"\b(?:false|denies?|doubts?|whether)\b", proof[: match.start()], re.I):
            raise MeaningReview("An epistemic/denied capability requires source review")
    if predicate == "has-bound" and not re.search(
        r"\b(?:at most|at least|up to|less than|greater than|no more than|upper bound|lower bound|bounded)\b|[≤≥<>]",
        assertion.literal or "",
        re.I,
    ):
        raise MeaningReview(
            "A bound needs its actual source inequality/limit, not merely a parameter name"
        )
    if predicate == "has-limitation":
        literal = assertion.literal or ""
        negative = r"\b(?:not|cannot|fail\w*|lack\w*|unable|limited|loss|latency|inefficient|verbose|overhead|limitation\w*|untruthfulness|false reasoning|hallucination\w*)\b"
        if not re.search(negative, literal, re.I):
            raise ValidationFailure(
                "A benefit or improvement is not a limitation; select the actual negative property and affected owner"
            )
        if re.search(
            r"\b(?:address|overcome|mitigate|solve)s?\b[^.]{0,100}\blimitations?\s+of\b",
            literal,
            re.I,
        ) and not re.search(r"\b(?:cannot|not|fail\w*)\b", literal, re.I):
            raise ValidationFailure(
                "A remedy statement is not an atomic limitation value; select the affected resource and its actual negative properties"
            )


def native_table_match(assertion, spans, subject, document):
    from .tables import table_candidates

    batch = table_candidates(
        document, [{"block_id": b.block_id, "start": 0, "text": b.text} for b in document.blocks]
    )
    entities = {e.local_id: e for e in batch.output.entities}
    fields = {f.field: f for f in assertion.qualifiers.field_support}
    value_blocks = {spans[i].block_id for i in fields["/literal"].evidence_indices}
    for candidate in batch.output.assertions:
        native_fields = {f.field: f for f in candidate.qualifiers.field_support}
        native_blocks = {
            candidate.evidence[i].block_id for i in native_fields["/literal"].evidence_indices
        }
        if not value_blocks.intersection(native_blocks):
            continue
        if (
            candidate.predicate_uri == assertion.predicate_uri
            and entities[candidate.subject].label == subject
            and candidate.literal == assertion.literal
            and all(
                any(
                    c.role == expected.role and c.value == expected.value
                    for c in assertion.qualifiers.context
                )
                for expected in candidate.qualifiers.context
            )
        ):
            return True
    return False
