"""Search graph links require exact source spans, not evidence co-occurrence."""

from copy import deepcopy

import pytest

from knowledge_docs import DocumentClient
from knowledge_docs.contracts import SourceSpan
from knowledge_docs.errors import ResourceLimitError, ValidationFailure
from knowledge_docs.intelligence.extraction import AssertionGrounding, CandidateAssertionSet
from knowledge_docs.semantic import AssertionRecord, EntityRecord


def fixture():
    text = "😀Acme supplies X. Beta buys Y."
    result = DocumentClient().process(text.encode(), media_type="text/plain")
    block = result.document.blocks[0]
    boundary = text.index("Beta")
    template = result.chunks.chunks[0]
    chunks = [
        template.model_copy(
            update={
                "chunk_id": id,
                "spans": [SourceSpan(block_id=block.block_id, start=start, end=end)],
            }
        )
        for id, start, end in [("left", 0, boundary), ("right", boundary, len(text))]
    ]
    # A different block on the same page may share the very same evidence region.
    unrelated = block.model_copy(update={"block_id": "other-block", "text": text})
    chunks.append(
        template.model_copy(
            update={
                "chunk_id": "same-page",
                "spans": [SourceSpan(block_id=unrelated.block_id, start=0, end=len(text))],
            }
        )
    )
    result = result.model_copy(
        update={
            "document": result.document.model_copy(update={"blocks": [block, unrelated]}),
            "chunks": result.chunks.model_copy(update={"chunks": chunks}),
        }
    )
    assertions, groundings = [], []
    for id, start, end in [("a", 1, boundary - 1), ("b", boundary, len(text))]:
        assertions.append(
            AssertionRecord(
                id=id,
                subject_id="entity-" + id,
                predicate_uri="urn:relation",
                literal="X" if id == "a" else "Y",
                document_ids=[result.document.document_id],
                evidence_refs=block.evidence_refs,
                ontology_version="ontology-v1",
            )
        )
        groundings.append(
            AssertionGrounding(
                assertion_id=id,
                block_id=block.block_id,
                start=start,
                end=end,
                quote=text[start:end],
                evidence_refs=block.evidence_refs,
            )
        )
    candidate = CandidateAssertionSet(
        id="candidate",
        document_generation_id=result.document.generation_id,
        ontology_version_id="ontology-v1",
        entities=[EntityRecord(id="entity-" + id, label=id) for id in ["a", "b"]],
        mentions=[],
        assertions=assertions,
        model="fixture",
        usage={},
        assertion_grounding=groundings,
    )
    approved = [assertion.model_dump() | {"state": "human_verified"} for assertion in assertions]
    return result, candidate, approved


def links(result, candidate, assertions, **limits):
    from knowledge_docs.runtime.graph_links import chunk_graph_links

    return chunk_graph_links(
        result,
        candidates=[candidate],
        assertions=assertions,
        entity_ids=["entity-a", "entity-b"],
        **limits,
    )


def test_same_block_disjoint_quotes_and_shared_page_evidence_do_not_cross_link():
    result, candidate, approved = fixture()
    assert links(result, candidate, approved) == {
        "left": {"assertion_ids": ["a"], "entity_ids": ["entity-a"]},
        "right": {"assertion_ids": ["b"], "entity_ids": ["entity-b"]},
        "same-page": {"assertion_ids": [], "entity_ids": []},
    }


def test_literal_and_resource_assertions_link_only_their_existing_graph_endpoints():
    result, candidate, approved = fixture()
    assertions = [
        a.model_copy(update={"object_id": "entity-b", "literal": None})
        for a in candidate.assertions
    ]
    candidate = candidate.model_copy(update={"assertions": assertions})
    approved = [a.model_dump() | {"state": "policy_approved"} for a in assertions]
    assert links(result, candidate, approved)["left"]["entity_ids"] == ["entity-a", "entity-b"]


@pytest.mark.parametrize("state", ["candidate", "needs_review", "rejected", "retracted"])
def test_only_approved_pinned_graph_assertions_are_linked(state):
    result, candidate, approved = fixture()
    approved[0]["state"] = state
    assert links(result, candidate, approved)["left"] == {"assertion_ids": [], "entity_ids": []}


