"""Structured claims retain essential fields without changing historical identity."""

import pytest
from entity_extract.semantic import AssertionQualifiers


def test_legacy_qualifiers_keep_their_exact_serialized_shape():
    assert AssertionQualifiers().model_dump() == {
        "polarity": "unknown",
        "modality": "unknown",
        "attribution": None,
        "conditions": [],
        "quantities": [],
        "supporting_refs": [],
    }


def test_context_and_field_support_are_typed_and_round_trip():
    payload = {
        "polarity": "positive",
        "modality": "asserted",
        "context": [{"role": "metric", "value": "Accuracy"}, {"role": "threshold", "value": "0.9"}],
        "field_support": [
            {"field": "/literal", "evidence_indices": [0]},
            {"field": "/context/1", "evidence_indices": [1]},
        ],
        "scope_id": "table-block",
        "semantic_status": "supported",
    }
    value = AssertionQualifiers.model_validate(payload)
    assert value.context[1].role == "threshold"
    assert value.field_support[0].evidence_indices == (0,)
    assert AssertionQualifiers.model_validate_json(value.model_dump_json()) == value


@pytest.mark.parametrize("indices", [[], [-1], [0, 0]])
def test_field_support_rejects_empty_negative_or_duplicate_indices(indices):
    with pytest.raises(ValueError):
        AssertionQualifiers.model_validate(
            {"field_support": [{"field": "/literal", "evidence_indices": indices}]}
        )


class StructuredEmployment:
    capabilities = {"remote": False, "provider": "fixture", "model": "fixture-extraction-v1"}

    def __init__(self, mutation):
        self.mutation = mutation

    async def complete_json(self, system, user, schema, **kwargs):
        import json

        from knowledge_product_fixtures import FixtureCompletion

        result = await FixtureCompletion().complete_json(system, user, schema, **kwargs)
        block = json.loads(user)["blocks"][0]
        q = {
            "polarity": "positive",
            "modality": "asserted",
            "scope_id": block["block_id"],
            "semantic_status": "supported",
            "context": [],
            "field_support": [
                {"field": f, "evidence_indices": [0]}
                for f in ["/subject", "/object", "/predicate", "/polarity", "/modality"]
            ],
        }
        q.update(self.mutation)
        result.content["assertions"][0]["qualifiers"] = q
        return result


@pytest.mark.parametrize(
    "mutation",
    [
        {
            "context": [{"role": "metric", "value": "Accuracy"}],
            "field_support": [
                {"field": f, "evidence_indices": [0]}
                for f in [
                    "/subject",
                    "/object",
                    "/predicate",
                    "/polarity",
                    "/modality",
                    "/context/0",
                ]
            ],
        },
        {"field_support": [{"field": "/subject", "evidence_indices": [99]}]},
        {"field_support": []},
    ],
)
def test_public_client_rejects_ungrounded_structured_fields(mutation):
    from entity_extract import ExtractionClient
    from entity_extract.errors import ValidationFailure

    with pytest.raises(ValidationFailure):
        ExtractionClient(
            {"strategy": "llm_joint"}, provider=StructuredEmployment(mutation)
        ).extract("Alice works at Acme.")


def test_contextual_measurements_cannot_become_unqualified_positive_graph_shortcuts():
    from types import SimpleNamespace

    from entity_extract.semantic import permits_positive_shortcut

    q = AssertionQualifiers(
        polarity="positive",
        modality="asserted",
        context=[{"role": "threshold", "value": "0.9"}],
        scope_id="table-one",
    )
    assert not permits_positive_shortcut(SimpleNamespace(schema_version=2, qualifiers=q))
