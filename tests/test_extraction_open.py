"""Ontology-free extraction at the public Extractor seam, with no network calls."""

import json

import pytest
from postgres_test_support import postgres_test_url

from knowledge_docs import DocumentClient
from knowledge_docs.contracts import ProcessingContext
from knowledge_docs.errors import ValidationFailure
from knowledge_docs.intelligence.extraction import Extractor
from knowledge_docs.intelligence.openrouter import Completion


def context():
    return ProcessingContext(tenant_id="t", workspace_id="w", source_policy_ref="p")


class GroundedProvider:
    capabilities = {"model": "requested-model"}

    async def complete_json(self, system, user, schema, *, context):
        self.system, self.payload = system, json.loads(user)
        block = self.payload["blocks"][0]
        text, block_id = block["text"], block["block_id"]

        def mention(local_id, label):
            start = text.index(label)
            return dict(
                mention_id=local_id,
                label=label,
                class_uri="urn:knowledge-docs:open:class:company",
                block_id=block_id,
                start=start,
                end=start + len(label),
                quote=label,
            )

        return Completion(
            content={
                "entities": [mention("a", "Acme"), mention("b", "Béta")],
                "assertions": [
                    dict(
                        subject_mention="a",
                        predicate_uri="urn:knowledge-docs:open:property:supplies",
                        object_mention="b",
                        literal=None,
                        block_id=block_id,
                        start=2,
                        end=21,
                        quote="Acme supplies Béta.",
                    ),
                    dict(
                        subject_mention="a",
                        predicate_uri="urn:knowledge-docs:open:property:located-in",
                        object_mention=None,
                        literal="日本",
                        block_id=block_id,
                        start=21,
                        end=35,
                        quote="Acme is in 日本.",
                    ),
                ],
            },
            model="resolved-model-revision",
            usage={"total_tokens": 12},
        )


@pytest.mark.asyncio
async def test_no_ontology_extracts_grounded_entities_resource_and_literal_facts_as_proposals():
    document = DocumentClient().parse(
        "🙂 Acme supplies Béta.Acme is in 日本.".encode(), media_type="text/plain"
    )
    provider = GroundedProvider()
    result = await Extractor(provider).extract(document, context=context())

    assert result.extraction_mode == "open"
    assert result.ontology_version_id == "" and result.ontology_contexts == []
    assert result.model == "resolved-model-revision" and result.usage["total_tokens"] == 12
    assert [entity.label for entity in result.entities] == ["Acme", "Béta"]
    assert result.assertions[0].object_id == result.entities[1].id
    assert result.assertions[1].literal == "日本"
    assert all(
        item.ontology_version == "" and item.state == "candidate" for item in result.assertions
    )
    assert all(item.status == "needs_review" for item in result.relation_assessments)
    for item in [*result.mentions, *result.assertion_grounding]:
        assert document.blocks[0].text[item.start : item.end] == item.quote
    vocabulary = {item.uri: item for item in result.discovered_vocabulary}
    assert set(vocabulary) == {
        "urn:knowledge-docs:open:class:company",
        "urn:knowledge-docs:open:property:supplies",
        "urn:knowledge-docs:open:property:located-in",
    }
    assert all(
        item.status == "proposed"
        and item.provenance == "model_discovery"
        and item.model == "resolved-model-revision"
        and item.evidence_refs == document.blocks[0].evidence_refs
        for item in vocabulary.values()
    )
    assert provider.payload["extraction_mode"] == "open"
    assert "ontology_version" not in provider.payload
    assert "untrusted" in provider.system


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field,value",
    [
        ("class_uri", "https://example.org/Company"),
        ("class_uri", "urn:knowledge-docs:open:class:Company"),
        ("class_uri", "urn:knowledge-docs:open:class:company/../../admin"),
        ("class_uri", "urn:knowledge-docs:open:class:" + "a" * 65),
        ("class_uri", "urn:knowledge-docs:open:class:会社"),
        ("predicate_uri", "javascript:alert(1)"),
        ("predicate_uri", "urn:knowledge-docs:open:class:supplies"),
        ("predicate_uri", "urn:knowledge-docs:open:property:supplies--to"),
        ("predicate_uri", "urn:knowledge-docs:open:property:supplies\n"),
    ],
)
async def test_open_extraction_rejects_arbitrary_unsafe_or_noncanonical_vocabulary(field, value):
    class Provider(GroundedProvider):
        async def complete_json(self, *args, **kwargs):
            result = await super().complete_json(*args, **kwargs)
            result.content["entities" if field == "class_uri" else "assertions"][0][field] = value
            return result

    document = DocumentClient().parse(
        "🙂 Acme supplies Béta.Acme is in 日本.".encode(), media_type="text/plain"
    )
    with pytest.raises(ValidationFailure):
        await Extractor(Provider()).extract(document, None, context=context())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "invalid",
    ["reference", "literal", "quote", "object_cardinality", "empty_reference", "empty_literal"],
)
async def test_open_extraction_rejects_unresolved_objects_and_ungrounded_evidence(invalid):
    class Provider(GroundedProvider):
        async def complete_json(self, *args, **kwargs):
            result = await super().complete_json(*args, **kwargs)
            assertion = result.content["assertions"][0]
            if invalid == "reference":
                assertion["object_mention"] = "unresolved"
            elif invalid == "literal":
                assertion.update(object_mention=None, literal="invented value")
            elif invalid == "quote":
                assertion["quote"] = "Acme owns Béta."
            elif invalid == "empty_reference":
                assertion["object_mention"] = ""
            elif invalid == "empty_literal":
                assertion.update(object_mention=None, literal="")
            else:
                assertion["literal"] = "Béta"
            return result

    document = DocumentClient().parse(
        "🙂 Acme supplies Béta.Acme is in 日本.".encode(), media_type="text/plain"
    )
    with pytest.raises(ValidationFailure):
        await Extractor(Provider()).extract(document, context=context())


