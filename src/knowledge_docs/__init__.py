"""Infrastructure-free document intelligence. Extensions use explicit imports."""

from .api import DocumentClient
from .contracts import (
    Chunk,
    ChunkOptions,
    ChunkSet,
    ContentBlock,
    DocumentArtifact,
    DocumentProfile,
    EvidenceBundle,
    EvidenceRegion,
    Page,
    ParseOptions,
    ParseQualityReport,
    ProcessingContext,
    ProcessingEvent,
    ProcessingResult,
    SourceDescriptor,
    TableArtifact,
    TableCell,
)

__all__ = [
    "DocumentClient",
    "Chunk",
    "ChunkOptions",
    "ChunkSet",
    "ContentBlock",
    "DocumentArtifact",
    "DocumentProfile",
    "EvidenceBundle",
    "EvidenceRegion",
    "Page",
    "ParseOptions",
    "ParseQualityReport",
    "ProcessingContext",
    "ProcessingEvent",
    "ProcessingResult",
    "SourceDescriptor",
    "TableArtifact",
    "TableCell",
]
__version__ = "0.1.0"