@pytest.mark.parametrize("corruption", ["missing", "quote", "generation", "endpoint", "content"])
def test_unprovable_published_relationship_fails_publication(corruption):
    result, candidate, approved = fixture()
    candidate = deepcopy(candidate)
    if corruption == "missing":
        candidate = candidate.model_copy(update={"assertion_grounding": []})
    elif corruption == "quote":
        candidate.assertion_grounding[0] = candidate.assertion_grounding[0].model_copy(
            update={"quote": "false quote"}
        )
    elif corruption == "generation":
        candidate = candidate.model_copy(update={"document_generation_id": "other-generation"})
    elif corruption == "endpoint":
        candidate.assertions[0] = candidate.assertions[0].model_copy(
            update={"subject_id": "dangling"}
        )
        approved[0]["subject_id"] = "dangling"
    else:
        approved[0]["predicate_uri"] = "urn:substituted"
    with pytest.raises(ValidationFailure):
        links(result, candidate, approved)


def test_overlap_is_half_open_and_covers_partially_intersecting_chunk_spans():
    result, candidate, approved = fixture()
    quote = candidate.assertion_grounding[0]
    result.chunks.chunks[0].spans[0] = (
        result.chunks.chunks[0].spans[0].model_copy(update={"end": quote.start})
    )
    assert links(result, candidate, approved)["left"]["assertion_ids"] == []
    result.chunks.chunks[0].spans[0] = (
        result.chunks.chunks[0].spans[0].model_copy(update={"end": quote.start + 1})
    )
    assert links(result, candidate, approved)["left"]["assertion_ids"] == ["a"]


def test_empty_ontology_projection_has_explicit_empty_graph_links():
    from knowledge_docs.runtime.graph_links import chunk_graph_links

    result, _, _ = fixture()
    assert all(
        value == {"assertion_ids": [], "entity_ids": []}
        for value in chunk_graph_links(result, candidates=[], assertions=[], entity_ids=[]).values()
    )


def test_link_budgets_fail_explicitly_instead_of_truncating():
    result, candidate, approved = fixture()
    with pytest.raises(ResourceLimitError):
        links(result, candidate, approved, max_assertions=1)
    result.chunks.chunks[0].spans[0] = (
        result.chunks.chunks[0]
        .spans[0]
        .model_copy(update={"end": len(result.document.blocks[0].text)})
    )
    with pytest.raises(ResourceLimitError):
        links(result, candidate, approved, max_links_per_chunk=1)


def test_parse_matched_reprocessing_generation_requires_explicit_frozen_admission():
    result, candidate, approved = fixture()
    candidate = candidate.model_copy(update={"document_generation_id": "processing-v2"})
    selected = links(result, candidate, approved, accepted_generation_ids=["processing-v2"])
    assert selected["left"]["assertion_ids"] == ["a"]
    candidate.assertion_grounding[0] = candidate.assertion_grounding[0].model_copy(
        update={"quote": "changed source"}
    )
    with pytest.raises(ValidationFailure, match="exact original-block"):
        links(result, candidate, approved, accepted_generation_ids=["processing-v2"])


def test_overlapping_chunk_source_spans_are_unioned_without_duplicate_graph_links():
    result, candidate, approved = fixture()
    span = result.chunks.chunks[0].spans[0]
    result.chunks.chunks[0].spans.extend([span, span.model_copy(update={"start": 1})])
    assert links(result, candidate, approved)["left"] == {
        "assertion_ids": ["a"],
        "entity_ids": ["entity-a"],
    }


def test_qualified_claim_links_preserve_source_meaning_and_reject_qualifier_drift():
    from knowledge_docs.semantic import AssertionQualifiers

    result, candidate, _ = fixture()
    claims = [
        a.model_copy(
            update={
                "schema_version": 2,
                "qualifiers": AssertionQualifiers(polarity="negative", modality="possible"),
            }
        )
        for a in candidate.assertions
    ]
    candidate = candidate.model_copy(update={"assertions": claims})
    approved = [a.model_dump() | {"state": "human_verified"} for a in claims]
    assert links(result, candidate, approved)["left"]["assertion_ids"] == ["a"]
    approved[0]["qualifiers"]["polarity"] = "positive"
    with pytest.raises(ValidationFailure, match="differs from its frozen extraction"):
        links(result, candidate, approved)
