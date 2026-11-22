"""A section-wide source assumption is a claim qualifier, not nearby decoration."""

import json

from chunk_embed.documents import ChunkDocument
from entity_extract import ExtractionClient
from entity_extract.providers import Completion
from test_structured_strategy import StructuredFixture


def scoped_document(texts):
    doc = ChunkDocument.from_text("Source")
    template = doc.blocks[0]
    return doc.model_copy(
        update={
            "blocks": list(
                template.model_copy(update={"block_id": str(i), "text": text, "reading_order": i})
                for i, text in enumerate(texts)
            )
        }
    )


class Omitted(StructuredFixture):
    async def complete_json(self, system, user, schema, **kwargs):
        p = json.loads(user)
        if p["stage"] in {"structured_generate", "structured_coverage"}:
            return Completion({"candidates": []}, "structured-fixture", {})
        return await super().complete_json(system, user, schema, **kwargs)


def test_section_assumption_is_attached_and_does_not_leak_to_next_section():
    doc = scoped_document(
        [
            "3\nFramework",
            "Assumption 3.1. Throughout this section, we assume that F preserves products.",
            "Theorem 3.2. Let c be a state cover. Then c is complete.",
            "4\nAnother setting",
            "Theorem 4.1. Let d be a state cover. Then d is complete.",
        ]
    )
    r = ExtractionClient({"strategy": "structured"}, provider=Omitted()).extract(doc)
    entities = {e.id: e for e in r.entities}
    before = next(a for a in r.assertions if entities[a.subject_id].label == "Theorem 3.2")
    after = next(a for a in r.assertions if entities[a.subject_id].label == "Theorem 4.1")
    assert any(
        "Assumption 3.1" in c and "preserves products" in c for c in before.qualifiers.conditions
    )
    assert not any("3.1" in c for c in after.qualifiers.conditions)


def test_split_section_declaration_is_retained_as_a_complete_condition():
    doc = scoped_document(
        [
            "2\nEarlier assumptions",
            "Assumption 2.1. F is strong.",
            "Assumption 2.2. T is commutative.",
            "5\nEffectful setting",
            "We continue to work under Assumptions 2.1,",
            "and 2.2 and employ this notation.",
            "Theorem 5.1. Let c be a state cover. Then c is complete.",
        ]
    )
    r = ExtractionClient({"strategy": "structured"}, provider=Omitted()).extract(doc)
    assert any("Assumptions 2.1, and 2.2" in c for c in r.assertions[0].qualifiers.conditions)


def test_focused_recovery_keeps_family_and_fixed_parameter_scope():
    class Focus(Omitted):
        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            if p.get("focus_only"):
                eid = p["focus_targets"][0]["evidence_id"]
                return Completion(
                    {
                        "candidates": [
                            {
                                "id": "bound",
                                "subject": {
                                    "label": "test suite",
                                    "kind": "test-suite",
                                    "evidence_ids": [eid],
                                },
                                "predicate": "has-complexity",
                                "object": None,
                                "literal": {"value": "quadratic in n", "evidence_ids": [eid]},
                                "conditions": [],
                                "context": [],
                                "evidence_ids": [eid],
                                "polarity": "positive",
                                "modality": "asserted",
                            }
                        ]
                    },
                    "structured-fixture",
                    {},
                )
            return await super().complete_json(system, user, schema, **kwargs)

    source = "When considering the family M, the test suite has n states. The resulting test suite is quadratic in n (for a fixed k)."
    r = ExtractionClient({"strategy": "structured"}, provider=Focus()).extract(source)
    assert r.assertions
    assert all(any("family M" in c.value for c in a.qualifiers.context) for a in r.assertions)
    assert all(any("fixed k" in c for c in a.qualifiers.conditions) for a in r.assertions)


def test_bibliographic_titles_are_not_primary_scientific_fact_sources():
    from entity_extract.structured.focus import bibliography_blocks

    d = scoped_document(
        [
            "1\nIntroduction",
            "Main facts.",
            "References",
            "Author. A scientific title. 2025.",
            "A\nAppendix",
            "More facts.",
        ]
    )
    assert bibliography_blocks(d) == {"2", "3"}


def test_proposed_capability_is_not_promoted_to_established_capability():
    class Planned(Omitted):
        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            if p["stage"] == "structured_generate":
                eid = p["evidence_catalog"][0]["id"]
                return Completion(
                    {
                        "candidates": [
                            {
                                "id": "future",
                                "subject": {
                                    "label": "Nova",
                                    "kind": "system",
                                    "evidence_ids": [eid],
                                },
                                "predicate": "has-capability",
                                "object": {
                                    "label": "classify records",
                                    "kind": "task",
                                    "evidence_ids": [eid],
                                },
                                "literal": None,
                                "evidence_ids": [eid],
                                "context": [],
                                "conditions": [],
                                "polarity": "positive",
                                "modality": "asserted",
                            }
                        ]
                    },
                    "structured-fixture",
                    {},
                )
            return await super().complete_json(system, user, schema, **kwargs)

    r = ExtractionClient({"strategy": "structured"}, provider=Planned()).extract(
        "We seek to develop Nova that will classify records."
    )
    assert r.assertions[0].qualifiers.modality == "planned"


