"""SDK-owned canonical contracts. No integration libraries are imported here."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_serializer, model_validator


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class ProcessingContext(Contract):
    tenant_id: str = Field(min_length=1)
    workspace_id: str = Field(min_length=1)
    source_policy_ref: str = Field(min_length=1)
    actor_id: str = "local-operator"
    corpus_id: str = "default"
    classification: str = "internal"
    allow_external_processing: bool = False
    allowed_models: list[str] = Field(default_factory=list)


class ParseOptions(Contract):
    strategy: str = "auto"
    max_source_bytes: int = Field(default=200 * 1024 * 1024, gt=0)
    max_pages: int = Field(default=2000, gt=0)
    max_page_stream_bytes: int = Field(default=32 * 1024 * 1024, gt=0)
    require_regions: bool = False
    preserve_math_scripts: bool = False
    recover_native_glyphs: bool = False
    ocr_images: bool = False
    ocr_tessdata_path: str | None = None
    ocr_language: str = "eng"
    ocr_dpi: int = Field(default=200, ge=72, le=600)
    require_tables: bool = False
    allow_partial: bool = True
    max_fallback_attempts: int = Field(default=1, ge=0, le=3)
    sample_pages_max: int = Field(default=8, ge=1, le=100)

    @model_serializer(mode="wrap")
    def preserve_legacy_parse_config(self, handler):
        value = handler(self)
        if not self.recover_native_glyphs:
            value.pop("recover_native_glyphs", None)
        return value


class ExtractionOptions(Contract):
    """Finite native-sized windows, captured with each runtime operation."""

    window_chars: int = Field(default=2000, ge=128, le=20000)
    overlap_chars: int = Field(default=256, ge=0, le=2048)
    max_windows: int = Field(default=128, ge=1, le=256)
    concurrency: int = Field(default=2, ge=1, le=8)

    @model_validator(mode="after")
    def overlap_budget(self):
        if self.overlap_chars > self.window_chars // 2:
            raise ValueError("Extraction overlap must fit half the native window")
        return self


class ChunkOptions(Contract):
    strategy: str = Field(default="hybrid", min_length=1, max_length=80)
    target_chars: int = Field(default=1800, gt=0)
    max_chars: int = Field(default=2600, gt=0)
    max_bytes: int = Field(default=10400, ge=4)
    parent_chars: int = Field(default=6400, gt=0)
    contextual_prefix: bool = True
    protect_clauses: bool = True
    overlap_chars: int = Field(default=0, ge=0)
    respect_page_boundaries: bool = False
    include_headers_footers: bool = False
    semantic_threshold: float = Field(default=0.78, ge=0, le=1)

    @model_validator(mode="after")
    def budgets(self):
        if self.target_chars > self.max_chars:
            raise ValueError("target_chars must not exceed max_chars")
        if self.overlap_chars >= self.max_chars:
            raise ValueError("overlap_chars must be smaller than max_chars")
        return self


class SourceDescriptor(Contract):
    document_id: str
    source_version_id: str
    sha256: str
    media_type: str
    byte_size: int = Field(ge=0)
    filename: str | None = None
    tenant_id: str | None = None
    workspace_id: str | None = None
    policy_refs: list[str] = Field(default_factory=list)
    classification: str | None = None


class EvidenceRegion(Contract):
    evidence_id: str
    source_version_id: str
    page_number: int | None = Field(default=None, ge=1)
    precision: Literal["page", "region", "text", "slide", "cell", "document", "element"]
    bbox: tuple[float, float, float, float] | None = None
    coordinate_system: str | None = None
    start: int | None = Field(default=None, ge=0)
    end: int | None = Field(default=None, ge=0)
    locator: dict[str, Any] = Field(default_factory=dict)
    engine: str

    @model_validator(mode="after")
    def coordinates(self):
        if self.precision == "region" and (self.bbox is None or self.page_number is None):
            raise ValueError("Region evidence requires a page and actual bounding box")
        if self.bbox:
            x0, y0, x1, y1 = self.bbox
            if min(self.bbox) < 0 or x1 < x0 or y1 < y0:
                raise ValueError("Invalid displayed-page bounding box")
        if self.start is not None and self.end is not None and self.end < self.start:
            raise ValueError("Invalid source span")
        return self


class Page(Contract):
    page_number: int = Field(ge=1)
    width_pt: float = Field(gt=0)
    height_pt: float = Field(gt=0)
    rotation_degrees: int = 0
    status: str = "accepted"


class ContentBlock(Contract):
    block_id: str
    type: str = "paragraph"
    text: str
    raw_text: str
    reading_order: int = Field(ge=0)
    page_number: int | None = Field(default=None, ge=1)
    parent_section_id: str | None = None
    section_path: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    policy_refs: list[str] = Field(default_factory=list)
    synthetic: bool = False
    extensions: dict[str, Any] = Field(default_factory=dict)


class TableCell(Contract):
    row: int = Field(ge=0)
    column: int = Field(ge=0)
    text: str
    row_span: int = Field(default=1, ge=1)
    column_span: int = Field(default=1, ge=1)
    is_header: bool = False
    evidence_refs: list[str] = Field(default_factory=list)


class TableArtifact(Contract):
    table_id: str
    block_id: str
    cells: list[TableCell]
    caption: str = ""
    units: str | None = None
    evidence_refs: list[str] = Field(default_factory=list)


class QualityFinding(Contract):
    code: str
    severity: Literal["info", "warning", "error"]
    message: str
    page_number: int | None = None


class ParseQualityReport(Contract):
    status: Literal["complete", "partial", "failed"]
    findings: list[QualityFinding] = Field(default_factory=list)
    provenance_coverage: float = Field(default=1, ge=0, le=1)


class DocumentArtifact(Contract):
    schema_version: str = "1.0"
    document_id: str
    generation_id: str
    source: SourceDescriptor
    parser_id: str
    parser_version: str
    config_digest: str
    pages: list[Page] = Field(default_factory=list)
    blocks: list[ContentBlock]
    tables: list[TableArtifact] = Field(default_factory=list)
    evidence: list[EvidenceRegion]
    quality: ParseQualityReport
    routing: list[dict[str, Any]] = Field(default_factory=list)
    extensions: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def referential_integrity(self):
        refs = {e.evidence_id for e in self.evidence}
        block_ids = {b.block_id for b in self.blocks}
        if len(block_ids) != len(self.blocks) or len(refs) != len(self.evidence):
            raise ValueError("Duplicate canonical identifier")
        for block in self.blocks:
            if not block.synthetic and block.text and not block.evidence_refs:
                raise ValueError("Non-synthetic block lacks evidence")
            if not set(block.evidence_refs) <= refs:
                raise ValueError("Block refers to missing evidence")
        return self


class SourceSpan(Contract):
    block_id: str
    start: int = Field(ge=0)
    end: int = Field(ge=0)


class ParentSection(Contract):
    parent_id: str
    text: str
    block_ids: list[str]
    evidence_refs: list[str]
    policy_refs: list[str]


class Chunk(Contract):
    chunk_id: str
    generation_id: str
    document_id: str
    source_version_id: str
    kind: str
    text: str
    display_text: str
    embedding_text: str
    context_prefix: str
    char_count: int
    byte_count: int
    parent_id: str
    block_ids: list[str]
    evidence_refs: list[str]
    section_path: list[str]
    spans: list[SourceSpan]
    policy_refs: list[str]
    dependencies: list[str] = Field(default_factory=list)
    annotations: dict[str, Any] = Field(default_factory=dict)


class ChunkSet(Contract):
    schema_version: str = "1.0"
    generation_id: str
    document_generation_id: str
    options: ChunkOptions
    chunks: list[Chunk]
    parents: list[ParentSection]
    covered_block_ids: list[str]
    excluded_block_ids: list[str] = Field(default_factory=list)
    sizing_method: str = "native_characters_and_utf8_bytes"


class EvidenceBundle(Contract):
    document_id: str
    source_version_id: str
    regions: list[EvidenceRegion]


class ProcessingResult(Contract):
    document: DocumentArtifact
    chunks: ChunkSet
    evidence: EvidenceBundle


class ProcessingEvent(Contract):
    stage: str
    terminal: bool = False
    completed: int = 0
    total: int | None = None
    data: dict[str, Any] = Field(default_factory=dict)


class DocumentProfile(Contract):
    source_sha256: str
    media_type: str
    byte_size: int
    page_count: int | None = None
    encrypted: bool = False
    sampled_pages: list[int] = Field(default_factory=list)
    native_text_coverage: float = 0
    recommended_engine: str
    reason: str


class ParserCapabilities(Contract):
    engine_id: str
    version: str
    formats: list[str]
    native_text: bool = True
    ocr: bool = False
    tables: bool = False
    bounding_boxes: bool = False
    available: bool = True

    resource_class: Literal["native", "layout"] = "native"
    supported_requirements: list[str] = Field(default_factory=list)
    readiness: Literal["ready", "configured", "unconfigured"] = "configured"
    deployment_id: str | None = None
    model_revision: str | None = None
    qualification: Literal["pending", "passed", "local_fixture_passed"] = "pending"
    qualification_manifest_sha256: str | None = None

    @model_validator(mode="before")
    @classmethod
    def capability_manifest(cls, value):
        if not isinstance(value, dict):
            return value
        value = dict(value)
        engine = value.get("engine_id")
        available = value.get("available", True)
        value.setdefault(
            "resource_class",
            "layout" if "application/pdf" in value.get("formats", []) else "native",
        )
        value.setdefault(
            "supported_requirements",
            [
                name
                for name, supported in [
                    ("require_regions", value.get("bounding_boxes", False)),
                    ("require_tables", value.get("tables", False)),
                ]
                if supported
            ],
        )
        value.setdefault(
            "readiness",
            "unconfigured"
            if not available
            else "ready"
            if engine in {"native_text", "pypdf", "pymupdf"}
            else "configured",
        )
        if available:
            from .identity import identifier

            value.setdefault("deployment_id", identifier("parser", engine, value.get("version")))
        return value
