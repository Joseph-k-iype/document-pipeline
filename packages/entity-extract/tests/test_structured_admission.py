"""Formal interpretations cannot self-certify through a positive model judgment."""

import json

import pytest
from entity_extract import ExtractionClient
from entity_extract.providers import Completion
from test_structured_ambient import Omitted


class Proposal(Omitted):
    def __init__(self, subject, kind, predicate, literal=None, target=None, target_kind="concept"):
        super().__init__()
        self.subject, self.kind, self.predicate, self.literal, self.target, self.target_kind = (
            subject,
            kind,
            predicate,
            literal,
            target,
            target_kind,
        )
        self.repairs = 0

    async def complete_json(self, system, user, schema, **kwargs):
        p = json.loads(user)
        if p["stage"] == "structured_repair":
            self.repairs += 1
            return Completion({"candidates": p["candidates"]}, "structured-fixture", {})
        if p["stage"] == "structured_generate":
            ids = [e["id"] for e in p["evidence_catalog"]]

            def term(label, kind):
                return {"label": label, "kind": kind, "evidence_ids": ids}

            return Completion(
                {
                    "candidates": [
                        {
                            "id": "interpretation",
                            "subject": term(self.subject, self.kind),
                            "predicate": self.predicate,
                            "object": term(self.target, self.target_kind) if self.target else None,
                            "literal": {"value": self.literal, "evidence_ids": ids}
                            if self.literal
                            else None,
                            "conditions": [],
                            "context": [],
                            "evidence_ids": ids,
                            "polarity": "positive",
                            "modality": "asserted",
                        }
                    ]
                },
                "structured-fixture",
                {},
            )
        return await super().complete_json(system, user, schema, **kwargs)


@pytest.mark.parametrize(
    "text,subject,kind,predicate,literal,target,target_kind",
    [
        (
            "The functor G preserves ω-colimits.",
            "G",
            "functor",
            "is-complete-for",
            None,
            "preserves ω-colimits",
            "concept",
        ),
        (
            "For the test suite, k-completeness follows.",
            "test suite",
            "test-suite",
            "has-complexity",
            "k-completeness",
            None,
            "concept",
        ),
        (
            "The run map τ is given by o ∘ τ.",
            "run map",
            "map",
            "defined-as",
            "o ∘ τ",
            None,
            "concept",
        ),
        ("F extends to G.", "F", "functor", "extension-of", None, "G", "functor"),
        (
            "The map φ is defined by φ(x) = x.",
            "φ",
            "parameter",
            "defined-as",
            "φ(x) = x",
            None,
            "concept",
        ),
    ],
)
def test_formal_interpretation_is_not_supported_even_when_assessor_agrees(
    text, subject, kind, predicate, literal, target, target_kind
):
    provider = Proposal(subject, kind, predicate, literal, target, target_kind)
    r = ExtractionClient({"strategy": "structured"}, provider=provider).extract(text)
    assert not any(a.qualifiers.semantic_status == "supported" for a in r.assertions)
    assert r.assertions or r.semantic_report.rejected
    assert provider.repairs == 0


def test_wrong_numbered_statement_relation_is_canonicalized_with_complete_premise():
    provider = Proposal(
        "Theorem 2.1", "theorem", "is-complete-for", target="test suite", target_kind="test-suite"
    )
    r = ExtractionClient({"strategy": "structured"}, provider=provider).extract(
        "Theorem 2.1. Let c be a test suite with a finite cover. Then c is complete."
    )
    assert r.assertions
    assert all(a.predicate_uri.endswith(":concludes") for a in r.assertions)
    assert all(a.literal == "Then c is complete." for a in r.assertions)
    assert all(
        "Let c be a test suite with a finite cover." in a.qualifiers.conditions
        for a in r.assertions
    )


def test_full_limitation_sentence_retains_possible_modality():
    r = ExtractionClient(
        {"strategy": "structured"},
        provider=Proposal(
            "Markdown syntax",
            "concept",
            "has-limitation",
            "Markdown syntax can be verbose and inefficient.",
        ),
    ).extract("Markdown syntax can be verbose and inefficient.")
    assert r.assertions[0].qualifiers.modality == "possible"


def test_block_ending_mid_limitation_cannot_certify_a_truncated_claim():
    from test_structured_ambient import scoped_document

    d = scoped_document(
        [
            "State characterisers cannot represent these methods because they may require this set",
            "to depend on the state and behaviour of the automaton.",
        ]
    )
    provider = Proposal(
        "State characterisers",
        "concept",
        "has-limitation",
        "cannot represent these methods because they may require this set",
    )
    r = ExtractionClient({"strategy": "structured"}, provider=provider).extract(d)
    assert not any(a.qualifiers.semantic_status == "supported" for a in r.assertions)


