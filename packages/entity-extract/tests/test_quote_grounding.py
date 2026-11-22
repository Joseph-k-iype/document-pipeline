import json

import pytest
from entity_extract.providers import Completion


class Quotes:
    capabilities = {"provider": "fixture", "model": "quoted-test", "remote": False}

    def __init__(self, quote="Alice works at Acme."):
        self.quote = quote
        self.schema = None

    async def complete_json(self, system, user, schema, *, context):
        self.schema = schema
        block = json.loads(user)["blocks"][0]
        return Completion(
            {
                "entities": [
                    {
                        "local_id": "a",
                        "label": "Alice",
                        "class_uri": "urn:knowledge-docs:open:class:person",
                        "evidence": [{"block_id": block["block_id"], "quote": self.quote}],
                    }
                ],
                "assertions": [],
            },
            "quoted-test",
            {},
        )


@pytest.mark.asyncio
async def test_quote_grounding_derives_original_offsets_and_quote_without_changing_source():
    from entity_extract.grounding import QuoteGroundingProvider
    from entity_extract.models import ModelOutput

    provider = Quotes("Alice works at Acme.")
    result = await QuoteGroundingProvider(provider).complete_json(
        "Source claims",
        json.dumps(
            {
                "stage": "extract",
                "blocks": [{"block_id": "b", "start": 10, "text": "Alice works\nat Acme."}],
            }
        ),
        ModelOutput.model_json_schema(),
        context=None,
    )
    span = ModelOutput.model_validate(result.content).entities[0].evidence[0]
    assert (span.block_id, span.start, span.end, span.quote) == (
        "b",
        10,
        30,
        "Alice works\nat Acme.",
    )
    assert "start" not in provider.schema["$defs"]["EvidenceSpan"]["properties"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text,quote",
    [
        ("Alice works at Acme.", "Invented quote"),
        ("Alice works at Acme. Alice works at Acme.", "Alice works at Acme."),
    ],
)
async def test_quote_grounding_rejects_missing_or_ambiguous_support(text, quote):
    from entity_extract.errors import ValidationFailure
    from entity_extract.grounding import QuoteGroundingProvider
    from entity_extract.models import ModelOutput

    with pytest.raises(ValidationFailure):
        await QuoteGroundingProvider(Quotes(quote)).complete_json(
            "Source claims",
            json.dumps(
                {"stage": "extract", "blocks": [{"block_id": "b", "start": 0, "text": text}]}
            ),
            ModelOutput.model_json_schema(),
            context=None,
        )


@pytest.mark.asyncio
async def test_catalog_grounding_selects_exact_source_without_model_offsets_or_quote_copying():
    from entity_extract.grounding import QuoteGroundingProvider
    from entity_extract.models import ModelOutput

    class Selector:
        capabilities = {"provider": "fixture", "model": "quoted-test", "remote": False}

        async def complete_json(self, system, user, schema, *, context):
            catalog = json.loads(user)["evidence_catalog"]
            assert catalog[0]["text"] == "Alice works\nat Acme."
            assert set(schema["$defs"]["EvidenceSpan"]["properties"]) == {"quote_id"}
            return Completion(
                {
                    "entities": [
                        {
                            "local_id": "a",
                            "label": "Alice",
                            "class_uri": "urn:knowledge-docs:open:class:person",
                            "evidence": [{"quote_id": catalog[0]["id"]}],
                        }
                    ],
                    "assertions": [],
                },
                "quoted-test",
                {},
            )

    result = await QuoteGroundingProvider(Selector(), quote_catalog=True).complete_json(
        "Source claims",
        json.dumps(
            {
                "stage": "extract",
                "blocks": [{"block_id": "b", "start": 10, "text": "Alice works\nat Acme."}],
            }
        ),
        ModelOutput.model_json_schema(),
        context=None,
    )
    span = ModelOutput.model_validate(result.content).entities[0].evidence[0]
    assert (span.block_id, span.start, span.end, span.quote) == (
        "b",
        10,
        30,
        "Alice works\nat Acme.",
    )


