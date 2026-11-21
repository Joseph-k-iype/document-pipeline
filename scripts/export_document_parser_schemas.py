"""Export parser and lineage contract schemas; no model/network/database initialization."""

import argparse
import json
from pathlib import Path

from chunk_embed.lineage_schemas import CUSTOM_FACETS
from chunk_embed.provenance import (
    ArtifactVersion,
    DerivationMapping,
    DocumentSection,
    Interaction,
    LineageReference,
    OutputMaterialization,
    ProcessingDefinition,
    ProvenanceBundle,
    RunIssue,
    SectionFingerprint,
    SourceRecord,
    StoreKeyMap,
    UserFeedback,
)
from document_parser import ParserConfig, ParseResult
from document_parser.config import ParserProfile
from document_parser.contracts import DocumentArtifact, EvidenceRegion, SourceDescriptor
from document_parser.sources import PageProfile, ParserProfileReport
from pydantic import TypeAdapter

MODELS = (
    ParserConfig,
    ParserProfile,
    ParseResult,
    ParserProfileReport,
    PageProfile,
    DocumentArtifact,
    EvidenceRegion,
    SourceDescriptor,
    ArtifactVersion,
    DerivationMapping,
    DocumentSection,
    OutputMaterialization,
    ProcessingDefinition,
    SourceRecord,
    ProvenanceBundle,
    SectionFingerprint,
    LineageReference,
    UserFeedback,
    Interaction,
    RunIssue,
    StoreKeyMap,
)


def export(root):
    output = root / "document_parser"
    output.mkdir(parents=True, exist_ok=True)
    for model in MODELS:
        schema = TypeAdapter(model).json_schema()
        schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
        (output / (model.__name__ + ".json")).write_text(
            json.dumps(schema, indent=2, sort_keys=True) + "\n"
        )
    facets = root / "openlineage"
    facets.mkdir(parents=True, exist_ok=True)
    for name, schema in CUSTOM_FACETS.items():
        (facets / (name + ".json")).write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n")
    return len(MODELS) + len(CUSTOM_FACETS)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, default=Path(__file__).resolve().parents[1] / "schemas"
    )
    print(json.dumps({"schemas_written": export(parser.parse_args().output), "network_calls": 0}))