@pytest.mark.parametrize(
    "text,subject,kind,predicate,literal,target,target_kind",
    [
        (
            "The input document is segmented into chunks and embedded using Nova.",
            "The input document is segmented into chunks and embedded using Nova.",
            "system",
            "has-capability",
            None,
            "The input document is segmented into chunks and embedded using Nova.",
            "task",
        ),
        (
            "All training hyperparameters",
            "training hyperparameters",
            "concept",
            "defined-as",
            "All training hyperparameters",
            None,
            "concept",
        ),
        (
            "Pipeline A consists of three components.",
            "Pipeline A",
            "system",
            "part-of",
            None,
            "three components",
            "concept",
        ),
        (
            "RAG is designed to address the serious limitations of language models.",
            "RAG",
            "method",
            "has-limitation",
            "RAG is designed to address the serious limitations of language models.",
            None,
            "concept",
        ),
        (
            "A smaller value of 0.01 is chosen for epsilon.",
            "epsilon",
            "parameter",
            "has-limitation",
            "A smaller value of 0.01 is chosen for epsilon.",
            None,
            "concept",
        ),
        (
            "DBSCAN may fail. Markdown may lose tables. The system can add latency.",
            "DBSCAN",
            "algorithm",
            "has-limitation",
            "DBSCAN may fail. Markdown may lose tables. The system can add latency.",
            None,
            "concept",
        ),
        (
            "The data generation consists of two steps: question generation and answer generation.",
            "data generation",
            "method",
            "has-capability",
            None,
            "question generation",
            "task",
        ),
        (
            "DBSCAN hyperparameter values were selected based on empirical analysis.",
            "DBSCAN hyperparameter values",
            "concept",
            "defined-as",
            "selected based on empirical analysis",
            None,
            "concept",
        ),
    ],
)
def test_source_structure_cannot_be_replaced_by_false_atomic_roles(
    text, subject, kind, predicate, literal, target, target_kind
):
    r = ExtractionClient(
        {"strategy": "structured"},
        provider=Proposal(subject, kind, predicate, literal, target, target_kind),
    ).extract(text)
    assert not any(
        a.predicate_uri.endswith(":" + predicate) and a.qualifiers.semantic_status == "supported"
        for a in r.assertions
    )


def test_multiline_future_task_normalizes_whitespace_before_modality_selection():
    text = "We seek to develop a comprehensive QA system that will effectively address\ncomplex multi-modal questions."
    r = ExtractionClient(
        {"strategy": "structured"},
        provider=Proposal(
            "comprehensive QA system",
            "system",
            "has-capability",
            target="effectively address complex multi-modal questions",
            target_kind="task",
        ),
    ).extract(text)
    assert r.assertions[0].qualifiers.modality == "planned"


def test_development_objective_does_not_become_an_established_capability():
    text = "Our objective is developing Nova capable of answering complex questions."
    r = ExtractionClient(
        {"strategy": "structured"},
        provider=Proposal(
            "Nova",
            "system",
            "has-capability",
            target="answering complex questions",
            target_kind="task",
        ),
    ).extract(text)
    assert r.assertions[0].qualifiers.modality == "planned"


def test_table_referenced_measurement_needs_its_dataset_and_experiment_scope():
    class Metric(Proposal):
        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            r = await super().complete_json(system, user, schema, **kwargs)
            if p["stage"] in {"structured_generate", "structured_repair"}:
                for c in r.content["candidates"]:
                    c["context"] = [
                        {"role": "metric", "value": "similarity", "evidence_ids": c["evidence_ids"]}
                    ]
            return r

    r = ExtractionClient(
        {"strategy": "structured"}, provider=Metric("Nova", "model", "has-similarity", "0.88")
    ).extract("In Table 2, Nova achieved a similarity score of 0.88.")
    assert r.assertions and all(
        a.qualifiers.semantic_status == "needs_review" for a in r.assertions
    )


def test_coverage_focus_prioritizes_missing_explicit_processing_relations():
    from chunk_embed.documents import ChunkDocument
    from entity_extract.structured.focus import focus_targets
    from entity_extract.structured.source import Catalog

    d = ChunkDocument.from_text("Records are embedded by Nova and stored using Orion.")
    b = d.blocks[0]
    pieces = [{"block_id": b.block_id, "start": 0, "text": b.text}]
    targets = focus_targets(Catalog(d, pieces, pieces))
    assert targets and "processed-with" in targets[0]["task"]


