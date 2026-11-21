"""Independent local parsing. Optional engines are loaded only on invocation."""

from chunk_embed.provenance import (
    DocumentSection,
    ExecutionContext,
    Interaction,
    LineageReference,
    ProvenanceBundle,
    RunIssue,
    StoreKeyMap,
    UserFeedback,
)

from .client import ParserClient, ParseResult
from .config import ParserConfig
from .registry import ParserRegistry

__version__ = "0.1.0"
__all__ = [
    "ParserClient",
    "ParserConfig",
    "ParserRegistry",
    "ParseResult",
    "ExecutionContext",
    "ProvenanceBundle",
    "DocumentPipeline",
    "LineageReference",
    "UserFeedback",
    "Interaction",
    "RunIssue",
    "StoreKeyMap",
    "DocumentSection",
    "attach_metadata",
]


def __getattr__(name):
    if name == "attach_metadata":
        from chunk_embed.related import attach_metadata

        return attach_metadata
    if name == "DocumentPipeline":
        from .pipeline import DocumentPipeline

        return DocumentPipeline
    raise AttributeError(name)
