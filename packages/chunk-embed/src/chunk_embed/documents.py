"""Neutral chunking inputs: original text and opaque source references."""

import hashlib

from pydantic import Field

from .contracts import (
    ContentBlock,
    Contract,
    EvidenceRegion,
    Page,
    SourceDescriptor,
    TableArtifact,
)
from .errors import ValidationFailure
from .identity import identifier
from .provenance import ProvenanceBundle


class ChunkDocument(Contract):
    document_id: str
    generation_id: str
    source: SourceDescriptor
    blocks: list[ContentBlock]
    pages: list[Page] = Field(default_factory=list)
    tables: list[TableArtifact] = Field(default_factory=list)
    evidence: list[EvidenceRegion] = Field(default_factory=list)
    provenance: ProvenanceBundle | None = None

    @classmethod
    def from_text(cls, text: str):
        if not isinstance(text, str):
            raise ValidationFailure("Chunk input must be text or a structured document")
        sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
        doc_id, source_id = identifier("inline-document", sha), identifier("inline-source", sha)
        block_id, evidence_id = identifier("inline-block", sha), identifier("inline-evidence", sha)
        return cls(
            document_id=doc_id,
            generation_id=identifier("inline-generation", sha),
            source=SourceDescriptor(
                document_id=doc_id,
                source_version_id=source_id,
                sha256=sha,
                media_type="text/plain",
                byte_size=len(text.encode()),
            ),
            blocks=[
                ContentBlock(
                    block_id=block_id,
                    text=text,
                    raw_text=text,
                    reading_order=0,
                    evidence_refs=[evidence_id],
                )
            ]
            if text
            else [],
            evidence=[
                EvidenceRegion(
                    evidence_id=evidence_id,
                    source_version_id=source_id,
                    precision="text",
                    start=0,
                    end=len(text),
                    engine="inline-exact",
                )
            ]
            if text
            else [],
        )

    @classmethod
    def from_document(cls, value):
        if isinstance(value, str):
            return cls.from_text(value)
        data = value.model_dump() if hasattr(value, "model_dump") else value
        if not isinstance(data, dict):
            raise ValidationFailure("Chunk input must be text or a structured document")
        return cls.model_validate({k: v for k, v in data.items() if k in cls.model_fields})
