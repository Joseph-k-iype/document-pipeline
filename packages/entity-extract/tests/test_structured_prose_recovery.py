"""Recover explicit native prose facts through the same assessed public strategy."""

import pytest
from entity_extract import ExtractionClient
from test_structured_admission import Proposal
from test_structured_ambient import Omitted, scoped_document


@pytest.mark.parametrize(
    "text,subject,kind,predicate,target,target_kind",
    [
        (
            "The query q is embedded using f_(embed)(q).",
            "query q",
            "concept",
            "processed-with",
            "f_(embed)(q)",
            "model",
        ),
        (
            "The framework provides an end-to-end system that retrieves images.",
            "framework",
            "system",
            "has-capability",
            "an end-to-end system that retrieves images",
            "task",
        ),
    ],
)
def test_application_outputs_and_system_descriptions_are_not_model_or_task_identities(
    text, subject, kind, predicate, target, target_kind
):
    r = ExtractionClient(
        {"strategy": "structured"},
        provider=Proposal(subject, kind, predicate, target=target, target_kind=target_kind),
    ).extract(text)
    assert not any(a.qualifiers.semantic_status == "supported" for a in r.assertions)


def test_omitted_explicit_named_model_usage_is_recovered():
    r = ExtractionClient({"strategy": "structured"}, provider=Omitted()).extract(
        "The image captioning in our project utilizes the Nova (Vision Assistant) model, which is fine-tuned."
    )
    entities = {e.id: e for e in r.entities}
    assert any(
        entities[a.subject_id].label == "image captioning"
        and a.predicate_uri.endswith(":uses")
        and "Nova" in entities[a.object_id].label
        for a in r.assertions
    )


def test_omitted_atomic_limitations_are_recovered_with_separate_owners():
    source = "Cluster algorithm might not always differentiate headers and content. This can lose information. The Markdown tools performance in conversion might not always be perfect for complex tables, leading to format errors or information loss."
    r = ExtractionClient({"strategy": "structured"}, provider=Omitted()).extract(source)
    entities = {e.id: e for e in r.entities}
    limits = {
        entities[a.subject_id].label: a
        for a in r.assertions
        if a.predicate_uri.endswith(":has-limitation")
    }
    assert "Cluster algorithm" in limits and "Markdown tools" in limits
    assert all(a.qualifiers.modality == "possible" for a in limits.values())
    assert all(
        not ("Cluster" in (a.literal or "") and "Markdown" in (a.literal or ""))
        for a in limits.values()
    )


def test_source_owned_system_limitation_resolves_only_a_unique_explicit_declaration():
    d = scoped_document(
        [
            "We propose Stellar Analyzer (STA) system.",
            "Additionally, our system always retrieves for every query, leading to potentially unnecessary retrieval and latency overhead.",
        ]
    )
    r = ExtractionClient({"strategy": "structured"}, provider=Omitted()).extract(d)
    entities = {e.id: e for e in r.entities}
    assert any(
        entities[a.subject_id].label == "STA"
        and a.predicate_uri.endswith(":has-limitation")
        and a.qualifiers.modality == "possible"
        for a in r.assertions
    )


def test_comparative_capability_cannot_drop_its_experiment_scope():
    r = ExtractionClient(
        {"strategy": "structured"},
        provider=Proposal(
            "Nova",
            "system",
            "has-capability",
            target="generate more accurate responses",
            target_kind="method",
        ),
    ).extract(
        "Table 1 compares Nova against the baseline. Nova can generate more accurate responses."
    )
    assert not any(a.qualifiers.semantic_status == "supported" for a in r.assertions)


def test_test_suite_words_inside_a_construction_task_do_not_change_its_type():
    r = ExtractionClient(
        {"strategy": "structured"},
        provider=Proposal(
            "W-method",
            "method",
            "used-for",
            target="constructing complete test suites for automata",
            target_kind="task",
        ),
    ).extract("The W-method is used for constructing complete test suites for automata.")
    entities = {e.id: e for e in r.entities}
    assert r.assertions and all(entities[a.object_id].kind.endswith(":task") for a in r.assertions)