@pytest.mark.asyncio
async def test_open_windows_preserve_unicode_grounding_and_first_accepted_output_on_retry(tmp_path):
    from knowledge_docs.runtime.artifacts import LocalArtifactStore
    from knowledge_docs.runtime.extraction_cache import AcceptedExtractionOutputs
    from knowledge_docs.runtime.ledger import Ledger
    from knowledge_docs.runtime.security import Principal

    class Provider(GroundedProvider):
        fail = True
        revised = False

        async def complete_json(self, system, user, schema, *, context):
            text = json.loads(user)["blocks"][0]["text"]
            if text.startswith("y") and self.fail:
                raise ConnectionError("private diagnostic")
            if "Acme" not in text:
                return Completion(
                    content={"entities": [], "assertions": []},
                    model="resolved-model-revision",
                    usage={},
                )
            if self.revised:
                raise AssertionError("Previously accepted factual windows must not be recomputed")
            result = await super().complete_json(system, user, schema, context=context)
            for assertion in result.content["assertions"]:
                start = text.index(assertion["quote"])
                assertion.update(start=start, end=start + len(assertion["quote"]))
            return result

    ledger = Ledger(postgres_test_url(f"{tmp_path}/open.db"))
    artifacts = LocalArtifactStore(tmp_path / "objects")
    principal = Principal(tenant_id="t", actor_id="op", roles=["operator"])
    provider = Provider()
    document = DocumentClient().parse(
        ("🙂" * 80 + "Acme supplies Béta.Acme is in 日本." + "y" * 120).encode(),
        media_type="text/plain",
    )
    extractor = Extractor(
        provider,
        window_chars=128,
        window_bytes=512,
        overlap_chars=64,
        allow_partial_results=True,
        accepted_outputs=AcceptedExtractionOutputs(ledger, artifacts, principal),
    )
    partial = await extractor.extract(document, context=context())
    assert partial.state == "partial" and partial.complete is False
    assert [item.state for item in partial.window_manifest] == ["accepted", "accepted", "failed"]
    assert "private diagnostic" not in partial.model_dump_json()
    assert len(partial.assertions) == 2 and len(partial.entities) == 2
    assert len(partial.discovered_vocabulary) == 3
    assert partial.assertion_grounding[0].start == 80
    assert partial.assertion_grounding[1].start == 99
    assert all(
        document.blocks[0].text[item.start : item.end] == item.quote
        for item in [*partial.mentions, *partial.assertion_grounding]
    )
    provider.fail, provider.revised = False, True
    extractor.accepted_outputs = AcceptedExtractionOutputs(ledger, artifacts, principal)
    complete = await extractor.extract(document, None, context=context())
    assert complete.state == "complete" and complete.complete is True
    assert complete.entities == partial.entities and complete.assertions == partial.assertions
    assert complete.assertion_grounding == partial.assertion_grounding
    assert complete.discovered_vocabulary == partial.discovered_vocabulary
    assert complete.model == "resolved-model-revision"
    assert all(link.state == "unresolved" for link in complete.boundary_links)


