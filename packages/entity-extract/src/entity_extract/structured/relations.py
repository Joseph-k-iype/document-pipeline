"""Source-explicit identity, composition and property roles for atomic claims."""

import re

from ..errors import ValidationFailure
from .source import sentence_boundaries
from .vocabulary import kind


def _normal(text):
    return " ".join(text.split())


TEST_SUITE = re.compile(
    r"^(?:(?:the|a|an|our|their|this|that|resulting|effectful|complete|minimal|finite|generated|classical|original)\s+)*(?:test[- ]suites?|W[- ]suites?)\b",
    re.I,
)


def qualify_source_types(candidate):
    def typed(term):
        if term is not None and TEST_SUITE.match(term.label):
            return term.model_copy(update={"kind": "test-suite"})
        return term

    return candidate.model_copy(
        update={"subject": typed(candidate.subject), "object": typed(candidate.object)}
    )


def validate_relations(assertion, spans, entities, document):
    subject = entities[assertion.subject_id]
    target = entities[assertion.object_id] if assertion.object_id else None
    predicate = kind(assertion.predicate_uri)
    q = assertion.qualifiers
    support = {f.field: f for f in q.field_support}
    source = _normal(" ".join(spans[i].quote for i in support["/predicate"].evidence_indices))
    for entity in [subject, *([target] if target else [])]:
        if TEST_SUITE.match(entity.label) and kind(entity.kind) != "test-suite":
            raise ValidationFailure(
                "A source-explicit test suite requires test-suite kind, not dataset/concept"
            )
        if kind(entity.kind) == "publication":
            continue
        if kind(entity.kind) == "model" and re.search(
            r"\b[a-z][A-Za-z0-9_]*(?<!_)\([A-Za-z0-9]{1,3}\)|\b[a-z][A-Za-z0-9_]*\([^)]{1,40}\)\s*\([^)]{1,40}\)",
            entity.label,
        ):
            raise ValidationFailure(
                "A function/model application is an output expression, not the model identity; resolve the source-named embedding model without its input argument"
            )
        if kind(entity.kind) in {"task", "method"} and re.match(
            r"^(?:(?:an?|the)\s+)?(?:[\w-]+\s+){0,5}(?:system|model|framework|software|tool)\b",
            entity.label,
            re.I,
        ):
            raise ValidationFailure(
                "A system/model noun phrase is not a task; select the actual retrieval/processing action as the capability object"
            )
        if (
            kind(entity.kind) == "test-suite"
            and not TEST_SUITE.match(entity.label)
            and re.search(r"\bstate\s+(?:cover|characteris)\w*\b", entity.label, re.I)
        ):
            raise ValidationFailure(
                "A state cover or characteriser is a component, not the resulting test suite; retain its own growth bound"
            )
        label = _normal(entity.label)
        if re.search(r"\bet\s+al\.\s+[a-z]", label) or (
            kind(entity.kind) not in {"task", "method"}
            and re.match(
                r"^(?:Showing|Proving|Demonstrating|Instantiating)\s+(?:that|the|this|our)\b",
                label,
                re.I,
            )
        ):
            raise ValidationFailure(
                "A narrator/attribution clause is not a named entity; resolve the actual example/resource and retain author attribution in context"
            )
        if (
            q.semantic_status == "supported"
            and re.match(r"^(?:Libraries|Tools|Models)\s+such\s+as\b", label, re.I)
            and " and " in label
        ):
            from .validation import SourceUncertainty

            raise SourceUncertainty(
                "A source-explicit plural resource list is not one named software/model identity; resolve each member separately"
            )
        if re.fullmatch(r"(?:our|their|this|that)\s+test[- ]suite", label, re.I):
            raise ValidationFailure(
                "A deictic test suite requires its named source antecedent and example/fault-domain scope"
            )
        if (
            len(label.split()) > 20
            or len(label) > 220
            or re.search(r"\b(?:is|are|was|were|has|have|can|will|should)\b", label, re.I)
        ):
            raise ValidationFailure(
                "An entity identity must be an atomic noun/name or task phrase, not a complete source sentence; select the actual named endpoints"
            )
    if predicate == "has-capability" and target:
        if _normal(subject.label).casefold() == _normal(target.label).casefold():
            raise ValidationFailure(
                "An entity cannot be its own capability, including when endpoint kinds differ"
            )
        composition = (
            re.escape(_normal(subject.label)) + r"\s+consists\s+of\s+[^.]{0,200}\bsteps?\b"
        )
        if re.search(composition, source, re.I):
            raise ValidationFailure(
                "The source lists constituent steps, not a capability or hypotheses; use each named step part-of its method with composition context"
            )
    if (
        predicate == "has-capability"
        and target
        and re.search(
            r"\b(?:more accurate|more relevant|higher accuracy|better|superior)\b",
            target.label,
            re.I,
        )
    ):
        if q.semantic_status == "supported" and not any(
            c.role in {"experiment", "example"}
            and re.search(r"\b(?:baseline|compar|versus|against)\w*\b", c.value, re.I)
            for c in q.context
        ):
            from .validation import SourceUncertainty

            raise SourceUncertainty(
                "A comparative performance capability requires its source experiment and comparator scope; it is not an unqualified capability"
            )
    if predicate == "part-of" and target:
        inverse = (
            re.escape(_normal(subject.label))
            + r"\s+(?:consists\s+of|comprises|contains|has|is\s+composed\s+of)\b[^.]{0,300}"
            + re.escape(_normal(target.label))
        )
        if re.search(inverse, source, re.I):
            raise ValidationFailure(
                "Composition direction is reversed: the source describes a whole containing components; select a named component part-of the whole"
            )
    if predicate in {"has-value", "has-parameter"} and assertion.literal:

        def bare(text):
            return re.sub(r"^(?:(?:all|the|a|an)\s+)+", "", _normal(text).casefold()).rstrip(".")

        if bare(subject.label) == bare(assertion.literal):
            raise ValidationFailure("A repeated parameter heading/caption is not an atomic value")
        import json

        try:
            json.loads(assertion.literal)
            structured_value = True
        except ValueError:
            structured_value = False
        if not structured_value and len(assertion.literal.split()) > 12:
            raise ValidationFailure(
                "A parameter value must be atomic, not selection provenance or a source statement"
            )
    if predicate == "defined-as" and assertion.literal:

        def bare(text):
            return re.sub(r"^(?:(?:all|the|a|an)\s+)+", "", _normal(text).casefold()).rstrip(".")

        defining = re.search(
            r"\b(?:defined?|definition|means?|denotes?|represents?|refers?\s+to)\b", source, re.I
        )
        if q.semantic_status == "supported" and (
            not defining
            or re.match(
                r"\s*(?:In\s+this\s+section|Instantiating\b|We\b|Our\b)", assertion.literal, re.I
            )
        ):
            raise ValidationFailure(
                "A narrative, usage or motivation passage is not a definition; select an explicit defining relationship or abstain"
            )
        if bare(subject.label) == bare(assertion.literal):
            raise ValidationFailure(
                "A repeated subject/caption is not a definition; select a defining value or abstain"
            )
        if re.match(
            r"\s*(?:selected|chosen|configured|tuned|trained)\s+(?:based|using|with|on|to|for)\b",
            assertion.literal,
            re.I,
        ):
            raise ValidationFailure(
                "Selection/training provenance is not a definition; retain the actual configuration value or processing relationship"
            )
    if predicate == "has-complexity" and assertion.literal:
        left = re.search(re.escape(_normal(subject.label)), source, re.I)
        right = re.search(re.escape(_normal(assertion.literal)), source, re.I)
        if (
            left
            and right
            and left.end() < right.start()
            and re.search(
                r",\s*and\s+[^,;.!?]{1,160}?\b(?:is|are|will|has|have)\b",
                source[left.end() : right.start()],
                re.I,
            )
        ):
            raise ValidationFailure(
                "The source assigns this growth to a later different subject; do not attach the resulting suite's growth to its cover/characteriser components"
            )
    if predicate in {"has-bound", "has-complexity", "has-limitation"} and assertion.literal:
        from .focus import forward_fixed_conditions

        blocks = {b.block_id: b for b in document.blocks}
        if any(
            forward_fixed_conditions(
                assertion.literal, q.conditions, blocks[spans[i].block_id].text
            )
            for i in support["/literal"].evidence_indices
        ):
            raise ValidationFailure(
                "A fixed-parameter qualifier belongs to a later different fact, not this bound"
            )
    if predicate == "has-limitation":
        if kind(subject.kind) == "parameter":
            raise ValidationFailure(
                "A selected parameter setting is not a limitation; use its atomic value and configuration context"
            )
        if re.search(
            re.escape(_normal(subject.label))
            + r"\s+[^.]{0,100}\b(?:address|overcome|mitigate|solve)s?\b[^.]{0,100}\blimitations?\s+of\b",
            source,
            re.I,
        ):
            raise ValidationFailure(
                "The subject addresses another resource's limitations; select the affected resource rather than attributing its limitations to the remedy"
            )
        literal = assertion.literal or ""
        cuts = sentence_boundaries(literal)
        if len(cuts) > 1 or (
            cuts and not re.match(r"\s*(?:This|It|These|Such)\b", literal[cuts[0] :])
        ):
            raise ValidationFailure(
                "A limitation must be one atomic property with at most its directly anaphoric consequence; split independent resources and limitations"
            )

    if (
        predicate in {"has-accuracy", "has-similarity", "has-measurement"}
        and q.semantic_status == "supported"
    ):
        from .table_context import table_context
        from .validation import SourceUncertainty

        roles = {c.role for c in q.context}
        if re.search(r"\bTable\s+\d+\b", source) and "dataset" not in roles:
            raise SourceUncertainty(
                "A table-referenced measurement requires its source dataset and experiment scope, not only the model and numeric value"
            )
        value_blocks = {spans[i].block_id for i in support["/literal"].evidence_indices}
        for table in document.tables:
            if table.block_id not in value_blocks:
                continue
            headers = {c.text.casefold().strip() for c in table.cells if c.row == 0}
            required = {
                role
                for role, _, _ in table_context(document, table, parameter=False)
                if role in {"dataset", "experiment"}
            }
            if "system" in headers:
                required.add("system")
            if required - roles:
                raise SourceUncertainty(
                    "A native table measurement is missing explicit source scope roles: "
                    + ", ".join(sorted(required - roles))
                )
