"""Release blockers reproduced through public extraction and durable validation."""

import json

import pytest
from chunk_embed.documents import ChunkDocument
from document_parser.contracts import TableArtifact, TableCell
from entity_extract import ExtractionClient
from entity_extract.structured.evaluation import evaluate_reference_cases
from entity_extract.writing import validate_grounding
from test_structured_ambient import Omitted
from test_structured_strategy import StructuredFixture


def table_document(text, prose=None):
    d = ChunkDocument.from_text(text)
    b = d.blocks[0]
    rows = [line.split("\t") for line in text.splitlines()]
    t = TableArtifact(
        table_id="native-table",
        block_id=b.block_id,
        cells=[
            TableCell(row=r, column=c, text=v, is_header=r == 0, evidence_refs=b.evidence_refs)
            for r, row in enumerate(rows)
            for c, v in enumerate(row)
        ],
    )
    blocks = list(d.blocks)
    if prose:
        blocks.append(b.model_copy(update={"block_id": "prose", "text": prose, "reading_order": 1}))
    return d.model_copy(update={"tables": [t], "blocks": blocks})


def test_unknown_table_headers_account_for_cells_without_inventing_models():
    r = ExtractionClient({"strategy": "structured"}, provider=Omitted()).extract(
        table_document("Year\tPopulation\n2020\t8100")
    )
    assert not r.assertions
    assert len(r.semantic_report.table_cells) == 2
    assert all(c.status == "needs_review" for c in r.semantic_report.table_cells)
    assert r.semantic_report.status == "needs_review"


def test_measurement_before_its_subject_column_is_not_dropped():
    r = ExtractionClient({"strategy": "structured"}, provider=Omitted()).extract(
        table_document("Accuracy\tModel\n0.8\tAtlas")
    )
    assert len(r.assertions) == 1 and r.assertions[0].literal == "0.8"
    assert r.semantic_report.table_cells[0].column == 0


@pytest.mark.parametrize("parameter", ["learning rate", "temperature"])
def test_configured_columns_and_single_word_parameter_conflicts_stay_unresolved(parameter):
    from test_structured_admission import Proposal

    class Prose(Proposal):
        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            r = await super().complete_json(system, user, schema, **kwargs)
            if p["stage"] == "structured_generate":
                c = r.content["candidates"][0]
                c["context"] = [
                    {"role": "value_role", "value": "configured", "evidence_ids": c["evidence_ids"]}
                ]
            return r

    d = table_document(
        f"Parameter\tDefault\tConfigured\n{parameter}\t0.01\t0.04",
        f"The configured {parameter} is 0.03.",
    )
    r = ExtractionClient(
        {"strategy": "structured"}, provider=Prose(parameter, "parameter", "has-value", "0.03")
    ).extract(d)
    states = {a.literal: a.qualifiers.semantic_status for a in r.assertions}
    assert states["0.01"] == "supported"
    assert states["0.03"] == states["0.04"] == "needs_review"


def test_incomplete_structured_assessment_fails_even_when_partial_results_requested():
    with pytest.raises(Exception, match="assessment|identit|response"):
        ExtractionClient(
            {"strategy": "structured", "allow_partial": True},
            provider=StructuredFixture(omit_assessment=True),
        ).extract("Alice works at Acme.")


def test_report_status_and_repair_history_cannot_be_fabricated_at_persistence():
    r = ExtractionClient(
        {"strategy": "structured"}, provider=StructuredFixture(wrong_endpoint=True)
    ).extract("Alice works at Acme.")
    d = r.semantic_report.decisions[0].model_copy(
        update={
            "candidate_history": (
                {"id": "fake", "predecessor_id": "invented", "round": 0, "candidate": {}},
            ),
            "repair_rounds": 0,
        }
    )
    broken = r.model_copy(
        update={"semantic_report": r.semantic_report.model_copy(update={"decisions": (d,)})}
    )
    with pytest.raises(ValueError, match="history|candidate|lineage"):
        validate_grounding(broken)
    with pytest.raises(ValueError, match="status|state"):
        validate_grounding(
            r.model_copy(
                update={
                    "semantic_report": r.semantic_report.model_copy(
                        update={"status": "needs_review"}
                    )
                }
            )
        )


def test_reference_endpoint_defaults_to_exact_identity():
    from test_structured_admission import Proposal

    r = ExtractionClient(
        {"strategy": "structured"},
        provider=Proposal(
            "Alice", "person", "works-at", target="New York University", target_kind="organization"
        ),
    ).extract("Alice works at New York University.")
    assert not evaluate_reference_cases(
        r,
        [
            {
                "id": "wrong-school",
                "predicates": ["works-at"],
                "subject": ["Alice"],
                "object": ["York University"],
            }
        ],
    )["passed"]


@pytest.mark.parametrize(
    "source",
    [
        "The image is cropped, and the caption is embedded using Nova.",
        "The chunk is scheduled to be embedded using Nova.",
    ],
)
def test_passive_processing_never_inherits_another_clauses_subject_or_a_plan(source):
    r = ExtractionClient({"strategy": "structured"}, provider=Omitted()).extract(source)
    entities = {e.id: e for e in r.entities}
    assert not any(
        entities[a.subject_id].label in {"image", "chunk"}
        and a.qualifiers.semantic_status == "supported"
        for a in r.assertions
    )


