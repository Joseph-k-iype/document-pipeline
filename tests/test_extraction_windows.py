"""Native window plans, partial recovery and independent relation assessment."""

import json

import pytest
from postgres_test_support import postgres_test_url

from knowledge_docs import DocumentClient
from knowledge_docs.contracts import ProcessingContext
from knowledge_docs.intelligence.extraction import Extractor
from knowledge_docs.intelligence.openrouter import Completion
from knowledge_docs.ontology import OntologyManager


def bundle():
    return OntologyManager().import_bundle(
        "<urn:Company> a <http://www.w3.org/2002/07/owl#Class> . <urn:supplies> a <http://www.w3.org/1999/02/22-rdf-syntax-ns#Property> ."
    )


def context():
    return ProcessingContext(tenant_id="t", workspace_id="w", source_policy_ref="p")


class EmptyProvider:
    capabilities = {"model": "fixture"}

    async def complete_json(self, system, user, schema, *, context):
        return Completion(content={"entities": [], "assertions": []}, model="fixture", usage={})


def test_window_plan_is_deterministic_byte_bounded_and_preserves_multilingual_coverage():
    doc = DocumentClient().parse(("é🙂日本語" * 120).encode(), media_type="text/plain")
    extractor = Extractor(EmptyProvider(), window_chars=128, window_bytes=200, overlap_chars=24)
    first = extractor.plan_windows(doc)
    assert first == extractor.plan_windows(doc) and len(first) > 3
    visited = set()
    previous = None
    for window in first:
        assert window.source_codepoints <= 128 and window.source_utf8_bytes <= 200
        texts = []
        for span in window.block_spans:
            text = doc.blocks[0].text[span.start : span.end]
            assert text
            texts.append(text)
            visited.update(range(span.start, span.end))
            if previous:
                assert 0 <= previous.end - span.start <= 24
            previous = span
        assert window.source_codepoints == sum(map(len, texts))
        assert window.source_utf8_bytes == sum(len(text.encode()) for text in texts)
    assert visited == set(range(len(doc.blocks[0].text)))


@pytest.mark.asyncio
async def test_failed_window_returns_full_partial_manifest_and_retry_reuses_accepted_windows(
    tmp_path,
):
    class Provider(EmptyProvider):
        fail = True
        calls = []

        async def complete_json(self, system, user, schema, *, context):
            text = json.loads(user)["blocks"][0]["text"]
            self.calls.append(text)
            if "B" in text and self.fail:
                raise ConnectionError("private source or secret diagnostic must never escape")
            return await super().complete_json(system, user, schema, context=context)

    from knowledge_docs.runtime.artifacts import LocalArtifactStore
    from knowledge_docs.runtime.extraction_cache import AcceptedExtractionOutputs
    from knowledge_docs.runtime.ledger import Ledger
    from knowledge_docs.runtime.security import Principal

    ledger = Ledger(postgres_test_url(f"{tmp_path}/windows.db"))
    artifacts = LocalArtifactStore(tmp_path / "objects")
    actor = Principal(tenant_id="t", actor_id="op", roles=["operator"])

    doc = DocumentClient().parse(
        ("A" * 128 + "B" * 128 + "C" * 128).encode(), media_type="text/plain"
    )
    provider = Provider()
    extractor = Extractor(
        provider,
        window_chars=128,
        concurrency=1,
        allow_partial_results=True,
        accepted_outputs=AcceptedExtractionOutputs(ledger, artifacts, actor),
    )
    partial = await extractor.extract(doc, bundle(), context=context())
    assert partial.state == "partial" and partial.complete is False
    assert [item.state for item in partial.window_manifest] == ["accepted", "failed", "accepted"]
    assert "secret diagnostic" not in partial.model_dump_json()
    assert len(partial.window_manifest) == len(extractor.plan_windows(doc))
    assert len(ledger.list("extraction_window", tenant="t")) == 2
    provider.fail = False
    extractor.accepted_outputs = AcceptedExtractionOutputs(ledger, artifacts, actor)
    complete = await extractor.extract(doc, bundle(), context=context())
    assert complete.state == "complete" and complete.complete is True
    assert len(provider.calls) == 4 and provider.calls[-1] == "B" * 128
    assert all(item.state == "accepted" for item in complete.window_manifest)
    assert len(ledger.list("extraction_window", tenant="t")) == 3