@pytest.mark.asyncio
async def test_explicit_omit_policy_keeps_grounded_claims_and_removes_unsupported_dependencies():
    from entity_extract.grounding import QuoteGroundingProvider
    from entity_extract.models import ModelOutput

    class Selector:
        capabilities = {"provider": "fixture", "model": "quoted-test", "remote": False}

        async def complete_json(self, system, user, schema, *, context):
            return Completion(
                {
                    "entities": [
                        {
                            "local_id": "a",
                            "label": "Alice",
                            "class_uri": "urn:knowledge-docs:open:class:person",
                            "evidence": [{"quote_id": "q0"}],
                        },
                        {
                            "local_id": "b",
                            "label": "Invented person",
                            "class_uri": "urn:knowledge-docs:open:class:person",
                            "evidence": [{"quote_id": "q0"}],
                        },
                    ],
                    "assertions": [
                        {
                            "subject": "a",
                            "predicate_uri": "urn:knowledge-docs:open:property:works-at",
                            "literal": "Acme",
                            "evidence": [{"quote_id": "q0"}],
                        },
                        {
                            "subject": "b",
                            "predicate_uri": "urn:knowledge-docs:open:property:works-at",
                            "literal": "Acme",
                            "evidence": [{"quote_id": "q0"}],
                        },
                    ],
                },
                "quoted-test",
                {},
            )

    result = await QuoteGroundingProvider(
        Selector(), quote_catalog=True, invalid_candidates="omit"
    ).complete_json(
        "Source claims",
        json.dumps(
            {
                "stage": "extract",
                "blocks": [{"block_id": "b", "start": 0, "text": "Alice works at Acme."}],
            }
        ),
        ModelOutput.model_json_schema(),
        context=None,
    )
    output = ModelOutput.model_validate(result.content)
    assert [e.local_id for e in output.entities] == ["a"]
    assert [a.subject for a in output.assertions] == ["a"]


@pytest.mark.asyncio
async def test_omit_policy_rejects_paraphrased_literals_even_when_quote_id_is_valid():
    from entity_extract.grounding import QuoteGroundingProvider
    from entity_extract.models import ModelOutput

    class Selector:
        capabilities = {"provider": "fixture", "model": "quoted-test", "remote": False}

        async def complete_json(self, *args, **kwargs):
            return Completion(
                {
                    "entities": [
                        {
                            "local_id": "a",
                            "label": "Alice",
                            "class_uri": "urn:knowledge-docs:open:class:person",
                            "evidence": [{"quote_id": "q0"}],
                        }
                    ],
                    "assertions": [
                        {
                            "subject": "a",
                            "predicate_uri": "urn:knowledge-docs:open:property:works-at",
                            "literal": "a company in London",
                            "evidence": [{"quote_id": "q0"}],
                        }
                    ],
                },
                "quoted-test",
                {},
            )

    result = await QuoteGroundingProvider(
        Selector(), quote_catalog=True, invalid_candidates="omit"
    ).complete_json(
        "Source claims",
        json.dumps(
            {
                "stage": "extract",
                "blocks": [{"block_id": "b", "start": 0, "text": "Alice works at Acme."}],
            }
        ),
        ModelOutput.model_json_schema(),
        context=None,
    )
    assert result.content["entities"]
    assert result.content["assertions"] == []


@pytest.mark.asyncio
async def test_open_vocabulary_class_cannot_use_a_property_identifier():
    from entity_extract.grounding import QuoteGroundingProvider
    from entity_extract.models import ModelOutput

    class Selector:
        capabilities = {"provider": "fixture", "model": "quoted-test", "remote": False}

        async def complete_json(self, *args, **kwargs):
            return Completion(
                {
                    "entities": [
                        {
                            "local_id": "a",
                            "label": "Alice",
                            "class_uri": "urn:knowledge-docs:open:property:person",
                            "evidence": [{"quote_id": "q0"}],
                        }
                    ],
                    "assertions": [],
                },
                "quoted-test",
                {},
            )

    result = await QuoteGroundingProvider(
        Selector(), quote_catalog=True, invalid_candidates="omit"
    ).complete_json(
        "Source claims",
        json.dumps(
            {
                "stage": "extract",
                "ontology": {},
                "blocks": [{"block_id": "b", "start": 0, "text": "Alice works at Acme."}],
            }
        ),
        ModelOutput.model_json_schema(),
        context=None,
    )
    assert result.content["entities"] == []


