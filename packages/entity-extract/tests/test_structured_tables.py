"""Native measurements must keep the row, column and experiment semantics."""

from chunk_embed.documents import ChunkDocument


def matrix_document():
    from document_parser.contracts import TableArtifact, TableCell

    doc = ChunkDocument.from_text(
        "System\tLLM Agent\tAccuracy @0.9\tAccuracy @0.95\nBaseline\tModel A\t0.4\t0.2\nEnhanced\tModel A\t0.8\t0.6"
    )
    block = doc.blocks[0]
    rows = [line.split("\t") for line in block.text.splitlines()]
    table = TableArtifact(
        table_id="table-one",
        block_id=block.block_id,
        cells=[
            TableCell(row=r, column=c, text=v, is_header=r == 0, evidence_refs=block.evidence_refs)
            for r, row in enumerate(rows)
            for c, v in enumerate(row)
        ],
    )
    return doc.model_copy(update={"tables": (table,)})


def test_native_table_materializes_values_with_distinct_system_and_threshold_context():
    from entity_extract.structured.tables import table_candidates

    doc = matrix_document()
    batch = table_candidates(
        doc, [{"block_id": doc.blocks[0].block_id, "start": 0, "text": doc.blocks[0].text}]
    )
    facts = batch.output.assertions
    assert len(facts) == 4
    assert [(a.literal, [(c.role, c.value) for c in a.qualifiers.context]) for a in facts] == [
        (
            "0.4",
            [
                ("model", "Model A"),
                ("system", "Baseline"),
                ("metric", "Accuracy"),
                ("threshold", "0.9"),
            ],
        ),
        (
            "0.2",
            [
                ("model", "Model A"),
                ("system", "Baseline"),
                ("metric", "Accuracy"),
                ("threshold", "0.95"),
            ],
        ),
        (
            "0.8",
            [
                ("model", "Model A"),
                ("system", "Enhanced"),
                ("metric", "Accuracy"),
                ("threshold", "0.9"),
            ],
        ),
        (
            "0.6",
            [
                ("model", "Model A"),
                ("system", "Enhanced"),
                ("metric", "Accuracy"),
                ("threshold", "0.95"),
            ],
        ),
    ]
    assert all(a.predicate_uri.endswith(":has-accuracy") for a in facts)
    assert len(batch.cells) == 4
    from entity_extract import ExtractionClient

    values = ExtractionClient()._validate(
        batch.output,
        doc,
        [{"block_id": b.block_id, "start": 0, "text": b.text} for b in doc.blocks],
        None,
        None,
    )
    assert len(values[2]) == 4


def test_only_the_window_owning_the_start_of_a_table_materializes_it():
    from entity_extract.structured.tables import table_candidates

    doc = matrix_document()
    b = doc.blocks[0]
    assert not table_candidates(
        doc, [{"block_id": b.block_id, "start": 20, "text": b.text[20:]}]
    ).output.assertions


def test_native_measurement_keeps_the_nearby_test_dataset_and_caption():
    from entity_extract.structured.tables import table_candidates

    base = matrix_document()
    text = base.blocks[0].text
    paragraph = "Both systems were evaluated using the same set of 100 test questions."
    source = ChunkDocument.from_text(
        paragraph + "\n" + text + "\nTable 1: Comparison with baseline"
    )
    template = source.blocks[0]
    blocks = [
        template.model_copy(update={"block_id": "data", "text": paragraph, "page_number": 1}),
        template.model_copy(update={"block_id": "table", "text": text, "page_number": 1}),
        template.model_copy(
            update={
                "block_id": "caption",
                "text": "Table 1: Comparison with baseline",
                "page_number": 1,
            }
        ),
    ]
    doc = source.model_copy(
        update={
            "blocks": blocks,
            "tables": [base.tables[0].model_copy(update={"block_id": "table"})],
        }
    )
    batch = table_candidates(doc, [{"block_id": "table", "start": 0, "text": text}])
    q = batch.output.assertions[0].qualifiers
    assert any(c.role == "dataset" and c.value == "100 test questions" for c in q.context)
    assert any(c.role == "experiment" and "Table 1" in c.value for c in q.context)