@pytest.mark.asyncio
async def test_overlap_deduplicates_grounded_assertions_and_never_certifies_entailment():
    class Provider(EmptyProvider):
        async def complete_json(self, system, user, schema, *, context):
            block = json.loads(user)["blocks"][0]
            quote = "Acme does not supply Widget."
            start = block["text"].find(quote)
            if start < 0:
                return await super().complete_json(system, user, schema, context=context)
            return Completion(
                content={
                    "entities": [
                        {
                            "mention_id": "a",
                            "label": "Acme",
                            "class_uri": "urn:Company",
                            "block_id": block["block_id"],
                            "start": start,
                            "end": start + 4,
                            "quote": "Acme",
                        }
                    ],
                    "assertions": [
                        {
                            "subject_mention": "a",
                            "predicate_uri": "urn:supplies",
                            "object_mention": None,
                            "literal": "Widget",
                            "block_id": block["block_id"],
                            "start": start,
                            "end": start + len(quote),
                            "quote": quote,
                        }
                    ],
                },
                model="fixture",
                usage={},
            )

    # Both overlapping windows see precisely the same grounded statement.
    doc = DocumentClient().parse(
        ("x" * 80 + "Acme does not supply Widget." + "y" * 100).encode(), media_type="text/plain"
    )
    result = await Extractor(Provider(), window_chars=128, overlap_chars=64).extract(
        doc, bundle(), context=context()
    )
    assert len(result.mentions) == len(result.entities) == len(result.assertions) == 1
    assert len(result.assertion_grounding) == 1
    assessment = result.relation_assessments[0]
    assert assessment.assertion_id == result.assertions[0].id
    assert assessment.quote_location == "exact_quote_located"
    assert assessment.entailment == assessment.negation == "unassessed"
    assert assessment.status == "needs_review" and result.assertions[0].state == "candidate"
    assert result.boundary_links and all(
        link.state == "unresolved" for link in result.boundary_links
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "limits,text",
    [({"max_input_codepoints": 8192}, "x" * 6000), ({"max_input_utf8_bytes": 32768}, "日" * 6000)],
)
async def test_prefix_schema_context_and_response_reservation_are_bounded_before_provider(
    limits, text
):
    class Provider(EmptyProvider):
        calls = 0

        async def complete_json(self, *args, **kwargs):
            self.calls += 1
            return await super().complete_json(*args, **kwargs)

    document = DocumentClient().parse(text.encode(), media_type="text/plain")
    provider = Provider()
    result = await Extractor(provider, allow_partial_results=True, **limits).extract(
        document, bundle(), context=context()
    )
    assert provider.calls == 0
    assert result.state == "failed" and result.complete is False
    assert (
        len(result.window_manifest) == 1
        and result.window_manifest[0].error.code == "resource_limit"
    )


@pytest.mark.asyncio
async def test_partial_mode_does_not_convert_policy_or_ownership_loss_into_candidates():
    from knowledge_docs.errors import ConflictError, SecurityPolicyError

    document = DocumentClient().parse(b"x" * 256, media_type="text/plain")
    for failure in [SecurityPolicyError("revoked"), ConflictError("lost lease")]:

        class Provider(EmptyProvider):
            async def complete_json(self, *args, failure=failure, **kwargs):
                raise failure

        with pytest.raises(type(failure)):
            await Extractor(Provider(), window_chars=128, allow_partial_results=True).extract(
                document, bundle(), context=context()
            )


def test_candidate_completion_state_cannot_claim_failed_manifest_is_complete():
    from pydantic import ValidationError

    from knowledge_docs.intelligence.extraction import CandidateAssertionSet

    with pytest.raises(ValidationError):
        CandidateAssertionSet(
            id="bad",
            document_generation_id="g",
            ontology_version_id="o",
            entities=[],
            mentions=[],
            assertions=[],
            model="fixture",
            usage={},
            state="partial",
            complete=True,
        )
