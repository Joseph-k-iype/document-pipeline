"""Independent native chunking; optional integrations load only when selected."""

from .client import BatchResult, ChunkConfig, ChunkingClient, ChunkingResult
from .contracts import (
    Chunk,
    ChunkOptions,
    ChunkSet,
    ContentBlock,
    SourceSpan,
    TableArtifact,
    TableCell,
)
from .documents import ChunkDocument
from .provenance import ExecutionContext, ProvenanceBundle

__version__ = "0.1.0"

_LAZY = {
    "EmbeddingClient": ("embeddings", "EmbeddingClient"),
    "EmbeddingConfig": ("embeddings", "EmbeddingConfig"),
    "EmbeddingInput": ("embeddings", "EmbeddingInput"),
    "EmbeddingResult": ("embeddings", "EmbeddingResult"),
    "EmbeddingProfile": ("embeddings", "EmbeddingProfile"),
    "EmbeddingOperation": ("operations", "EmbeddingOperation"),
    "GovernancePolicy": ("governance", "GovernancePolicy"),
    "PostgresProvenanceSink": ("postgres", "PostgresProvenanceSink"),
    "ChunkEmbeddingPipeline": ("pipeline", "ChunkEmbeddingPipeline"),
    "attach_metadata": ("related", "attach_metadata"),
}


def __getattr__(name):
    import importlib

    if name in _LAZY:
        module, symbol = _LAZY[name]
        value = getattr(importlib.import_module(f".{module}", __name__), symbol)
        globals()[name] = value
        return value
    from . import provenance

    if hasattr(provenance, name):
        return getattr(provenance, name)
    raise AttributeError(name)


__all__ = [
    "ChunkingClient",
    "ChunkConfig",
    "ChunkDocument",
    "ChunkingResult",
    "Chunk",
    "ChunkOptions",
    "ChunkSet",
    "ContentBlock",
    "SourceSpan",
    "TableArtifact",
    "TableCell",
    "ExecutionContext",
    "ProvenanceBundle",
    "LineageReference",
    "UserFeedback",
    "Interaction",
    "RunIssue",
    "StoreKeyMap",
    "DocumentSection",
    "BatchResult",
    *_LAZY,
]
