"""Export independent SDK contract shapes without HTTP or database initialization.

Run with the SDK installed, or PYTHONPATH=packages/chunk-embed/src. Dataclass
schemas describe structure; runtime __post_init__ and governance checks still
apply. In particular, Any/object fields deliberately remain unconstrained.
"""

import argparse
import json
from pathlib import Path

from chunk_embed import ChunkConfig, ChunkDocument, ChunkingResult
from chunk_embed.contracts import Chunk, ChunkSet, ContentBlock, SourceSpan
from chunk_embed.embeddings import (
    EmbeddingConfig,
    EmbeddingInput,
    EmbeddingProfile,
    EmbeddingResult,
)
from chunk_embed.metadata import ChunkVector, SemanticRun
from chunk_embed.provenance import (
    ArtifactVersion,
    AuditEvent,
    DataSource,
    DerivationMapping,
    DocumentScan,
    DocumentSection,
    ExecutionContext,
    ExternalServiceCall,
    IngestEvent,
    Interaction,
    LineageReference,
    OutputMaterialization,
    ProcessingDefinition,
    ProvenanceBundle,
    ProvenanceEdge,
    ReconciliationRun,
    RunIssue,
    RunItem,
    SectionFingerprint,
    SourceObject,
    SourceRecord,
    StagedObject,
    StoreKeyMap,
    UserFeedback,
)
from pydantic import TypeAdapter

MODELS = (
    ChunkConfig,
    ChunkVector,
    SemanticRun,
    ChunkDocument,
    ContentBlock,
    SourceSpan,
    Chunk,
    ChunkSet,
    ChunkingResult,
    EmbeddingConfig,
    EmbeddingInput,
    EmbeddingProfile,
    EmbeddingResult,
    ExecutionContext,
    ProvenanceBundle,
    AuditEvent,
    ProvenanceEdge,
    DataSource,
    SourceObject,
    IngestEvent,
    StagedObject,
    DocumentScan,
    ReconciliationRun,
    RunItem,
    ExternalServiceCall,
    SectionFingerprint,
    ArtifactVersion,
    DerivationMapping,
    DocumentSection,
    OutputMaterialization,
    ProcessingDefinition,
    SourceRecord,
    LineageReference,
    UserFeedback,
    Interaction,
    RunIssue,
    StoreKeyMap,
)


def export(output: Path) -> int:
    output.mkdir(parents=True, exist_ok=True)
    for model in MODELS:
        schema = TypeAdapter(model).json_schema()
        schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
        (output / f"{model.__name__}.json").write_text(
            json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    return len(MODELS)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "schemas" / "chunk_embed",
    )
    args = parser.parse_args()
    print(
        json.dumps(
            {
                "schemas_written": export(args.output),
                "output": str(args.output),
                "network_calls": 0,
            },
            sort_keys=True,
        )
    )
