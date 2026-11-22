"""Source-field checks shared by extraction and deserialized persistence."""

import json
import re
import unicodedata
from decimal import Decimal, InvalidOperation

from ..errors import ValidationFailure
from .vocabulary import PREDICATES, kind


class SourceUncertainty(ValidationFailure):
    code = "source_uncertainty"


def validate_structured_claim(assertion, spans, entities, document):
    q = assertion.qualifiers
    if q is None or q.semantic_status is None:
        return
    if not q.field_support or q.context is None:
        raise ValidationFailure("Structured claim requires field evidence and typed context")
    scope_ids = {b.block_id for b in document.blocks} | {t.table_id for t in document.tables}
    if q.scope_id not in scope_ids:
        raise ValidationFailure("Structured claim scope is not an original source scope")
    predicate = kind(assertion.predicate_uri)
    if predicate not in PREDICATES:
        raise ValidationFailure("Unsupported structured predicate")
    object_kind = "resource" if assertion.object_id else "literal"
    if PREDICATES[predicate] not in {None, object_kind}:
        raise ValidationFailure("Structured predicate has the wrong object role")
    required = {
        "/subject",
        "/predicate",
        "/polarity",
        "/modality",
        "/object" if assertion.object_id else "/literal",
    }
    required.update(f"/context/{i}" for i in range(len(q.context)))
    required.update(f"/conditions/{i}" for i in range(len(q.conditions)))
    support = {s.field: s for s in q.field_support}
    if len(support) != len(q.field_support) or set(support) != required:
        raise ValidationFailure("Structured field support is missing, duplicated or invented")
    for field in support.values():
        if any(i >= len(spans) for i in field.evidence_indices):
            raise ValidationFailure("Structured field points to missing evidence")
    blocks = {b.block_id: b for b in document.blocks}

    def native_support(field, value=None):
        if q.semantic_status != "supported":
            return
        selected_text = (
            value
            if value is not None
            else " ".join(spans[i].quote for i in support[field].evidence_indices)
        )
        if any(
            (ord(char) < 32 and char not in "\t\n\r")
            or char == "\ufffd"
            or unicodedata.category(char) in {"Co", "Cn", "Cs"}
            for char in selected_text
        ):
            raise SourceUncertainty("Unmapped native glyph requires source review: " + field)
        native = [
            spans[i].quote
            for i in support[field].evidence_indices
            if not blocks[spans[i].block_id].extensions.get("ocr_derived", False)
        ]
        if not native or (value is not None and value not in " ".join(native)):
            raise SourceUncertainty(
                "OCR-only structured field requires native corroboration: " + field
            )

    def check(field, value):
        text = " ".join(spans[i].quote for i in support[field].evidence_indices)
        if value not in text:
            raise ValidationFailure("Structured field value is absent from its own evidence")
        native_support(field, value)

    for field in ("/predicate", "/polarity", "/modality"):
        native_support(field)

    check("/subject", entities[assertion.subject_id].label)
    if assertion.object_id:
        check("/object", entities[assertion.object_id].label)
    else:
        check("/literal", assertion.literal)
        if len(assertion.literal) > (1500 if predicate in {"concludes", "defined-as"} else 800):
            raise ValidationFailure("Structured claim literal is not atomic")
    for i, context in enumerate(q.context):
        check(f"/context/{i}", context.value)
        if context.entity_id is not None and (
            context.entity_id not in entities or entities[context.entity_id].label != context.value
        ):
            raise ValidationFailure("Structured context entity does not match its grounded value")
    for i, condition in enumerate(q.conditions):
        check(f"/conditions/{i}", condition)
    if q.semantic_status == "supported" and (q.polarity == "unknown" or q.modality == "unknown"):
        raise ValidationFailure(
            "Supported structured claims require explicit polarity and modality"
        )
    if (
        q.semantic_status == "supported"
        and predicate == "has-limitation"
        and len((assertion.literal or "").split()) > 8
    ):
        for i in support["/literal"].evidence_indices:
            span = spans[i]
            block = blocks[span.block_id]
            if (
                span.end == len(block.text)
                and not re.search(r"[.!?][\"')\]]*\s*$", block.text)
                and (assertion.literal or "").rstrip().endswith(span.quote.rstrip().split()[-1])
            ):
                raise SourceUncertainty(
                    "Limitation evidence ends mid-sentence; retain the complete continuation and its conditions or leave unresolved"
                )
    if q.semantic_status == "supported":
        from .references import reference_diagnostics

        reference_text = " ".join([*q.conditions, *(c.value for c in q.context)])
        if predicate == "concludes":
            reference_text += " " + " ".join(
                blocks[spans[i].block_id].text for i in support["/subject"].evidence_indices
            )
        unresolved = reference_diagnostics(document, reference_text)
        if unresolved:
            raise SourceUncertainty("Unresolved typed source references: " + str(unresolved))
    from .admission import validate_admission
    from .relations import validate_relations

    validate_admission(assertion, spans, entities, document)
    validate_relations(assertion, spans, entities, document)
    for entity_id in (assertion.subject_id, assertion.object_id):
        if entity_id is None:
            continue
        entity = entities[entity_id]
        label = entity.label.casefold().strip()
        if kind(entity.kind) == "task" and re.match(
            r"^(?:exhibited|achieved|outperformed|demonstrated|showed|proved)\b", label
        ):
            raise ValidationFailure(
                "A past comparative/observed result is not a task name or capability; select the actual task and retain its study/example scope, or abstain"
            )
        if kind(entity.kind) != "publication" and re.match(r"^(?:We|I)\s+[A-Za-z]", entity.label):
            raise ValidationFailure(
                "A first-person source sentence is not an entity name; select its actual noun/name surface"
            )
        if re.fullmatch(r"\[\s*\d+(?:[a-z]|(?:\s*[,;–-]\s*\d+))*\s*\]", label):
            raise ValidationFailure(
                "A citation marker is not a resolved entity identity; select the named source antecedent"
            )
        if kind(entity.kind) != "publication" and re.match(
            r"^(?:For|If|When|This|That|These|Those)\s+", entity.label
        ):
            raise ValidationFailure(
                "A conditional/discourse sentence is not an entity identity; select the noun/name and preserve the clause in qualifiers"
            )
        if re.match(
            r"^(?:the|our|their|this|that)\s+(?:tool|system|model|method|framework|algorithm|paper|study|approach|objective|project)\s*$",
            label,
        ):
            raise ValidationFailure("A deictic generic entity needs its explicit source antecedent")
        if re.fullmatch(r"(?:table|figure|fig\.)\s+\d+(?:\.\d+)*", label):
            raise ValidationFailure(
                "A table/figure locator belongs in context, not a caption-only entity fact"
            )
        if kind(entity.kind) == "model" and " and " in label:
            field = "/subject" if entity_id == assertion.subject_id else "/object"
            own_source = " ".join(
                " ".join(spans[i].quote for i in support[field].evidence_indices).split()
            )
            plural_list = re.search(
                re.escape(" ".join(entity.label.split())) + r"\s+(?:are|were|have)\b",
                own_source,
                re.I,
            )
            if plural_list:
                raise ValidationFailure(
                    "A source-explicit plural model list is not one model; select each model separately"
                )
        if label in {
            "it",
            "its",
            "they",
            "them",
            "their",
            "we",
            "our",
            "you",
            "this",
            "that",
            "these",
            "those",
        } or (label == "i" and kind(entity.kind) in {"person", "person-group"}):
            raise ValidationFailure(
                "An unresolved pronoun is not a structured entity identity; select its explicit source antecedent with evidence or abstain"
            )
        if re.search(r"\bmodels?$", label) and kind(entity.kind) not in {
            "model",
            "system",
            "publication",
            "parameter",
        }:
            raise ValidationFailure(
                "A model entity requires model/system kind, not an action or method kind"
            )
    subject = kind(entities[assertion.subject_id].kind)
    target = kind(entities[assertion.object_id].kind) if assertion.object_id else None
    if predicate in {"works-at", "affiliated-with"} and (
        subject not in {"person", "person-group"} or target != "organization"
    ):
        raise ValidationFailure("Employment/affiliation roles require people and an organization")
    if predicate == "authored-by" and (
        subject != "publication" or target not in {"person", "person-group"}
    ):
        raise ValidationFailure("Authorship roles require a publication and an author")
    if predicate in {"uses", "implements"} and assertion.object_id:
        relation_source = " ".join(
            " ".join(spans[i].quote for i in support["/predicate"].evidence_indices).split()
        )
        source_subject = re.escape(" ".join(entities[assertion.subject_id].label.split()))
        source_object = re.escape(" ".join(entities[assertion.object_id].label.split()))
        passive_pattern = (
            r"(?<!\w)"
            + source_subject
            + r"\s+(?:is|are|was|were|gets?)\s+(?:being\s+)?(?:\w+ly\s+)?"
            r"(?:\w+(?:ed|en)|built|made|sent|run)\b[^;]{0,600}?"
            r"\b(?:using|with|by)\s+(?:(?:an?|the)\s+)?" + source_object + r"(?!\w)"
        )
        from .source import sentence_boundaries

        starts = [0, *sentence_boundaries(relation_source)]
        ends = [*sentence_boundaries(relation_source), len(relation_source)]
        passive = any(
            re.search(passive_pattern, relation_source[start:end], re.I)
            for start, end in zip(starts, ends, strict=True)
        )
        if passive:
            raise ValidationFailure(
                "The source describes passive processing, not an input using an instrument; use processed-with with these grounded endpoints"
            )
    if predicate == "processed-with" and (
        subject not in {"dataset", "concept", "publication"}
        or target not in {"model", "system", "method", "algorithm", "software", "framework"}
    ):
        raise ValidationFailure(
            "A processed-with relation requires an input and its processing model/method"
        )
    if predicate == "has-capability" and (
        subject
        not in {
            "system",
            "model",
            "method",
            "algorithm",
            "software",
            "framework",
            "person",
            "person-group",
            "organization",
            "automaton",
            "test-suite",
        }
        or target not in {"task", "method"}
    ):
        raise ValidationFailure(
            "A capability requires an explicit capable agent and a task/method object; inputs, objectives and processing models are not capabilities"
        )
    if predicate == "has-capability" and (
        assertion.subject_id == assertion.object_id
        or (assertion.object_id and entities[assertion.subject_id] == entities[assertion.object_id])
    ):
        raise ValidationFailure(
            "An entity cannot be its own capability; select an explicit task/method object"
        )
    if predicate in {"uses", "implements"} and target == "task":
        raise ValidationFailure(
            "A task is a purpose, not an instrument; use used-for for an explicitly supported purpose relationship"
        )
    if (
        predicate == "has-property"
        and assertion.literal
        and re.match(r"\s*(?:Table|Figure)\s+\d+\s*[:.]", assertion.literal)
    ):
        raise ValidationFailure("A table/figure caption alone is not an atomic property fact")
    if predicate == "has-value":
        literal = assertion.literal or ""
        try:
            json.loads(literal)
            structured_value = True
        except (ValueError, TypeError):
            structured_value = False
        if not structured_value and (
            len(literal.split()) > 12 or literal.count("=") > 1 or re.match(r"\s*[-–•]\s+", literal)
        ):
            raise ValidationFailure(
                "A parameter value must be one atomic value, not a definition or conditional assignment list; use defined-as for definitions or one value with explicit conditions"
            )
    if predicate == "has-value" and subject != "parameter":
        raise ValidationFailure("A parameter value requires a parameter subject")
    if predicate == "concludes":
        from .ambient import ambient_conditions

        if re.match(r"\W*Proof\b", assertion.literal or "", re.I) or re.search(
            r",\s*\.\s*$", assertion.literal or ""
        ):
            raise ValidationFailure("A proof heading or truncated enumeration is not a conclusion")
        if q.semantic_status == "supported":
            source_block = spans[support["/subject"].evidence_indices[0]].block_id
            for ambient in ambient_conditions(document, source_block):
                if not any(
                    " ".join(c.split()) == " ".join(ambient.text.split()) for c in q.conditions
                ):
                    raise ValidationFailure(
                        "A supported conclusion is missing an explicit section-wide source assumption"
                    )
    if predicate == "concludes" and subject not in {"theorem", "lemma", "proposition", "corollary"}:
        raise ValidationFailure("A theorem conclusion requires a numbered statement subject")
    if predicate in {"has-size", "has-accuracy", "has-similarity", "has-measurement"}:
        try:
            numeric_value = Decimal(assertion.literal)
            if not numeric_value.is_finite():
                raise InvalidOperation()
        except (InvalidOperation, TypeError):
            raise ValidationFailure(
                "Count/measurement requires an atomic source numeric value; put units and scope in context"
            ) from None
    if predicate == "has-size" and not any(c.role == "unit" for c in q.context):
        raise ValidationFailure("A size requires explicit source unit context")
    if predicate == "has-parameter":
        if subject not in {
            "model",
            "system",
            "algorithm",
            "method",
            "software",
            "framework",
            "experiment",
        }:
            raise ValidationFailure(
                "A parameter owner requires an explicit system/model/method subject"
            )
        if assertion.object_id and target != "parameter":
            raise ValidationFailure("A parameter relation requires a parameter object")
        if assertion.literal is not None and not any(c.role == "parameter" for c in q.context):
            raise ValidationFailure("A parameter literal requires explicit parameter-name context")
    if predicate == "has-limitation" and q.polarity != "positive":
        raise ValidationFailure("A has-limitation statement uses positive polarity")
    if predicate == "has-accuracy" or any(
        c.role == "metric" and "accuracy" in c.value.casefold() for c in q.context
    ):
        metric_indices = {
            index
            for i, context in enumerate(q.context)
            if context.role == "metric"
            for index in support[f"/context/{i}"].evidence_indices
        }
        metric_source = " ".join(spans[index].quote for index in sorted(metric_indices))
        if re.search(r"@\s*0?\.\d+", metric_source) and not any(
            c.role == "threshold" for c in q.context
        ):
            raise ValidationFailure(
                "A metric's own source threshold requires explicit measurement threshold context"
            )
    if predicate in {"has-accuracy", "has-similarity", "has-measurement"} and not any(
        c.role == "metric" for c in q.context
    ):
        raise ValidationFailure("A measurement requires explicit metric context")
    if (
        q.polarity == "negative"
        and assertion.literal
        and re.match(r"\s*(?:does not|cannot|not\b)", assertion.literal, re.I)
    ):
        raise ValidationFailure("Structured claim encodes negation twice")

    from .source_rules import validate_source_meaning

    validate_source_meaning(assertion, spans, entities, document)