def test_an_adverb_does_not_hide_a_competing_source_owned_declaration():
    from entity_extract.providers import Completion
    from test_structured_prose_recovery import scoped_document

    class Echo(Omitted):
        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            if p["stage"] == "structured_repair":
                return Completion({"candidates": p["candidates"]}, "structured-fixture", {})
            return await super().complete_json(system, user, schema, **kwargs)

    d = scoped_document(
        [
            "We propose Stellar Analyzer (STA) system.",
            "We also propose Other Analyzer (OTA) system.",
            "Additionally, our system always retrieves, leading to potentially unnecessary latency overhead.",
        ]
    )
    r = ExtractionClient({"strategy": "structured"}, provider=Echo()).extract(d)
    assert not any(a.qualifiers.semantic_status == "supported" for a in r.assertions)


def test_scalar_facts_do_not_inflate_numbered_statement_coverage():
    r = ExtractionClient({"strategy": "structured"}, provider=Omitted()).extract(
        "We collected 8 documents about images."
    )
    assert r.semantic_report.coverage[0]["numbered_candidates"] == 0


@pytest.mark.parametrize(
    "text,subject,kind,predicate,literal,target,target_kind",
    [
        (
            "Table 5: All training hyperparameters",
            "training hyperparameters",
            "parameter",
            "has-value",
            "All training hyperparameters",
            None,
            "concept",
        ),
        (
            "A post-processing model filters predictions, reducing errors and enhancing quality.",
            "post-processing model",
            "model",
            "has-limitation",
            "reducing errors and enhancing quality",
            None,
            "concept",
        ),
        (
            "The system consists of three components: PDF preprocessing, storage and answering.",
            "system",
            "system",
            "part-of",
            None,
            "PDF preprocessing",
            "method",
        ),
        (
            "We fine-tune the model using RAGAware finetuning.",
            "model",
            "model",
            "has-capability",
            None,
            "RAGAware finetuning",
            "method",
        ),
        (
            "The framework provides an end-to-end system that retrieves images.",
            "framework",
            "system",
            "has-capability",
            None,
            "end-to-end system that retrieves images",
            "task",
        ),
    ],
)
def test_unsupported_source_meaning_cannot_escape_through_a_different_predicate(
    text, subject, kind, predicate, literal, target, target_kind
):
    from test_structured_admission import Proposal

    r = ExtractionClient(
        {"strategy": "structured"},
        provider=Proposal(subject, kind, predicate, literal, target, target_kind),
    ).extract(text)
    assert not any(a.qualifiers.semantic_status == "supported" for a in r.assertions)


def test_factual_descriptions_are_context_not_hypotheses_or_conditional_truth():
    from test_structured_admission import Proposal

    class Description(Proposal):
        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            r = await super().complete_json(system, user, schema, **kwargs)
            if p["stage"] == "structured_generate":
                c = r.content["candidates"][0]
                c["conditions"] = [
                    {"value": "Nova can classify records.", "evidence_ids": c["evidence_ids"]}
                ]
                c["modality"] = "conditional"
            return r

    r = ExtractionClient(
        {"strategy": "structured"},
        provider=Description(
            "Nova", "system", "has-capability", target="classify records", target_kind="task"
        ),
    ).extract("Nova can classify records.")
    assert r.assertions and not r.assertions[0].qualifiers.conditions
    assert r.assertions[0].qualifiers.modality == "asserted"


def test_important_source_bounds_survive_omitted_model_generation():
    text = "For weighted automata over a field, the size of the minimal state cover for an arbitrary WFA S is at most the number of states of S. This makes the resulting test suite quadratic in n for a fixed k."
    r = ExtractionClient({"strategy": "structured"}, provider=Omitted()).extract(text)
    assert any(
        a.predicate_uri.endswith(":has-bound")
        and "at most" in a.literal
        and any("field" in c for c in a.qualifiers.conditions)
        for a in r.assertions
    )
    assert any(
        a.predicate_uri.endswith(":has-complexity") and "quadratic" in a.literal
        for a in r.assertions
    )


def test_explicit_practical_and_assumption_limits_survive_model_omission():
    from test_structured_ambient import scoped_document

    d = scoped_document(
        [
            "Assumption 4.1. The strength is compatible.",
            "Our method expects exact outputs, but physical systems in practice often cannot guarantee exact measurements and instead rely on sampling.",
            "The framework covers tree inputs, but Assumption 4.1 is not satisfied for the given strength and distributive law.",
        ]
    )
    r = ExtractionClient({"strategy": "structured"}, provider=Omitted()).extract(d)
    assert any(
        a.predicate_uri.endswith(":has-limitation") and "sampling" in a.literal
        for a in r.assertions
    )
    assert any(
        a.predicate_uri.endswith(":has-limitation") and "not satisfied" in a.literal
        for a in r.assertions
    )


def test_a_table_number_is_not_a_dataset_count_and_another_agent_is_not_the_model():
    from test_structured_admission import Proposal

    class Caption(Proposal):
        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            r = await super().complete_json(system, user, schema, **kwargs)
            if p["stage"] in {"structured_generate", "structured_repair"}:
                for c in r.content["candidates"]:
                    c["context"] = [
                        {
                            "role": "unit",
                            "value": "training hyperparameters",
                            "evidence_ids": c["evidence_ids"],
                        }
                    ]
            return r

    r = ExtractionClient(
        {"strategy": "structured"},
        provider=Caption("training hyperparameters", "dataset", "has-size", "5"),
    ).extract("Table 5: All training hyperparameters")
    assert not any(a.qualifiers.semantic_status == "supported" for a in r.assertions)
    r = ExtractionClient(
        {"strategy": "structured"},
        provider=Proposal(
            "model", "model", "has-capability", target="classify records", target_kind="task"
        ),
    ).extract("The model is fine-tuned, and the trainers can classify records.")
    assert not any(a.qualifiers.semantic_status == "supported" for a in r.assertions)