def test_parameter_default_and_configured_values_are_both_accounted_for():
    from entity_extract.structured.tables import table_candidates

    doc = matrix_document()
    text = "Parameter\tDefault\tConfigured\tDescription\nlearning rate\t0.01\t0.02\tStep size"
    from document_parser.contracts import TableCell

    block = doc.blocks[0].model_copy(update={"text": text})
    cells = [
        TableCell(row=r, column=c, text=t, evidence_refs=block.evidence_refs)
        for r, line in enumerate(text.splitlines())
        for c, t in enumerate(line.split("\t"))
    ]
    doc = doc.model_copy(
        update={"blocks": (block,), "tables": (doc.tables[0].model_copy(update={"cells": cells}),)}
    )
    batch = table_candidates(doc, [{"block_id": block.block_id, "start": 0, "text": text}])
    assert {a.literal for a in batch.output.assertions} == {"0.01", "0.02"}
    assert len(batch.cells) == 2
    assert {
        c.value
        for a in batch.output.assertions
        for c in a.qualifiers.context
        if c.role == "value_role"
    } == {"Default", "Configured"}


def test_parameter_observation_does_not_conflate_defaults_or_other_models():
    from entity_extract.models import AssertionProposal, EntityProposal, EvidenceSpan
    from entity_extract.semantic import AssertionQualifiers, ClaimContext
    from entity_extract.source_review import NumericSourceObservation
    from entity_extract.structured.runtime import _parameter_conflict
    from entity_extract.structured.vocabulary import CLASS, PROPERTY

    doc = matrix_document()
    span = EvidenceSpan(
        block_id=doc.blocks[0].block_id, start=0, end=4, quote=doc.blocks[0].text[:4]
    )
    entity = EntityProposal(
        local_id="p", label="learning rate", class_uri=CLASS + "parameter", evidence=(span,)
    )
    proposal = AssertionProposal(
        subject="p",
        predicate_uri=PROPERTY + "has-value",
        literal="0.01",
        evidence=(span,),
        qualifiers=AssertionQualifiers(
            context=(
                ClaimContext(role="value_role", value="Default"),
                ClaimContext(role="model", value="Model A"),
            )
        ),
    )
    observation = NumericSourceObservation(
        "learning rate", "0.01", "0.02", ("prose", "table"), doc.tables[0].table_id, "Configured"
    )
    units = {
        "prose": {"text": "Model B learning rate 0.01", "spans": [{"block_id": "prose"}]},
        "table": {"text": "Configured", "spans": [{"block_id": doc.blocks[0].block_id}]},
    }
    assert _parameter_conflict(proposal, {"p": entity}, [observation], doc, units) is None
    proposal = proposal.model_copy(
        update={
            "qualifiers": AssertionQualifiers(
                context=(ClaimContext(role="model", value="Model A"),)
            )
        }
    )
    assert _parameter_conflict(proposal, {"p": entity}, [observation], doc, units) is None


def test_explicit_different_parameter_owners_are_not_a_source_conflict():
    from document_parser.contracts import TableCell
    from entity_extract.source_review import numeric_observations
    from entity_extract.structured.runtime import _parameter_conflict
    from entity_extract.structured.tables import table_candidates

    base = matrix_document()
    template = base.blocks[0]
    text = "Parameter\tConfigured\nlearning rate\t0.02"
    blocks = [
        template.model_copy(
            update={"block_id": "prose", "text": "ModelA learning rate 0.01.", "page_number": 1}
        ),
        template.model_copy(update={"block_id": "table", "text": text, "page_number": 1}),
        template.model_copy(
            update={
                "block_id": "caption",
                "text": "Table 1: All ModelB configurations",
                "page_number": 1,
            }
        ),
    ]
    cells = [
        TableCell(row=r, column=c, text=t, evidence_refs=template.evidence_refs)
        for r, line in enumerate(text.splitlines())
        for c, t in enumerate(line.split("\t"))
    ]
    doc = base.model_copy(
        update={
            "blocks": blocks,
            "tables": (base.tables[0].model_copy(update={"block_id": "table", "cells": cells}),),
        }
    )
    units = {
        "prose": {"text": blocks[0].text, "kind": "paragraph", "spans": [{"block_id": "prose"}]},
        "table": {"text": text, "kind": "table", "spans": [{"block_id": "table"}]},
    }
    observations = numeric_observations(doc, units)
    assert observations[0].prose_owner == "ModelA"
    batch = table_candidates(doc, [{"block_id": "table", "start": 0, "text": text}])
    proposal = batch.output.assertions[0]
    assert any(c.value == "ModelB" for c in proposal.qualifiers.context)
    assert (
        _parameter_conflict(
            proposal, {e.local_id: e for e in batch.output.entities}, observations, doc, units
        )
        is None
    )