def test_explicit_embedding_and_storage_survive_a_generation_omission():
    r = ExtractionClient({"strategy": "structured"}, provider=Omitted()).extract(
        "The processed document is segmented into chunks, embedded by Nova et al. [2024] and stored using Orion et al. [2023] for retrieval."
    )
    entities = {e.id: e for e in r.entities}
    pairs = {
        (entities[a.subject_id].label, entities[a.object_id].label)
        for a in r.assertions
        if a.predicate_uri.endswith(":processed-with")
    }
    assert pairs == {("processed document", "Nova"), ("processed document", "Orion")}


@pytest.mark.parametrize(
    "source",
    [
        "Records are not embedded by Nova.",
        "Records are expected to be embedded by Nova.",
        "Records are embedded by Nova Encoder.",
        "Records embed Nova.",
    ],
)
def test_processing_seed_abstains_on_negation_plans_and_ambiguous_instrument_names(source):
    r = ExtractionClient({"strategy": "structured"}, provider=Omitted()).extract(source)
    assert not r.assertions


def test_source_explicit_test_suite_type_is_normalized_before_assessment():
    r = ExtractionClient(
        {"strategy": "structured"},
        provider=Proposal("test suite", "dataset", "has-complexity", "quadratic"),
    ).extract("The test suite has quadratic complexity.")
    assert r.assertions
    assert next(e for e in r.entities if e.id == r.assertions[0].subject_id).kind.endswith(
        ":test-suite"
    )


@pytest.mark.parametrize(
    "text,subject,literal",
    [
        (
            "In this section, we present a testing framework.",
            "testing framework",
            "In this section, we present a testing framework.",
        ),
        ("The method uses covers and characterisers.", "method", "covers and characterisers"),
        ("Throughout this section we assume T is commutative.", "T", "commutative"),
        ("The functor F is a Kleisli extension of G.", "functor F", "a Kleisli extension of G"),
    ],
)
def test_narrative_properties_and_hidden_formal_types_cannot_be_definitions(text, subject, literal):
    r = ExtractionClient(
        {"strategy": "structured"}, provider=Proposal(subject, "concept", "defined-as", literal)
    ).extract(text)
    assert not any(a.qualifiers.semantic_status == "supported" for a in r.assertions)


def test_source_selected_diagram_conclusion_still_requires_domain_review():
    r = ExtractionClient({"strategy": "structured"}, provider=Omitted()).extract(
        "Proposition 2.1. Let A and B be objects. Then the composite A ⊗ B → C commutes."
    )
    assert r.assertions and all(
        a.qualifiers.semantic_status == "needs_review" for a in r.assertions
    )


def test_later_fixed_parameter_condition_is_not_attached_to_an_earlier_bound():
    from chunk_embed.documents import ChunkDocument
    from entity_extract.structured.focus import qualify_scope
    from entity_extract.structured.source import Catalog
    from entity_extract.structured.wire import GroundedText, LiteralCandidate, Term

    d = ChunkDocument.from_text(
        "Cover sizes are linear in n. The test suite is quadratic in n for a fixed k."
    )
    b = d.blocks[0]
    pieces = [{"block_id": b.block_id, "start": 0, "text": b.text}]
    cat = Catalog(d, pieces, pieces)
    ids = list(cat.spans)
    c = LiteralCandidate(
        id="bound",
        subject=Term(label="Cover sizes", kind="concept", evidence_ids=ids),
        predicate="has-complexity",
        literal=GroundedText(value="linear in n", evidence_ids=ids),
        evidence_ids=ids,
        conditions=[GroundedText(value="for a fixed k", evidence_ids=ids)],
        polarity="positive",
        modality="conditional",
    )
    q = qualify_scope(c, cat)
    assert not q.conditions and q.modality == "asserted"


def test_deictic_mathematical_count_requires_resolved_example_scope():
    class Unit(Proposal):
        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            r = await super().complete_json(system, user, schema, **kwargs)
            if p["stage"] in {"structured_generate", "structured_repair"}:
                for c in r.content["candidates"]:
                    c["context"] = [
                        {"role": "unit", "value": "words", "evidence_ids": c["evidence_ids"]}
                    ]
            return r

    r = ExtractionClient(
        {"strategy": "structured"}, provider=Unit("test suite", "test-suite", "has-size", "24")
    ).extract("Like before, the test suite again has 24 words.")
    assert r.assertions and all(
        a.qualifiers.semantic_status == "needs_review" for a in r.assertions
    )


def test_deictic_test_suite_identity_requires_its_named_source_antecedent():
    r = ExtractionClient(
        {"strategy": "structured"},
        provider=Proposal(
            "our test suite", "dataset", "has-limitation", "expects exact output distributions"
        ),
    ).extract(
        "The W-method constructs a test suite; our test suite expects exact output distributions."
    )
    assert not any(a.qualifiers.semantic_status == "supported" for a in r.assertions)