def test_growth_for_a_later_result_is_not_assigned_to_its_linear_components():
    text = "The minimal state cover and state characteriser have n+2 words, and the resulting test suite will be quadratic in n."
    r = ExtractionClient(
        {"strategy": "structured"},
        provider=Proposal(
            "minimal state cover and state characteriser",
            "test-suite",
            "has-complexity",
            "quadratic in n",
        ),
    ).extract(text)
    entities = {e.id: e for e in r.entities}
    assert not any(
        "state cover" in entities[a.subject_id].label
        and a.qualifiers.semantic_status == "supported"
        for a in r.assertions
    )
    assert any(entities[a.subject_id].kind.endswith(":test-suite") for a in r.assertions)


@pytest.mark.parametrize(
    "text,subject,predicate,literal",
    [
        (
            "Denis et al. give an example of an NFA whose canonical RFSA is exponential in size.",
            "Denis et al. give an example of an NFA",
            "has-limitation",
            "exponential in size",
        ),
        (
            "Showing that the framework applies is one of the main contributions.",
            "Showing that the framework applies",
            "defined-as",
            "one of the main contributions",
        ),
    ],
)
def test_narrator_clauses_and_contribution_reports_are_not_entity_definitions(
    text, subject, predicate, literal
):
    r = ExtractionClient(
        {"strategy": "structured"}, provider=Proposal(subject, "concept", predicate, literal)
    ).extract(text)
    assert not any(a.qualifiers.semantic_status == "supported" for a in r.assertions)


def test_categorical_arrow_variants_do_not_certify_flattened_diagrams():
    r = ExtractionClient({"strategy": "structured"}, provider=Omitted()).extract(
        "Theorem 2.1. Let A and B be categories. Then an adjunction L ⊣ R lifts as A ⇒ B."
    )
    assert r.assertions and all(
        a.qualifiers.semantic_status == "needs_review" for a in r.assertions
    )


def test_plural_library_list_is_not_certified_as_one_software_identity():
    r = ExtractionClient(
        {"strategy": "structured"},
        provider=Proposal(
            "Libraries such as Nova and Orion",
            "software",
            "implements",
            target="W-method",
            target_kind="method",
        ),
    ).extract("Libraries such as Nova and Orion implement the W-method.")
    assert r.assertions and all(
        a.qualifiers.semantic_status == "needs_review" for a in r.assertions
    )


@pytest.mark.parametrize(
    "other_declaration",
    ["We propose Other Analyzer (OTA) system.", "We propose Other Analyzer (STA) system."],
)
def test_multiple_source_owned_declarations_do_not_resolve_an_ambiguous_alias(other_declaration):
    import json

    from entity_extract.providers import Completion

    class Echo(Omitted):
        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            if p["stage"] == "structured_repair":
                return Completion({"candidates": p["candidates"]}, "structured-fixture", {})
            return await super().complete_json(system, user, schema, **kwargs)

    d = scoped_document(
        [
            "We propose Stellar Analyzer (STA) system.",
            other_declaration,
            "Additionally, our system always retrieves, leading to potentially unnecessary latency overhead.",
        ]
    )
    r = ExtractionClient({"strategy": "structured"}, provider=Echo()).extract(d)
    assert not any(a.qualifiers.semantic_status == "supported" for a in r.assertions)
    assert r.semantic_report.rejected


@pytest.mark.parametrize(
    "text",
    [
        "The image captioning may utilize the Nova model.",
        "The image captioning does not utilize the Nova model.",
        "Cluster algorithm can classify records.",
    ],
)
def test_prose_recovery_does_not_invent_usage_or_limitations(text):
    r = ExtractionClient({"strategy": "structured"}, provider=Omitted()).extract(text)
    assert not r.assertions