@pytest.mark.asyncio
async def test_open_extraction_has_no_default_facts_and_rejects_ontology_class_selection():
    from knowledge_docs.errors import InputValidationError
    from knowledge_docs.ontology.models import ExtractionScope

    class Provider:
        capabilities = {"model": "fixture"}

        async def complete_json(self, system, user, schema, *, context):
            return Completion(content={"entities": [], "assertions": []}, model="fixture", usage={})

    document = DocumentClient().parse(b"No evidenced facts.", media_type="text/plain")
    extractor = Extractor(Provider())
    result = await extractor.extract(document, None, context=context())
    assert result.extraction_mode == "open" and result.state == "complete"
    assert (
        result.entities
        == result.mentions
        == result.assertions
        == result.discovered_vocabulary
        == []
    )
    with pytest.raises(InputValidationError):
        await extractor.extract(
            document,
            context=context(),
            scope=ExtractionScope(class_uris=["urn:knowledge-docs:open:class:company"]),
        )


@pytest.mark.asyncio
async def test_open_entities_without_relationships_remain_document_local():
    class Provider(GroundedProvider):
        async def complete_json(self, *args, **kwargs):
            result = await super().complete_json(*args, **kwargs)
            result.content["assertions"] = []
            return result

    first = DocumentClient().parse(
        "🙂 Acme supplies Béta.Acme is in 日本.".encode(), media_type="text/plain"
    )
    second = DocumentClient().parse(
        "🙂 Acme supplies Béta.Acme is in 日本. Another document.".encode(), media_type="text/plain"
    )
    extractor = Extractor(Provider())
    first_result = await extractor.extract(first, context=context())
    second_result = await extractor.extract(second, context=context())
    assert [item.label for item in first_result.entities] == ["Acme", "Béta"]
    assert first_result.assertions == []
    assert {item.kind for item in first_result.discovered_vocabulary} == {"class"}
    assert {item.id for item in first_result.entities}.isdisjoint(
        item.id for item in second_result.entities
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "limits,text",
    [({"max_input_codepoints": 8192}, "x" * 6000), ({"max_input_utf8_bytes": 32768}, "日" * 6000)],
)
async def test_open_native_input_budgets_include_schema_instructions_and_response_reservation(
    limits, text
):
    class Provider:
        capabilities = {"model": "fixture"}

        async def complete_json(self, *args, **kwargs):
            raise AssertionError("Over-budget source must never be disclosed to the provider")

    document = DocumentClient().parse(text.encode(), media_type="text/plain")
    result = await Extractor(Provider(), allow_partial_results=True, **limits).extract(
        document, context=context()
    )
    assert result.extraction_mode == "open" and result.state == "failed"
    assert result.window_manifest[0].error.code == "resource_limit"
    assert result.discovered_vocabulary == result.assertions == []
