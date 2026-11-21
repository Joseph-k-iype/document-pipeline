"""Qualified extraction preserves source meaning without changing legacy identities."""

from copy import deepcopy

import pytest

from knowledge_docs import DocumentClient
from knowledge_docs.contracts import ProcessingContext
from knowledge_docs.errors import ValidationFailure
from knowledge_docs.identity import identifier
from knowledge_docs.intelligence.extraction import Extractor
from knowledge_docs.intelligence.openrouter import Completion


class Provider:
    capabilities = {"model": "fixture"}

    def __init__(self, response):
        self.response = response

    async def complete_json(self, system, user, schema, *, context):
        return Completion(content=deepcopy(self.response), model="fixture", usage={})


def fixture():
    document = DocumentClient().parse(
        b"If approved, Acme may not pay Beta 25 INR on 2027-01-01.", media_type="text/plain"
    )
    block = document.blocks[0]
    entities = []
    for key, label in [("a", "Acme"), ("b", "Beta")]:
        start = block.text.index(label)
        entities.append(
            dict(
                mention_id=key,
                label=label,
                class_uri="urn:knowledge-docs:open:class:company",
                block_id=block.block_id,
                start=start,
                end=start + len(label),
                quote=label,
            )
        )
    assertion = dict(
        subject_mention="a",
        object_mention="b",
        predicate_uri="urn:knowledge-docs:open:property:pays",
        literal=None,
        block_id=block.block_id,
        start=0,
        end=len(block.text),
        quote=block.text,
    )
    return document, dict(entities=entities, assertions=[assertion])


async def extract(document, response):
    return await Extractor(Provider(response)).extract(
        document, context=ProcessingContext(tenant_id="t", workspace_id="w", source_policy_ref="p")
    )


@pytest.mark.asyncio
async def test_negation_modality_conditions_quantities_and_dates_survive_exact_grounding():
    document, response = fixture()
    response["assertions"][0].update(
        qualifiers=dict(
            polarity="negative",
            modality="possible",
            conditions=["If approved"],
            quantities=[dict(value="25", unit="INR")],
        ),
        validity=dict(valid_time=dict(start="2027-01-01T00:00:00Z")),
    )
    candidate = await extract(document, response)
    assertion = candidate.assertions[0]
    assert assertion.schema_version == 2
    assert (
        assertion.qualifiers.polarity == "negative" and assertion.qualifiers.modality == "possible"
    )
    assert assertion.qualifiers.conditions == ["If approved"]
    assert assertion.qualifiers.quantities[0].unit == "INR"
    assert assertion.validity.recorded_time is None
    assert assertion.support_groups[0].document_ids == [document.document_id]
    assert assertion.support_groups[0].evidence_refs == document.blocks[0].evidence_refs
    assert candidate.assertion_grounding[0].quote == document.blocks[0].text
    assert assertion.state == "candidate"


@pytest.mark.asyncio
async def test_metadata_free_legacy_assertion_keeps_original_id_and_schema():
    document, response = fixture()
    candidate = await extract(document, response)
    assertion = candidate.assertions[0]
    item = response["assertions"][0]
    assert assertion.schema_version is None and assertion.qualifiers is None
    assert assertion.id == identifier(
        "assertion",
        document.generation_id,
        "",
        assertion.subject_id,
        item["predicate_uri"],
        assertion.object_id,
        None,
        item["block_id"],
        item["start"],
        item["end"],
        item["quote"],
        document.blocks[0].evidence_refs,
    )
    response["assertions"][0]["qualifiers"] = {"polarity": "negative", "modality": "possible"}
    qualified = await extract(document, response)
    assert qualified.assertions[0].id != assertion.id


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        {"qualifiers": {"conditions": ["if never written"]}},
        {"qualifiers": {"attribution": "Invented speaker"}},
        {"qualifiers": {"quantities": [{"value": "9000", "unit": "INR"}]}},
        {"qualifiers": {"supporting_refs": ["not-a-source-ref"]}},
        {"validity": {"valid_time": {"start": "2040-01-01T00:00:00Z"}}},
        {"validity": {"recorded_time": {"start": "2026-11-20T00:00:00Z"}}},
    ],
)
async def test_unsupported_qualification_details_are_not_accepted(change):
    document, response = fixture()
    response["assertions"][0].update(change)
    with pytest.raises(ValidationFailure):
        await extract(document, response)
