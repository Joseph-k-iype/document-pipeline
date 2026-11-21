"""Native sentence units and provider embeddings; no local tokenizer."""

import math
import re

from .chunking import _segments, chunk_document
from .conformance import validate_chunk_set
from .contracts import Chunk, ContentBlock, SourceSpan
from .identity import digest, identifier


class SemanticChunker:
    def __init__(self, provider, *, batch_size=8, unit_chars=2500):
        self.provider = provider
        self.batch_size, self.unit_chars = batch_size, unit_chars
        self.provenance_bundles = []

    async def chunk(self, document, options, *, context, policy=None, sink=None, provenance=None):
        units: list[ContentBlock] = []
        mapping = {}
        for block in sorted(document.blocks, key=lambda item: item.reading_order):
            if block.type in ["heading", "table", "header", "footer"]:
                units.append(block.model_copy(update={"reading_order": len(units)}))
                mapping[block.block_id] = (block.block_id, 0)
                continue
            for sentence in re.finditer(r".+?(?:[.!?](?:\s+|$)|$)", block.text, re.S):
                if sentence.end() == sentence.start():
                    continue
                for a, b in _segments(sentence.group(), self.unit_chars, self.unit_chars * 4):
                    start, end = sentence.start() + a, sentence.start() + b
                    id = identifier("semantic_unit", block.block_id, start, end)
                    units.append(
                        block.model_copy(
                            update={
                                "block_id": id,
                                "text": block.text[start:end],
                                "raw_text": block.text[start:end],
                                "reading_order": len(units),
                            }
                        )
                    )
                    mapping[id] = (block.block_id, start)
        candidates = [u for u in units if u.type not in ["heading", "header", "footer"]]
        vectors = []
        usage = []
        model = ""
        for start in range(0, len(candidates), self.batch_size):
            batch = candidates[start : start + self.batch_size]
            method = getattr(self.provider, "aembed_documents", self.provider.embed_documents)
            call_context = context
            kwargs = {}
            if hasattr(self.provider, "aembed_documents"):
                from .client import child_context
                from .embeddings import EmbeddingInput

                call_context = child_context(context)
                kwargs = {"policy": policy, "sink": sink}
            elif policy is not None:
                from .errors import CapabilityUnavailableError

                raise CapabilityUnavailableError(
                    "Semantic policy enforcement requires an SDK embedding client"
                )
            values: list = [u.text for u in batch]
            if hasattr(self.provider, "aembed_documents"):
                values = [
                    EmbeddingInput(
                        text=u.text,
                        input_id=u.block_id,
                        source_version_id=document.source.source_version_id,
                        spans=(
                            {
                                "block_id": mapping[u.block_id][0],
                                "start": mapping[u.block_id][1],
                                "end": mapping[u.block_id][1] + len(u.text),
                            },
                        ),
                        refs=tuple(u.evidence_refs),
                        provenance=provenance,
                    )
                    for u in batch
                ]
            try:
                result = await method(values, context=call_context, **kwargs)
            except BaseException as exc:
                failed_provenance = getattr(exc, "provenance", None)
                if failed_provenance is not None:
                    self.provenance_bundles.append(failed_provenance)
                raise
            if getattr(result, "provenance", None) is not None:
                self.provenance_bundles.append(result.provenance)
            vectors.extend(result.vectors)
            usage.append(result.usage)
            model = result.model
        boundaries = set()
        scores = {}
        for i in range(1, len(candidates)):
            left, right = vectors[i - 1], vectors[i]
            norm = math.sqrt(sum(v * v for v in left)) * math.sqrt(sum(v * v for v in right))
            score = sum(a * b for a, b in zip(left, right, strict=True)) / norm if norm else 0.0
            scores[candidates[i].block_id] = score
            if score < options.semantic_threshold:
                boundaries.add(candidates[i].block_id)
        generation = identifier(
            "semantic_view", document.generation_id, options, model, digest(vectors)
        )
        view = document.model_copy(update={"generation_id": generation, "blocks": units})
        # Exact table artifacts retain their original block IDs; synthetic units
        # are only a grouping view and never replace the neutral parse artifact.
        grouped = chunk_document(view, options, boundary_block_ids=boundaries)
        chunks: list[Chunk] = []
        for chunk in grouped.chunks:
            spans = [
                SourceSpan(
                    block_id=mapping[s.block_id][0],
                    start=mapping[s.block_id][1] + s.start,
                    end=mapping[s.block_id][1] + s.end,
                )
                for s in chunk.spans
            ]
            # Re-render from original spans. Core's inter-element separators are
            # presentation text, never source quote characters.
            lookup = {b.block_id: b for b in document.blocks}
            text = "\n\n".join(lookup[s.block_id].text[s.start : s.end] for s in spans)
            prefix = chunk.context_prefix
            embedding = f"{prefix}\n\n{text}" if prefix else text
            chunks.append(
                chunk.model_copy(
                    update={
                        "spans": spans,
                        "block_ids": list(dict.fromkeys(s.block_id for s in spans)),
                        "display_text": text,
                        "embedding_text": embedding,
                        "text": embedding,
                        "char_count": len(text),
                        "byte_count": len(text.encode("utf-8")),
                        "annotations": {
                            **chunk.annotations,
                            "semantic_model": model,
                            "semantic_boundary_score": scores.get(chunk.spans[0].block_id),
                            "embedding_representation": "native sentence units; long table representation sampled",
                            "usage": usage if not chunks else [],
                        },
                    }
                )
            )
        # A semantic boundary can bisect a source block. Parents still expose
        # whole canonical blocks so retrieval expansion remains source-exact.
        lookup = {block.block_id: block for block in document.blocks}
        parents = []
        for parent in grouped.parents:
            block_ids = list(dict.fromkeys(mapping[id][0] for id in parent.block_ids))
            parents.append(
                parent.model_copy(
                    update={
                        "block_ids": block_ids,
                        "text": "\n\n".join(lookup[id].text for id in block_ids),
                        "evidence_refs": list(
                            dict.fromkeys(e for id in block_ids for e in lookup[id].evidence_refs)
                        ),
                        "policy_refs": list(
                            dict.fromkeys(p for id in block_ids for p in lookup[id].policy_refs)
                        ),
                    }
                )
            )
        result = grouped.model_copy(
            update={
                "document_generation_id": document.generation_id,
                "chunks": chunks,
                "parents": parents,
                "covered_block_ids": list(
                    dict.fromkeys(mapping[id][0] for id in grouped.covered_block_ids)
                ),
                "excluded_block_ids": list(
                    dict.fromkeys(mapping[id][0] for id in grouped.excluded_block_ids)
                ),
            }
        )
        validate_chunk_set(document, result, options=options).raise_for_errors()
        return result