@pytest.mark.asyncio
async def test_omit_policy_rejects_invented_source_times_in_a_grounded_quote():
    from entity_extract.grounding import QuoteGroundingProvider
    from entity_extract.models import ModelOutput

    class Selector:
        capabilities = {"provider": "fixture", "model": "quoted-test", "remote": False}

        async def complete_json(self, *args, **kwargs):
            return Completion(
                {
                    "entities": [
                        {
                            "local_id": "a",
                            "label": "Alice",
                            "class_uri": "urn:knowledge-docs:open:class:person",
                            "evidence": [{"quote_id": "q0"}],
                        }
                    ],
                    "assertions": [
                        {
                            "subject": "a",
                            "predicate_uri": "urn:knowledge-docs:open:property:works-at",
                            "literal": "Acme",
                            "evidence": [{"quote_id": "q0"}],
                            "validity": {"source_times": [{"value": "2026-11-22"}]},
                        }
                    ],
                },
                "quoted-test",
                {},
            )

    result = await QuoteGroundingProvider(
        Selector(), quote_catalog=True, invalid_candidates="omit"
    ).complete_json(
        "Source claims",
        json.dumps(
            {
                "stage": "extract",
                "blocks": [{"block_id": "b", "start": 0, "text": "Alice works at Acme."}],
            }
        ),
        ModelOutput.model_json_schema(),
        context=None,
    )
    assert result.content["assertions"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("quote,text", [("1", "½ mg"), ("i", "ﬁ")])
async def test_quote_alignment_cannot_select_part_of_a_unicode_expansion(quote, text):
    from entity_extract.errors import ValidationFailure
    from entity_extract.grounding import QuoteGroundingProvider
    from entity_extract.models import ModelOutput

    class PartialExpansion:
        capabilities = {"provider": "fixture", "model": "quoted-test", "remote": False}

        async def complete_json(self, *args, **kwargs):
            return Completion(
                {
                    "entities": [
                        {
                            "local_id": "a",
                            "label": quote,
                            "class_uri": "urn:knowledge-docs:open:class:concept",
                            "evidence": [{"block_id": "b", "quote": quote}],
                        }
                    ],
                    "assertions": [],
                },
                "quoted-test",
                {},
            )

    with pytest.raises(ValidationFailure):
        await QuoteGroundingProvider(PartialExpansion()).complete_json(
            "Source",
            json.dumps(
                {"stage": "extract", "blocks": [{"block_id": "b", "start": 0, "text": text}]}
            ),
            ModelOutput.model_json_schema(),
            context=None,
        )


@pytest.mark.asyncio
async def test_relation_only_stage_preserves_claims_using_admitted_seed_entity_ids():
    from entity_extract.grounding import QuoteGroundingProvider
    from entity_extract.models import ModelOutput

    class Relations:
        capabilities = {"provider": "fixture", "model": "quoted-test", "remote": False}

        async def complete_json(self, *args, **kwargs):
            return Completion(
                {
                    "entities": [],
                    "assertions": [
                        {
                            "subject": "a",
                            "object": "b",
                            "predicate_uri": "urn:knowledge-docs:open:property:works-at",
                            "evidence": [{"quote_id": "q0"}],
                        }
                    ],
                },
                "quoted-test",
                {},
            )

    result = await QuoteGroundingProvider(Relations(), quote_catalog=True).complete_json(
        "Source",
        json.dumps(
            {
                "stage": "relations",
                "mentions": [{"local_id": "a"}, {"local_id": "b"}],
                "blocks": [{"block_id": "b", "start": 0, "text": "Alice works at Acme."}],
            }
        ),
        ModelOutput.model_json_schema(),
        context=None,
    )
    assert result.content["entities"] == []
    assert result.content["assertions"][0]["subject"] == "a"


@pytest.mark.asyncio
async def test_catalog_generation_limits_bound_output_instead_of_only_rejecting_after_generation():
    from entity_extract.grounding import QuoteGroundingProvider
    from entity_extract.models import ModelOutput

    class Bounded(Quotes):
        async def complete_json(self, system, user, schema, **kwargs):
            assert schema["properties"]["entities"]["maxItems"] == 24
            assert schema["properties"]["assertions"]["maxItems"] == 12
            return Completion({"entities": [], "assertions": []}, "quoted-test", {})

    await QuoteGroundingProvider(
        Bounded(), quote_catalog=True, max_entities=24, max_assertions=12
    ).complete_json(
        "Source",
        json.dumps({"stage": "extract", "blocks": [{"block_id": "b", "text": "Original source."}]}),
        ModelOutput.model_json_schema(),
        context=None,
    )


@pytest.mark.asyncio
async def test_omit_mode_never_retargets_claims_through_duplicate_entity_ids():
    from entity_extract.grounding import QuoteGroundingProvider
    from entity_extract.models import ModelOutput

    class Duplicate(Quotes):
        async def complete_json(self, system, user, schema, **kwargs):
            q = json.loads(user)["evidence_catalog"][0]["id"]
            return Completion(
                {
                    "entities": [
                        {
                            "local_id": "same",
                            "label": label,
                            "class_uri": "urn:knowledge-docs:open:class:concept",
                            "evidence": [{"quote_id": q}],
                        }
                        for label in ("Alice", "Acme")
                    ],
                    "assertions": [
                        {
                            "subject": "same",
                            "object": "same",
                            "predicate_uri": "urn:knowledge-docs:open:property:works-at",
                            "evidence": [{"quote_id": q}],
                        }
                    ],
                },
                "quoted-test",
                {},
            )

    reply = await QuoteGroundingProvider(
        Duplicate(), quote_catalog=True, invalid_candidates="omit"
    ).complete_json(
        "Source",
        json.dumps(
            {"stage": "extract", "blocks": [{"block_id": "b", "text": "Alice works at Acme."}]}
        ),
        ModelOutput.model_json_schema(),
        context=None,
    )
    assert reply.content["entities"] == []
    assert reply.content["assertions"] == []
