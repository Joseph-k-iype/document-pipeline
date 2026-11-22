"""Accepted SDK outcomes retain evidence through runtime artifact reloads."""

from entity_extract import ExtractionClient
from entity_extract.models import EvidenceSpan
from test_client import Provider


def test_candidate_projection_preserves_mention_support_and_assessments():
    result = ExtractionClient({"strategy": "llm_staged"}, provider=Provider()).extract(
        "Alice works at Acme. Alice."
    )
    mention = result.mentions[0]
    repeated = EvidenceSpan(
        block_id=mention.evidence[0].block_id,
        start=20,
        end=25,
        quote="Alice",
        evidence_refs=mention.evidence[0].evidence_refs,
    )
    result = result.model_copy(
        update={
            "mentions": (
                mention.model_copy(update={"evidence": (*mention.evidence, repeated)}),
                *result.mentions[1:],
            ),
            "ontology_contexts": ({"scope_digest": "pinned-scope"},),
        }
    )
    candidate = result.as_candidate_set()
    projected = candidate.mentions[0]
    assert projected.entity_id == mention.entity_id
    assert [(s.start, s.end) for s in projected.supporting_spans] == [(0, 5), (20, 25)]
    assert candidate.relation_assessments[0].entailment == "supported"
    assert candidate.ontology_contexts == [{"scope_digest": "pinned-scope"}]
    assert [(w.window_id, w.state) for w in candidate.window_manifest] == [
        (result.coverage[0].window_id, "accepted")
    ]


def test_legacy_mentions_keep_their_original_serialized_shape():
    from entity_extract.intelligence.extraction import Mention

    original = {
        "mention_id": "m",
        "label": "Alice",
        "class_uri": "urn:Person",
        "block_id": "b",
        "start": 0,
        "end": 5,
        "quote": "Alice",
    }
    assert Mention.model_validate(original).model_dump() == original


def test_legacy_provider_mention_schema_does_not_request_host_entity_links():
    from entity_extract.intelligence.extraction import ModelExtraction

    properties = ModelExtraction.model_json_schema()["$defs"]["Mention"]["properties"]
    assert "entity_id" not in properties
    assert "supporting_spans" not in properties