def test_typed_single_line_heading_ends_the_previous_assumption_scope():
    d = scoped_document(
        [
            "3\nFramework",
            "Assumption 3.1. Throughout this section, we assume products exist.",
            "4 Another setting",
            "Theorem 4.1. Let c be a cover. Then c is complete.",
        ]
    )
    blocks = list(d.blocks)
    blocks[2] = blocks[2].model_copy(update={"type": "heading"})
    d = d.model_copy(update={"blocks": blocks})
    r = ExtractionClient({"strategy": "structured"}, provider=Omitted()).extract(d)
    assert not any("3.1" in c for c in r.assertions[0].qualifiers.conditions)


def test_rest_of_the_section_declaration_is_also_a_required_condition():
    d = scoped_document(
        [
            "4\nFramework",
            "Assumption 4.2. For the rest of the section, we assume that C is closed.",
            "Theorem 4.3. Let c be a cover. Then c is complete.",
        ]
    )
    r = ExtractionClient({"strategy": "structured"}, provider=Omitted()).extract(d)
    assert any("C is closed" in c for c in r.assertions[0].qualifiers.conditions)


def test_fixed_condition_does_not_transfer_from_a_different_sentence():
    from entity_extract.structured.focus import qualify_scope
    from entity_extract.structured.source import Catalog
    from entity_extract.structured.wire import GroundedText, LiteralCandidate, Term

    d = ChunkDocument.from_text(
        "Algorithm A has quadratic complexity. For a fixed k, Algorithm B has constant complexity."
    )
    b = d.blocks[0]
    primary = [{"block_id": b.block_id, "start": 0, "text": b.text}]
    cat = Catalog(d, primary, primary)
    eid = cat.rows[0]["id"]
    c = LiteralCandidate(
        id="a",
        subject=Term(label="Algorithm A", kind="algorithm", evidence_ids=[eid]),
        predicate="has-complexity",
        literal=GroundedText(value="quadratic", evidence_ids=[eid]),
        evidence_ids=[eid],
        polarity="positive",
        modality="asserted",
    )
    q = qualify_scope(c, cat)
    assert not q.conditions
    assert q.modality == "asserted"


def test_ambient_catalog_order_is_stable_across_process_hash_seeds():
    import os
    import subprocess
    import sys

    code = """from test_structured_ambient import scoped_document
from entity_extract.structured.source import contextual_source
import json
d=scoped_document(['3\\nFramework','Assumption 3.1. Throughout this section, we assume products exist.','Theorem 3.2. Let c be a cover. Then c is complete.','4\\nOther setting','Assumption 4.1. Throughout this section, we assume sums exist.','Theorem 4.2. Let d be a cover. Then d is complete.'])
p=[{'block_id':b.block_id,'start':0,'text':b.text} for b in [d.blocks[2],d.blocks[5]]]
print(json.dumps(contextual_source(d,p),sort_keys=True))"""
    results = []
    for seed in ["1", "2", "3", "7", "12"]:
        p = subprocess.run(
            [sys.executable, "-c", code],
            env={**os.environ, "PYTHONHASHSEED": seed, "PYTHONPATH": os.pathsep.join(sys.path)},
            capture_output=True,
            text=True,
            check=True,
        )
        results.append(p.stdout)
    assert len(set(results)) == 1


def test_ocr_uncertainty_does_not_hide_a_structural_role_error_or_abort_other_work():
    class Broken(Omitted):
        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            if p["stage"] == "structured_repair":
                return Completion({"candidates": p["candidates"]}, "structured-fixture", {})
            if p["stage"] == "structured_generate":
                eid = p["evidence_catalog"][0]["id"]
                return Completion(
                    {
                        "candidates": [
                            {
                                "id": "bad",
                                "subject": {
                                    "label": "Question answering",
                                    "kind": "task",
                                    "evidence_ids": [eid],
                                },
                                "predicate": "has-capability",
                                "object": {
                                    "label": "Orion",
                                    "kind": "model",
                                    "evidence_ids": [eid],
                                },
                                "literal": None,
                                "evidence_ids": [eid],
                                "context": [],
                                "conditions": [],
                                "polarity": "positive",
                                "modality": "asserted",
                            }
                        ]
                    },
                    "structured-fixture",
                    {},
                )
            return await super().complete_json(system, user, schema, **kwargs)

    d = ChunkDocument.from_text("Question answering uses Orion.")
    d = d.model_copy(
        update={"blocks": [d.blocks[0].model_copy(update={"extensions": {"ocr_derived": True}})]}
    )
    r = ExtractionClient({"strategy": "structured"}, provider=Broken()).extract(d)
    assert not r.assertions
    assert len(r.semantic_report.rejected) == 1
    assert "capability" in r.semantic_report.rejected[0].reason.lower()


