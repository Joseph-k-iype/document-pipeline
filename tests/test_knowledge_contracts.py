import pytest
from pydantic import ValidationError


def test_supported_assessment_requires_all_checks_and_exact_support():
    from knowledge_docs.knowledge import VerificationAssessment

    with pytest.raises(ValidationError):
        VerificationAssessment(
            id="v",
            assertion_id="a",
            document_generation_id="g",
            candidate_digest="d",
            status="supported",
            checks={"entailment": "supported"},
            model="test",
        )


def test_memory_is_explicit_private_until_deleted():
    from knowledge_docs.knowledge import MemorySaveRequest

    with pytest.raises(ValidationError):
        MemorySaveRequest(content="Remember this", idempotency_key="save-1")
    request = MemorySaveRequest(content="Use EUR", idempotency_key="save-1", explicit_capture=True)
    assert request.audience == []
    assert request.origin == "user_statement"
    assert request.expires_at is None


def test_context_has_native_budgets_and_memory_opt_in():
    from knowledge_docs.knowledge import ContextRequest

    request = ContextRequest(query="What happened?")
    assert request.include_memory is False
    assert request.max_codepoints == 24000
    assert request.max_utf8_bytes == 96000
    with pytest.raises(ValidationError):
        ContextRequest(query="x", max_hops=99)
    with pytest.raises(ValidationError):
        ContextRequest(query="x", class_uris=["urn:Class"])


def test_evidence_span_cannot_change_quote_length():
    from knowledge_docs.knowledge import SourceSpan

    with pytest.raises(ValidationError):
        SourceSpan(document_id="d", generation_id="g", block_id="b", start=0, end=3, quote="界")


def test_resolution_preserves_distinct_original_identities():
    from knowledge_docs.knowledge import ResolutionDecision

    with pytest.raises(ValidationError):
        ResolutionDecision(id="r", entity_ids=["a", "a"], canonical_entity_id="a", rationale="same")


def test_memory_saved_answer_requires_original_support():
    from knowledge_docs.knowledge import MemorySaveRequest

    with pytest.raises(ValidationError):
        MemorySaveRequest(
            content="An AI answer",
            origin="derived_answer",
            explicit_capture=True,
            idempotency_key="a",
        )
