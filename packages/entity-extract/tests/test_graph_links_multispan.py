from test_client import Provider


def test_publication_links_all_support_spans():
    from entity_extract import ExtractionClient
    from entity_extract.models import ClaimEvidence, EvidenceSpan

    from knowledge_docs.runtime.graph_links import chunk_graph_links

    text = "Alice works at Acme. More source."
    extracted = ExtractionClient({"strategy": "llm_joint"}, provider=Provider()).extract(text)
    assertion = extracted.assertions[0]
    block = extracted.document.blocks[0]
    second = EvidenceSpan(
        block_id=block.block_id,
        start=20,
        end=32,
        quote=text[20:32],
        evidence_refs=tuple(block.evidence_refs),
    )
    candidate = extracted.model_copy(
        update={
            "evidence": (
                ClaimEvidence(
                    assertion_id=assertion.id, spans=(*extracted.evidence[0].spans, second)
                ),
            )
        }
    ).as_candidate_set()
    # Construct chunks over the exact same canonical input, without reparsing.
    from types import SimpleNamespace

    from chunk_embed import ChunkingClient

    chunks = (
        ChunkingClient({"strategy": "fixed_character", "max_chars": 20, "target_chars": 20})
        .chunk(extracted.document)
        .chunk_set
    )
    result = SimpleNamespace(document=extracted.document, chunks=chunks)
    links = chunk_graph_links(
        result,
        candidates=[candidate],
        assertions=[assertion.model_copy(update={"state": "policy_approved"}).model_dump()],
        entity_ids=[e.id for e in extracted.entities],
    )
    assert all(assertion.id in link["assertion_ids"] for link in links.values())
