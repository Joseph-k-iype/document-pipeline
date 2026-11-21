import pytest

from knowledge_docs import DocumentClient
from knowledge_docs.contracts import ProcessingContext
from knowledge_docs.knowledge import CHECKS, SourceSpan, VerificationRequest
from knowledge_docs.semantic import AssertionRecord


class Provider:
    capabilities = {"model": "test-model"}

    def __init__(self, quote):
        self.quote, self.calls = quote, 0

    async def complete_json(self, system, user, schema, *, context):
        from knowledge_docs.intelligence.openrouter import Completion

        self.calls += 1
        from knowledge_docs.intelligence.openrouter import strict_response_schema

        wire = strict_response_schema(schema)
        assert set(wire["properties"]["checks"]["properties"]) == set(CHECKS)
        return Completion(
            model="test-model",
            content={
                "checks": {key: "supported" for key in CHECKS},
                "evidence": [self.quote],
                "rationale": "source supports claim",
            },
        )


@pytest.mark.asyncio
async def test_verifier_rejects_fabricated_support_even_when_model_says_supported():
    from knowledge_docs.intelligence.verification import SourceVerifier

    doc = DocumentClient().parse(b"Acme may acquire Beta.", media_type="text/plain")
    block = doc.blocks[0]
    source = SourceSpan(
        document_id=doc.document_id,
        generation_id=doc.generation_id,
        block_id=block.block_id,
        start=0,
        end=len(block.text),
        quote=block.text,
    )
    provider = Provider({"block_id": block.block_id, "start": 0, "end": 5, "quote": "false"})
    assertion = AssertionRecord(
        id="a",
        subject_id="acme",
        predicate_uri="urn:acquire",
        object_id="beta",
        document_ids=[doc.document_id],
        evidence_refs=["e"],
    )
    context = ProcessingContext(tenant_id="t", workspace_id="w", source_policy_ref="p")
    assessment = await SourceVerifier(provider).assess(
        assertion,
        document=doc,
        evidence=[source],
        candidate_digest="d",
        context=context,
        options=VerificationRequest(candidate_id="c", recover_context=False),
    )
    assert assessment.status == "insufficient"
    assert assessment.evidence == []
    assert provider.calls == 1


def test_conflict_detector_preserves_claims_and_flags_only_qualified_disagreement():
    from knowledge_docs.intelligence.verification import detect_conflicts
    from knowledge_docs.semantic import AssertionQualifiers

    base = dict(
        subject_id="a",
        object_id="b",
        predicate_uri="urn:owns",
        document_ids=["d"],
        evidence_refs=["e"],
        schema_version=2,
    )
    yes = AssertionRecord(
        id="yes", qualifiers=AssertionQualifiers(polarity="positive", modality="asserted"), **base
    )
    no = AssertionRecord(
        id="no", qualifiers=AssertionQualifiers(polarity="negative", modality="asserted"), **base
    )
    conflicts = detect_conflicts([yes, no])
    assert conflicts[0].assertion_ids == ["no", "yes"]
    assert yes.state == no.state == "candidate"