def test_configured_prose_value_does_not_turn_a_native_default_into_a_conflict():
    from document_parser.contracts import TableCell
    from entity_extract.source_review import numeric_observations
    from entity_extract.structured.runtime import _parameter_conflict
    from entity_extract.structured.tables import table_candidates

    base = matrix_document()
    template = base.blocks[0]
    text = "Parameter\tDefault\nlearning rate\t0.01"
    blocks = [
        template.model_copy(
            update={
                "block_id": "prose",
                "text": "ModelA configured learning rate 0.02.",
                "page_number": 1,
            }
        ),
        template.model_copy(update={"block_id": "table", "text": text, "page_number": 1}),
        template.model_copy(
            update={
                "block_id": "caption",
                "text": "Table 1: All ModelA configurations",
                "page_number": 1,
            }
        ),
    ]
    cells = [
        TableCell(row=r, column=c, text=t, evidence_refs=template.evidence_refs)
        for r, line in enumerate(text.splitlines())
        for c, t in enumerate(line.split("\t"))
    ]
    doc = base.model_copy(
        update={
            "blocks": blocks,
            "tables": (base.tables[0].model_copy(update={"block_id": "table", "cells": cells}),),
        }
    )
    units = {
        "prose": {"text": blocks[0].text, "kind": "paragraph", "spans": [{"block_id": "prose"}]},
        "table": {"text": text, "kind": "table", "spans": [{"block_id": "table"}]},
    }
    observations = numeric_observations(doc, units)
    batch = table_candidates(doc, [{"block_id": "table", "start": 0, "text": text}])
    assert (
        _parameter_conflict(
            batch.output.assertions[0],
            {e.local_id: e for e in batch.output.entities},
            observations,
            doc,
            units,
        )
        is None
    )


def test_neighboring_experiment_threshold_is_not_invented_for_an_unqualified_table():
    from document_parser.contracts import TableCell
    from entity_extract import ExtractionClient
    from entity_extract.structured.tables import table_candidates

    base = matrix_document()
    template = base.blocks[0]
    text = "Model\tAccuracy\nModelA\t0.5"
    blocks = [
        template.model_copy(
            update={
                "block_id": "intro",
                "text": "The preceding experiment used accuracy@0.95 on 100 test questions.",
                "page_number": 1,
            }
        ),
        template.model_copy(update={"block_id": "table", "text": text, "page_number": 1}),
        template.model_copy(
            update={"block_id": "caption", "text": "Table 1: Other experiment", "page_number": 1}
        ),
    ]
    cells = [
        TableCell(row=r, column=c, text=t, evidence_refs=template.evidence_refs)
        for r, line in enumerate(text.splitlines())
        for c, t in enumerate(line.split("\t"))
    ]
    doc = base.model_copy(
        update={
            "blocks": blocks,
            "tables": (base.tables[0].model_copy(update={"block_id": "table", "cells": cells}),),
        }
    )
    batch = table_candidates(doc, [{"block_id": "table", "start": 0, "text": text}])
    admitted = [{"block_id": b.block_id, "start": 0, "text": b.text} for b in blocks]
    assert len(ExtractionClient()._validate(batch.output, doc, admitted, None, None)[2]) == 1
    assert not any(c.role == "threshold" for c in batch.output.assertions[0].qualifiers.context)
