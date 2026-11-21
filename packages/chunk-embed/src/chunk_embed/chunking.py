"""Structure-first chunking using only native character and UTF-8 byte sizing."""

import re
from collections.abc import Callable
from typing import Any

from .contracts import Chunk, ChunkOptions, ChunkSet, DocumentArtifact, ParentSection, SourceSpan
from .errors import EvidenceIntegrityError
from .identity import identifier

NATIVE_CHUNKER_REVISION = "native-v3"


def _segments(text: str, limit: int, byte_limit: int) -> list[tuple[int, int]]:
    """Partition exact character ranges; never drop whitespace or a Unicode code point."""
    segments = []
    start = 0
    while start < len(text):
        end = min(len(text), start + limit)
        while end > start and len(text[start:end].encode("utf-8")) > byte_limit:
            end -= 1
        if end == start:
            raise EvidenceIntegrityError("A Unicode character exceeds the configured byte budget")
        if end < len(text):
            midpoint = start + (end - start) // 2
            sentences = [m.end() + start for m in re.finditer(r"[.!?]\s+", text[start:end])]
            whitespace = [m.end() + start for m in re.finditer(r"\s+", text[start:end])]
            safe = [point for point in sentences if point > midpoint] or [
                point for point in whitespace if point > midpoint
            ]
            if safe:
                end = safe[-1]
        segments.append((start, end))
        start = end
    return segments