def test_partial_limitation_literal_preserves_its_source_can_be_modality():
    class Potential(Omitted):
        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            if p["stage"] == "structured_generate":
                eid = p["evidence_catalog"][0]["id"]
                return Completion(
                    {
                        "candidates": [
                            {
                                "id": "possible",
                                "subject": {
                                    "label": "Markdown syntax",
                                    "kind": "concept",
                                    "evidence_ids": [eid],
                                },
                                "predicate": "has-limitation",
                                "object": None,
                                "literal": {
                                    "value": "verbose and inefficient",
                                    "evidence_ids": [eid],
                                },
                                "evidence_ids": [eid],
                                "context": [],
                                "conditions": [],
                                "polarity": "positive",
                                "modality": "asserted",
                            }
                        ]
                    },
                    "structured-fixture",
                    {},
                )
            return await super().complete_json(system, user, schema, **kwargs)

    r = ExtractionClient({"strategy": "structured"}, provider=Potential()).extract(
        "Markdown syntax can be verbose and inefficient."
    )
    assert r.assertions[0].qualifiers.modality == "possible"


def test_capability_from_a_case_study_preserves_the_case_scope():
    class Case(Omitted):
        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            if p["stage"] == "structured_generate":
                eid = p["evidence_catalog"][0]["id"]
                return Completion(
                    {
                        "candidates": [
                            {
                                "id": "case",
                                "subject": {
                                    "label": "Method A",
                                    "kind": "method",
                                    "evidence_ids": [eid],
                                },
                                "predicate": "has-capability",
                                "object": {
                                    "label": "classify records",
                                    "kind": "task",
                                    "evidence_ids": [eid],
                                },
                                "literal": None,
                                "evidence_ids": [eid],
                                "context": [],
                                "conditions": [],
                                "polarity": "positive",
                                "modality": "asserted",
                            }
                        ]
                    },
                    "structured-fixture",
                    {},
                )
            return await super().complete_json(system, user, schema, **kwargs)

    r = ExtractionClient({"strategy": "structured"}, provider=Case()).extract(
        "A case study in a rural region demonstrated that Method A can classify records."
    )
    assert any(
        c.role == "example" and "rural region" in c.value
        for c in r.assertions[0].qualifiers.context
    )


def test_trailing_section_marker_keeps_the_substantive_assumption():
    d = scoped_document(
        [
            "3\nFramework",
            "All automata are observable throughout this section.",
            "Theorem 3.1. Let c be a cover. Then c is complete.",
        ]
    )
    r = ExtractionClient({"strategy": "structured"}, provider=Omitted()).extract(d)
    assert (
        "All automata are observable throughout this section."
        in r.assertions[0].qualifiers.conditions
    )


def test_future_clause_does_not_change_a_separate_established_capability():
    from entity_extract.structured.quantities import qualify_source_modality
    from entity_extract.structured.source import Catalog
    from entity_extract.structured.wire import ResourceCandidate, Term

    d = ChunkDocument.from_text(
        "Nova can classify records; we will compare it against Orion next year."
    )
    b = d.blocks[0]
    pieces = [{"block_id": b.block_id, "start": 0, "text": b.text}]
    cat = Catalog(d, pieces, pieces)
    eid = cat.rows[0]["id"]
    c = ResourceCandidate(
        id="c",
        subject=Term(label="Nova", kind="system", evidence_ids=[eid]),
        predicate="has-capability",
        object=Term(label="classify records", kind="task", evidence_ids=[eid]),
        evidence_ids=[eid],
        polarity="positive",
        modality="asserted",
    )
    assert qualify_source_modality(c, cat).modality == "asserted"


def test_citation_in_fixed_parameter_clause_does_not_remove_its_condition():
    from entity_extract.structured.focus import qualify_scope
    from entity_extract.structured.source import Catalog
    from entity_extract.structured.wire import GroundedText, LiteralCandidate, Term

    d = ChunkDocument.from_text(
        "For a fixed k, as observed by Smith et al. (2020), Algorithm A has quadratic complexity."
    )
    b = d.blocks[0]
    pieces = [{"block_id": b.block_id, "start": 0, "text": b.text}]
    cat = Catalog(d, pieces, pieces)
    eid = cat.rows[0]["id"]
    c = LiteralCandidate(
        id="c",
        subject=Term(label="Algorithm A", kind="algorithm", evidence_ids=[eid]),
        predicate="has-complexity",
        literal=GroundedText(value="quadratic", evidence_ids=[eid]),
        evidence_ids=[eid],
        polarity="positive",
        modality="asserted",
    )
    assert any("fixed k" in q.value for q in qualify_scope(c, cat).conditions)
