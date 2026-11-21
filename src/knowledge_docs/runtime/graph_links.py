"""Exact, bounded links from frozen chunks to a pinned graph's approved assertions.

Tenant plus corpus identifies the knowledge product; release_id identifies its
immutable version. The runtime supplies these identities with the returned links.
Evidence regions can cover a whole page and never establish a chunk association.
All offsets here are original-block Python Unicode offsets, not UTF-8 bytes.
"""

from collections import defaultdict
from collections.abc import Iterable

from pydantic import ValidationError

from ..contracts import ProcessingResult
from ..errors import ResourceLimitError, ValidationFailure
from ..intelligence.extraction import AssertionGrounding, CandidateAssertionSet
from ..semantic import AssertionRecord

_APPROVED = {"policy_approved", "human_verified"}


def chunk_graph_links(
    result: ProcessingResult,
    *,
    candidates: Iterable[CandidateAssertionSet],
    assertions: Iterable[dict],
    entity_ids: Iterable[str],
    accepted_generation_ids: Iterable[str] = (),
    max_assertions: int = 2_000_000,
    max_links_per_chunk: int = 10_000,
    max_total_links: int = 2_000_000,
    max_source_spans: int = 2_000_000,
    max_grounding_spans: int = 2_000_000,
) -> dict[str, dict[str, list[str]]]:
    """Prove exact source overlap without consulting a mutable graph or provider.

    The caller must read assertions and entities from the pinned release graph.
    Additional accepted generations must come from frozen, parse-matched lineage;
    they allow re-extraction of the same parse without relaxing quote validation.
    Missing historical grounding or dangling endpoints fails publication explicitly.
    Review states come exclusively from the supplied graph, never the candidate.
    """
    if (
        min(
            max_assertions,
            max_links_per_chunk,
            max_total_links,
            max_source_spans,
            max_grounding_spans,
        )
        <= 0
    ):
        raise ValueError("Graph link budgets must be positive")
    blocks = {block.block_id: block for block in result.document.blocks}
    if len(blocks) != len(result.document.blocks):
        raise ValidationFailure("Graph links require unique original source blocks")
    allowed_generations = {result.document.generation_id, *accepted_generation_ids}
    endpoints = set()
    for scanned_entities, entity_id in enumerate(entity_ids, 1):
        if scanned_entities > max_assertions * 2:
            raise ResourceLimitError("Graph link endpoints exceed their explicit corpus budget")
        if not isinstance(entity_id, str) or not entity_id:
            raise ValidationFailure("Graph links require nonempty graph entity identities")
        endpoints.add(entity_id)
    published = {}
    scanned = 0
    for value in assertions:
        scanned += 1
        if scanned > max_assertions:
            raise ResourceLimitError("Graph links exceed their explicit assertion budget")
        if not isinstance(value, dict):
            raise ValidationFailure("Graph links require pinned assertion source objects")
        try:
            assertion = AssertionRecord.model_validate(
                {key: value[key] for key in AssertionRecord.model_fields if key in value}
            )
        except ValidationError as exc:
            raise ValidationFailure("Graph links require valid pinned graph assertions") from exc
        if assertion.state not in _APPROVED:
            continue
        if result.document.document_id not in assertion.document_ids:
            continue
        if assertion.id in published:
            raise ValidationFailure("Graph links require unique published assertion identities")
        if not {assertion.subject_id, assertion.object_id} - {None} <= endpoints:
            raise ValidationFailure("Published graph assertion has an unresolved entity endpoint")
        published[assertion.id] = assertion

    # Store only grounding relevant to this document's published assertions.
    grounding: dict[str, list[AssertionGrounding]] = {}
    candidate_count, candidate_assertion_count, grounding_count = 0, 0, 0
    for candidate in candidates:
        candidate_count += 1
        if candidate_count > max_assertions:
            raise ResourceLimitError("Graph link candidates exceed their explicit corpus budget")
        candidate_assertion_count += len(candidate.assertions)
        grounding_count += len(candidate.assertion_grounding)
        if candidate_assertion_count > max_assertions or grounding_count > max_grounding_spans:
            raise ResourceLimitError("Graph link extraction exceeds its explicit assertion budget")
        candidate_assertions = {assertion.id: assertion for assertion in candidate.assertions}
        if len(candidate_assertions) != len(candidate.assertions):
            raise ValidationFailure("Graph links require unique candidate assertion identities")
        relevant = published.keys() & candidate_assertions.keys()
        if not relevant:
            continue
        if candidate.document_generation_id not in allowed_generations:
            raise ValidationFailure(
                "Published assertion grounding belongs to an unpinned generation"
            )
        if not candidate.complete:
            raise ValidationFailure("Published assertion grounding requires a complete candidate")
        for assertion_id in relevant:
            frozen = candidate_assertions[assertion_id].model_dump(exclude={"state"})
            actual = published[assertion_id].model_dump(exclude={"state"})
            if frozen != actual:
                raise ValidationFailure("Published assertion differs from its frozen extraction")
        for span in candidate.assertion_grounding:
            if span.assertion_id not in relevant:
                continue
            block = blocks.get(span.block_id)
            assertion = published[span.assertion_id]
            if (
                block is None
                or not 0 <= span.start < span.end <= len(block.text)
                or block.text[span.start : span.end] != span.quote
                or not span.evidence_refs
                or not set(span.evidence_refs) <= set(block.evidence_refs)
                or not set(span.evidence_refs) <= set(assertion.evidence_refs)
            ):
                raise ValidationFailure("Published assertion lacks exact original-block grounding")
            spans = grounding.setdefault(span.assertion_id, [])
            if span not in spans:
                spans.append(span)
    if published.keys() - grounding.keys():
        raise ValidationFailure("Published assertion is missing frozen exact source grounding")

    # Sweep half-open intervals. End events run before starts at the same offset;
    # work is proportional to source spans and real overlaps, not their cross product.
    events: defaultdict[str, list[tuple[int, int, str, str]]] = defaultdict(list)
    chunk_links: dict[str, set[str]] = {}
    span_count = 0
    for chunk_count, chunk in enumerate(result.chunks.chunks, 1):
        if chunk_count > max_source_spans:
            raise ResourceLimitError("Graph links exceed their explicit chunk budget")
        if not chunk.chunk_id or chunk.chunk_id in chunk_links:
            raise ValidationFailure("Graph links require unique nonempty chunk identities")
        if chunk.document_id != result.document.document_id:
            raise ValidationFailure("Graph link chunk belongs to a different source document")
        chunk_links[chunk.chunk_id] = set()
        intervals: defaultdict[str, list[tuple[int, int]]] = defaultdict(list)
        for source_span in chunk.spans:
            span_count += 1
            if span_count > max_source_spans:
                raise ResourceLimitError("Graph links exceed their explicit source span budget")
            block = blocks.get(source_span.block_id)
            if block is None or not 0 <= source_span.start <= source_span.end <= len(block.text):
                raise ValidationFailure("Chunk graph links require valid original-block spans")
            if source_span.start < source_span.end:
                intervals[source_span.block_id].append((source_span.start, source_span.end))
        for block_id, ranges in intervals.items():
            merged: list[tuple[int, int]] = []
            for start, end in sorted(ranges):
                if merged and start <= merged[-1][1]:
                    merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
                else:
                    merged.append((start, end))
            for start, end in merged:
                events[block_id].extend(
                    [(start, 1, "chunk", chunk.chunk_id), (end, 0, "chunk", chunk.chunk_id)]
                )
    for assertion_id, spans in grounding.items():
        by_block: defaultdict[str, list[tuple[int, int]]] = defaultdict(list)
        for span in spans:
            by_block[span.block_id].append((span.start, span.end))
        for block_id, ranges in by_block.items():
            merged = []
            for start, end in sorted(ranges):
                if merged and start <= merged[-1][1]:
                    merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
                else:
                    merged.append((start, end))
            for start, end in merged:
                events[block_id].extend(
                    [(start, 1, "assertion", assertion_id), (end, 0, "assertion", assertion_id)]
                )
    total_links = 0

    def link(chunk_id, assertion_id):
        nonlocal total_links
        selected = chunk_links[chunk_id]
        if assertion_id in selected:
            return
        if len(selected) >= max_links_per_chunk or total_links >= max_total_links:
            raise ResourceLimitError("Graph links exceed their explicit association budget")
        selected.add(assertion_id)
        total_links += 1

    for block_events in events.values():
        active_chunks: set[str] = set()
        active_assertions: set[str] = set()
        for _, starts, kind, id in sorted(block_events):
            active = active_chunks if kind == "chunk" else active_assertions
            if not starts:
                active.remove(id)
            else:
                if kind == "chunk":
                    for assertion_id in active_assertions:
                        link(id, assertion_id)
                else:
                    for chunk_id in active_chunks:
                        link(chunk_id, id)
                active.add(id)
    return {
        chunk_id: {
            "assertion_ids": sorted(ids),
            "entity_ids": sorted(
                {
                    endpoint
                    for id in ids
                    for endpoint in (published[id].subject_id, published[id].object_id)
                    if endpoint is not None
                }
            ),
        }
        for chunk_id, ids in chunk_links.items()
    }