def chunk_document(
    document: DocumentArtifact,
    options: ChunkOptions,
    *,
    boundary_block_ids=frozenset(),
    range_planner: Callable[[str, int, int], list[tuple[int, int]]] | None = None,
    planner_identity: dict[str, Any] | None = None,
) -> ChunkSet:
    if (range_planner is None) != (planner_identity is None):
        raise EvidenceIntegrityError(
            "A source range planner requires its immutable provider identity"
        )
    gen = identifier("chunks", document.generation_id, options, NATIVE_CHUNKER_REVISION)
    if planner_identity is not None:
        gen = identifier(
            "chunks", document.generation_id, options, NATIVE_CHUNKER_REVISION, planner_identity
        )
    native_safety_cut_count = 0

    def planned_segments(text: str, limit: int, byte_limit: int) -> list[tuple[int, int]]:
        nonlocal native_safety_cut_count
        if range_planner is None:
            return _segments(text, limit, byte_limit)
        proposed = range_planner(text, limit, byte_limit)
        if not isinstance(proposed, list):
            raise EvidenceIntegrityError("Source range planner must return an explicit range list")
        after = 0
        checked = []
        for value in proposed:
            if (
                not isinstance(value, (tuple, list))
                or len(value) != 2
                or any(isinstance(part, bool) or not isinstance(part, int) for part in value)
            ):
                raise EvidenceIntegrityError("Source range planner offsets must be native integers")
            start, end = value
            if start != after or not start < end <= len(text):
                raise EvidenceIntegrityError("Source ranges must form an exact ordered partition")
            checked.append((start, end))
            after = end
        if after != len(text):
            raise EvidenceIntegrityError("Source range planner omitted original Unicode text")
        bounded = []
        for start, end in checked:
            source_text = text[start:end]
            if len(source_text) <= limit and len(source_text.encode("utf-8")) <= byte_limit:
                bounded.append((start, end))
                continue
            cuts = _segments(source_text, limit, byte_limit)
            native_safety_cut_count += len(cuts) - 1
            bounded.extend((start + a, start + b) for a, b in cuts)
        return bounded

    source_blocks = [
        b
        for b in sorted(document.blocks, key=lambda block: block.reading_order)
        if options.include_headers_footers or b.type not in ("header", "footer")
    ]
    lookup = {b.block_id: b for b in source_blocks}
    table_lookup = {t.block_id: t for t in document.tables}
    parents, chunks = [], []
    groups: list[list] = []
    for block in source_blocks:
        is_exception = bool(
            re.match(r"\s*(except|unless|provided that|however|subject to)\b", block.text, re.I)
        )
        if (
            groups
            and options.protect_clauses
            and is_exception
            and groups[-1][-1].section_path == block.section_path
            and groups[-1][-1].policy_refs == block.policy_refs
            and (
                not (options.respect_page_boundaries or options.strategy == "by_page")
                or groups[-1][-1].page_number == block.page_number
            )
        ):
            groups[-1].append(block)
        else:
            groups.append([block])
    if not groups:
        groups = [[b] for b in source_blocks]
    # Parents are split at policy and section boundaries, and kept once.
    parent_groups: list[list] = []
    for group in groups:
        if (
            parent_groups
            and group[0].block_id not in boundary_block_ids
            and parent_groups[-1][-1].section_path == group[0].section_path
            and parent_groups[-1][-1].policy_refs == group[0].policy_refs
            and (
                not (options.respect_page_boundaries or options.strategy == "by_page")
                or parent_groups[-1][-1].page_number == group[0].page_number
            )
            and sum(len(b.text) + 2 for b in parent_groups[-1] + group) <= options.parent_chars
        ):
            parent_groups[-1].extend(group)
        else:
            parent_groups.append(list(group))
    parent_for = {}
    for group in parent_groups:
        pid = identifier("parent", gen, [b.block_id for b in group])
        parents.append(
            ParentSection(
                parent_id=pid,
                text="\n\n".join(b.text for b in group),
                block_ids=[b.block_id for b in group],
                evidence_refs=list(dict.fromkeys(e for b in group for e in b.evidence_refs)),
                policy_refs=list(dict.fromkeys(p for b in group for p in b.policy_refs)),
            )
        )
        parent_for.update({b.block_id: pid for b in group})

    pending: list[SourceSpan] = []

    def prefix_for(block):
        path = block.section_path[:-1] if block.type == "heading" else block.section_path
        parts = [" / ".join(path)] if options.contextual_prefix and path else []
        table = table_lookup.get(block.block_id)
        if table:
            headers = [
                c.text for c in sorted(table.cells, key=lambda c: (c.row, c.column)) if c.is_header
            ]
            if headers:
                parts.append(" | ".join(headers))
            if table.units:
                parts.append(table.units)
        return "\n".join(parts)

    def limits(block):
        prefix = prefix_for(block)
        chars = options.max_chars - (len(prefix) + 2 if prefix else 0)
        size = options.max_bytes - (len(prefix.encode()) + 2 if prefix else 0)
        if chars < 1 or size < 4:
            raise EvidenceIntegrityError(
                "Deterministic contextual prefix exceeds native chunk budget"
            )
        return chars, size

    def render(spans):
        return "\n\n".join(lookup[s.block_id].text[s.start : s.end] for s in spans)

    def emit(spans, oversized=False):
        if not spans:
            return
        blocks = [lookup[s.block_id] for s in spans]
        value = render(spans)
        prefix = prefix_for(blocks[0])
        embedding_text = f"{prefix}\n\n{value}" if prefix else value
        chunks.append(
            Chunk(
                chunk_id=identifier("chunk", gen, [s.model_dump() for s in spans]),
                generation_id=gen,
                document_id=document.document_id,
                source_version_id=document.source.source_version_id,
                kind="table_slice" if any(b.type == "table" for b in blocks) else "passage",
                text=embedding_text,
                display_text=value,
                embedding_text=embedding_text,
                context_prefix=prefix,
                char_count=len(value),
                byte_count=len(value.encode("utf-8")),
                parent_id=parent_for[blocks[0].block_id],
                block_ids=list(dict.fromkeys(b.block_id for b in blocks)),
                evidence_refs=list(dict.fromkeys(e for b in blocks for e in b.evidence_refs)),
                section_path=blocks[0].section_path,
                spans=spans,
                policy_refs=list(dict.fromkeys(p for b in blocks for p in b.policy_refs)),
                annotations={
                    "oversized_atomic_group": oversized,
                    "source_text_only": True,
                    "chunker_revision": NATIVE_CHUNKER_REVISION,
                    "input_chars": len(embedding_text),
                    "input_bytes": len(embedding_text.encode()),
                    "cross_references": re.findall(
                        r"\b(?:section|page|clause)\s+\d+(?:\.\d+)*", value, re.I
                    ),
                },
            )
        )

    for group in groups:
        block = group[0]
        char_limit, byte_limit = limits(block)
        if options.strategy == "sliding_window":
            emit(pending)
            pending = []
            for part in group:
                start = 0
                while start < len(part.text):
                    a, b = _segments(
                        part.text[start:], min(options.target_chars, char_limit), byte_limit
                    )[0]
                    end = start + b
                    emit([SourceSpan(block_id=part.block_id, start=start, end=end)], True)
                    if end == len(part.text):
                        break
                    start = max(start + 1, end - options.overlap_chars)
            continue
        if len(group) == 1 and block.type == "table":
            emit(pending)
            pending = []
            first_chunk = len(chunks)
            offset, row_start = 0, 0
            for row in block.text.splitlines(keepends=True):
                end = offset + len(row)
                combined = block.text[row_start:end]
                if offset > row_start and (
                    offset - row_start >= options.target_chars
                    or len(combined) > char_limit
                    or len(combined.encode()) > byte_limit
                ):
                    emit([SourceSpan(block_id=block.block_id, start=row_start, end=offset)])
                    row_start = offset
                if len(row) > char_limit or len(row.encode()) > byte_limit:
                    for a, b in _segments(row, min(char_limit, options.target_chars), byte_limit):
                        emit(
                            [SourceSpan(block_id=block.block_id, start=offset + a, end=offset + b)],
                            True,
                        )
                        chunks[-1] = chunks[-1].model_copy(
                            update={
                                "annotations": {
                                    **chunks[-1].annotations,
                                    "diagnostics": ["table_row_split_by_hard_budget"],
                                }
                            }
                        )
                    row_start = end
                offset = end
            if row_start < offset:
                emit([SourceSpan(block_id=block.block_id, start=row_start, end=offset)])
            ids = [c.chunk_id for c in chunks[first_chunk:]]
            for index in range(first_chunk, len(chunks)):
                chunks[index] = chunks[index].model_copy(
                    update={"dependencies": [id for id in ids if id != chunks[index].chunk_id]}
                )
            continue
        if options.strategy == "fixed_character":
            emit(pending)
            pending = []
            for part in group:
                chars, size = limits(part)
                start = 0
                while start < len(part.text):
                    end = min(len(part.text), start + min(options.target_chars, chars))
                    while end > start and len(part.text[start:end].encode("utf-8")) > size:
                        end -= 1
                    if end == start:
                        raise EvidenceIntegrityError("A codepoint exceeds native byte budget")
                    emit([SourceSpan(block_id=part.block_id, start=start, end=end)])
                    start = end
            continue
        if range_planner is not None and len(group) == 1:
            # External libraries propose ranges only. Tables, protected clause
            # groups, headings, policy/page boundaries and evidence remain SDK-owned.
            emit(pending)
            pending = []
            for start, end in planned_segments(
                block.text, min(options.target_chars, char_limit), byte_limit
            ):
                emit([SourceSpan(block_id=block.block_id, start=start, end=end)])
            continue
        if len(group) == 1 and options.strategy in {"sentence", "sentence_window"}:
            emit(pending)
            pending = []
            for match in re.finditer(r".+?(?:[.!?](?:\s+|$)|$)", block.text, re.S):
                if match.end() == match.start():
                    continue
                for a, b in _segments(
                    match.group(), min(options.target_chars, char_limit), byte_limit
                ):
                    emit(
                        [
                            SourceSpan(
                                block_id=block.block_id,
                                start=match.start() + a,
                                end=match.start() + b,
                            )
                        ],
                        len(match.group()) > char_limit,
                    )
            continue
        spans = [SourceSpan(block_id=b.block_id, start=0, end=len(b.text)) for b in group]
        value = render(spans)
        same_parent = (
            not pending or parent_for[pending[0].block_id] == parent_for[spans[0].block_id]
        )
        combined = render(pending + spans)
        if pending and (
            not same_parent
            or len(render(pending)) >= options.target_chars
            or len(combined) > char_limit
            or len(combined.encode()) > byte_limit
            or options.strategy in ["sentence", "structural", "clause"]
        ):
            emit(pending)
            pending = []
        if (
            len(value)
            <= (
                min(char_limit, options.target_chars)
                if options.strategy in ["recursive", "parent_child"]
                else char_limit
            )
            and len(value.encode()) <= byte_limit
        ):
            pending.extend(spans)
            continue
        emit(pending)
        pending = []
        first_chunk = len(chunks)
        for block in group:
            char_limit, byte_limit = limits(block)
            limit = min(options.target_chars, char_limit)
            ranges = planned_segments(block.text, limit, byte_limit)
            if options.strategy in {"sentence", "sentence_window"}:
                sentence_ranges = [
                    (m.start(), m.end())
                    for m in re.finditer(r".+?(?:[.!?](?:\s+|$)|$)", block.text, re.S)
                    if m.end() > m.start()
                ]
                if sentence_ranges:
                    ranges = [
                        (a + x, a + y)
                        for a, b in sentence_ranges
                        for x, y in _segments(block.text[a:b], limit, byte_limit)
                    ]
            for start, end in ranges:
                emit([SourceSpan(block_id=block.block_id, start=start, end=end)], True)
        group_ids = [c.chunk_id for c in chunks[first_chunk:]]
        for index in range(first_chunk, len(chunks)):
            chunks[index] = chunks[index].model_copy(
                update={
                    "dependencies": [i for i in group_ids if i != chunks[index].chunk_id],
                    "annotations": {
                        **chunks[index].annotations,
                        **(
                            {"diagnostics": ["protected_clause_split_by_budget"]}
                            if len(group) > 1 and options.protect_clauses
                            else {}
                        ),
                    },
                }
            )
    emit(pending)
    # Associate source headings with the first following retrieval unit. The
    # sentence/window/topic splitter still controls body boundaries. This also
    # handles consecutive headings from parsers with flattened section paths.
    attached = []
    replacements: dict[str, str] = {}
    parent_replacements: dict[str, str] = {}
    parent_lookup = {parent.parent_id: parent for parent in parents}

    def resolved_parent(pid):
        while pid in parent_replacements:
            pid = parent_replacements[pid]
        return pid

    def diagnostic(chunk, code, dependencies=()):
        return chunk.model_copy(
            update={
                "annotations": {
                    **chunk.annotations,
                    "diagnostics": list(
                        dict.fromkeys(
                            [
                                *chunk.annotations.get("diagnostics", []),
                                code,
                            ]
                        )
                    ),
                },
                "dependencies": sorted(set(chunk.dependencies) | set(dependencies)),
            }
        )

    index = 0
    while index < len(chunks):
        if not all(lookup[span.block_id].type == "heading" for span in chunks[index].spans):
            attached.append(chunks[index])
            index += 1
            continue
        end = index
        while end < len(chunks) and all(
            lookup[span.block_id].type == "heading" for span in chunks[end].spans
        ):
            end += 1
        headings = chunks[index:end]
        if end == len(chunks):
            attached.extend(
                diagnostic(chunk, "heading_without_following_content") for chunk in headings
            )
            break
        following = chunks[end]
        spans = [span for heading in headings for span in heading.spans] + following.spans
        blocks = [lookup[span.block_id] for span in spans]
        same_policy = all(block.policy_refs == blocks[0].policy_refs for block in blocks)
        same_page = (
            not (options.respect_page_boundaries or options.strategy == "by_page")
            or len({block.page_number for block in blocks}) == 1
        )
        prefix = (
            following.context_prefix if following.kind == "table_slice" else prefix_for(blocks[0])
        )
        text = render(spans)
        embedding = f"{prefix}\n\n{text}" if prefix else text
        fits = len(embedding) <= options.max_chars and len(embedding.encode()) <= options.max_bytes
        if same_policy and same_page and fits:
            old_parent = resolved_parent(following.parent_id)
            block_ids = sorted(
                set(parent_lookup[old_parent].block_ids)
                | {span.block_id for heading in headings for span in heading.spans},
                key=lambda bid: lookup[bid].reading_order,
            )
            pid = identifier("parent", gen, block_ids)
            parent_lookup[pid] = ParentSection(
                parent_id=pid,
                text="\n\n".join(lookup[bid].text for bid in block_ids),
                block_ids=block_ids,
                evidence_refs=list(
                    dict.fromkeys(e for bid in block_ids for e in lookup[bid].evidence_refs)
                ),
                policy_refs=list(
                    dict.fromkeys(p for bid in block_ids for p in lookup[bid].policy_refs)
                ),
            )
            if old_parent != pid:
                parent_replacements[old_parent] = pid
            cid = identifier("chunk", gen, [span.model_dump() for span in spans])
            for old in [*headings, following]:
                replacements[old.chunk_id] = cid
            attached.append(
                following.model_copy(
                    update={
                        "chunk_id": cid,
                        "parent_id": pid,
                        "spans": spans,
                        "block_ids": list(dict.fromkeys(span.block_id for span in spans)),
                        "display_text": text,
                        "embedding_text": embedding,
                        "text": embedding,
                        "context_prefix": prefix,
                        "char_count": len(text),
                        "byte_count": len(text.encode()),
                        "evidence_refs": list(
                            dict.fromkeys(e for block in blocks for e in block.evidence_refs)
                        ),
                        "dependencies": list(
                            dict.fromkeys(
                                dep
                                for chunk in [*headings, following]
                                for dep in chunk.dependencies
                            )
                        ),
                        "annotations": {
                            **following.annotations,
                            "attached_heading_block_ids": list(
                                dict.fromkeys(
                                    span.block_id for heading in headings for span in heading.spans
                                )
                            ),
                            "input_chars": len(embedding),
                            "input_bytes": len(embedding.encode()),
                        },
                    }
                )
            )
            index = end + 1
        else:
            reason = (
                "heading_separated_by_policy"
                if not same_policy
                else "heading_separated_by_page"
                if not same_page
                else "heading_separated_by_budget"
            )
            attached.extend(
                diagnostic(chunk, reason, [following.chunk_id] if same_policy else [])
                for chunk in headings
            )
            if same_policy:
                chunks[end] = following.model_copy(
                    update={
                        "dependencies": sorted(
                            set(following.dependencies) | {chunk.chunk_id for chunk in headings}
                        )
                    }
                )
            index = end
    chunks = [
        chunk.model_copy(
            update={
                "parent_id": resolved_parent(chunk.parent_id),
                "dependencies": sorted(
                    {replacements.get(dep, dep) for dep in chunk.dependencies} - {chunk.chunk_id}
                ),
            }
        )
        for chunk in attached
    ]
    used_parents = set(chunk.parent_id for chunk in chunks)
    parents = sorted(
        (parent for pid, parent in parent_lookup.items() if pid in used_parents),
        key=lambda parent: min(lookup[bid].reading_order for bid in parent.block_ids),
    )
    if options.strategy == "table" and not table_lookup:
        chunks = [diagnostic(chunk, "table_structure_unavailable") for chunk in chunks]
    # Preserve exception associations even when hard page/size boundaries split
    # the retrieval representation. These links do not merge source evidence.
    if options.protect_clauses:
        chunk_for: dict[str, set[str]] = {}
        for chunk in chunks:
            for bid in chunk.block_ids:
                chunk_for.setdefault(bid, set()).add(chunk.chunk_id)
        links: dict[str, set[str]] = {}
        for previous, current in zip(source_blocks, source_blocks[1:], strict=False):
            if (
                previous.section_path == current.section_path
                and previous.policy_refs == current.policy_refs
                and re.match(
                    r"\s*(except|unless|provided that|however|subject to)\b", current.text, re.I
                )
            ):
                left_ids, right_ids = (
                    chunk_for.get(previous.block_id, set()),
                    chunk_for.get(current.block_id, set()),
                )
                for left in left_ids:
                    links.setdefault(left, set()).update(right_ids - {left})
                for right in right_ids:
                    links.setdefault(right, set()).update(left_ids - {right})
        chunks = [
            c.model_copy(
                update={"dependencies": sorted(set(c.dependencies) | links.get(c.chunk_id, set()))}
            )
            for c in chunks
        ]
    if planner_identity is not None:
        chunks = [
            chunk.model_copy(
                update={
                    "annotations": {
                        **chunk.annotations,
                        "range_planner": planner_identity,
                        "native_safety_cut_count": native_safety_cut_count,
                        "planner_scope": "source blocks; SDK protects tables and clause groups",
                    }
                }
            )
            for chunk in chunks
        ]
    return ChunkSet(
        generation_id=gen,
        document_generation_id=document.generation_id,
        options=options,
        chunks=chunks,
        parents=parents,
        covered_block_ids=[b.block_id for b in source_blocks],
        excluded_block_ids=[b.block_id for b in document.blocks if b not in source_blocks],
    )
