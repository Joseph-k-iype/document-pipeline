"""Backend strategy catalog and per-client plugin registration."""

from collections.abc import Callable

from pydantic import Field

from .contracts import ChunkOptions, ChunkSet, Contract, DocumentArtifact
from .errors import CapabilityUnavailableError


class ChunkStrategy(Contract):
    id: str
    label: str
    category: str
    description: str
    requires_embeddings: bool = False
    requires_pages: bool = False
    options: list[str] = Field(default_factory=list)
    version: str = "1"


STRATEGIES = [
    ChunkStrategy(
        id="fixed_character",
        label="Fixed characters",
        category="Language",
        description="Exact Unicode slices constrained by native byte budgets.",
    ),
    ChunkStrategy(
        id="sentence_window",
        label="Sentence windows",
        category="Retrieval",
        description="Embed central sentences and retain separate source window context.",
    ),
    ChunkStrategy(
        id="hybrid",
        label="Adaptive structure",
        category="Structure",
        description="Combine whole elements while protecting sections, clauses, exceptions and tables.",
    ),
    ChunkStrategy(
        id="structural",
        label="Document elements",
        category="Structure",
        description="Keep canonical paragraphs, lists and figures as explicit semantic units.",
    ),
    ChunkStrategy(
        id="by_title",
        label="Sections & headings",
        category="Structure",
        description="Group within heading boundaries; preserve section paths and soft/hard native size limits.",
    ),
    ChunkStrategy(
        id="by_page",
        label="Page boundaries",
        category="Layout",
        description="Never combine elements from different pages.",
        requires_pages=True,
    ),
    ChunkStrategy(
        id="sentence",
        label="Sentences",
        category="Language",
        description="Deterministic punctuation boundaries with exact source offsets; abbreviations remain a documented heuristic.",
    ),
    ChunkStrategy(
        id="recursive",
        label="Recursive passages",
        category="Language",
        description="Prefer whole paragraphs, then sentence/whitespace boundaries, then exact Unicode spans.",
    ),
    ChunkStrategy(
        id="clause",
        label="Clauses & exceptions",
        category="Language",
        description="Keep obligations, qualifications and following exceptions linked even when oversized.",
    ),
    ChunkStrategy(
        id="parent_child",
        label="Parent / child",
        category="Retrieval",
        description="Retrieve small child passages and expand to a source-linked section parent.",
    ),
    ChunkStrategy(
        id="table",
        label="Tables & rows",
        category="Layout",
        description="Keep exact cell strings and row slices with deterministic header/unit context.",
    ),
    ChunkStrategy(
        id="sliding_window",
        label="Overlapping windows",
        category="Retrieval",
        description="Create bounded character windows with explicit overlapping source ranges.",
        options=["overlap_chars"],
    ),
    ChunkStrategy(
        id="semantic",
        label="Meaning & topic shifts",
        category="Intelligence",
        description="Use configured OpenRouter embeddings to place topic boundaries; preserve exact source spans.",
        requires_embeddings=True,
        options=["semantic_threshold"],
    ),
]


class ChunkerRegistry:
    def __init__(self):
        from .chunking import chunk_document

        self._entries: dict[
            str, tuple[ChunkStrategy, Callable[[DocumentArtifact, ChunkOptions], ChunkSet]]
        ] = {s.id: (s, chunk_document) for s in STRATEGIES if not s.requires_embeddings}

    def register(
        self,
        descriptor: ChunkStrategy,
        chunker: Callable[[DocumentArtifact, ChunkOptions], ChunkSet],
    ):
        self._entries[descriptor.id] = (descriptor, chunker)

    def descriptors(self):
        return [descriptor for descriptor, _ in self._entries.values()]

    def strategy_identity(self, strategy):
        entry = self._entries.get(strategy)
        if entry is None:
            raise CapabilityUnavailableError(
                f"Chunk strategy {strategy!r} requires a registered implementation"
            )
        identity = getattr(entry[1], "cache_identity", None)
        if callable(identity):
            implementation = identity()
        else:
            from .chunking import NATIVE_CHUNKER_REVISION

            implementation = {"native_revision": NATIVE_CHUNKER_REVISION}
        return {"descriptor": entry[0].model_dump(), "implementation": implementation}

    def chunk(self, document, options):
        entry = self._entries.get(options.strategy)
        if entry is None:
            raise CapabilityUnavailableError(
                f"Chunk strategy {options.strategy!r} requires a registered implementation"
            )
        if entry[0].requires_pages and not document.pages:
            raise CapabilityUnavailableError("Selected strategy requires canonical page boundaries")
        return entry[1](document, options)
