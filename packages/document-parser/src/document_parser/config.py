"""Non-executing validated parser configuration."""

from typing import Literal

from chunk_embed.config import load_config
from pydantic import Field, model_validator

from .contracts import Contract, ParseOptions


class ParserProfile(Contract):
    engine: Literal[
        "anydoc_native",
        "liteparse_native",
        "liteparse_tesseract",
        "liteparse_office_rendered",
        "pymupdf",
        "docling",
        "mineru",
        "unstructured",
        "marker",
    ]
    qualification_manifest: str | None = None
    qualification_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    tessdata_path: str | None = None
    executable: str | None = None
    artifact_directory: str | None = None
    endpoint: str | None = None
    version: str | None = None
    wire_format: Literal[
        "kdocs-cir-v1", "docling-serve-v1", "mineru-structured-v4", "marker-json-v1"
    ] = "kdocs-cir-v1"
    ocr: bool = False
    tables: bool = False
    regions: bool = False

    @model_validator(mode="after")
    def validate_local(self):
        if self.endpoint:
            from urllib.parse import urlsplit

            parsed = urlsplit(self.endpoint)
            if (
                parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
                or parsed.username
                or parsed.password
            ):
                raise ValueError("Parser endpoint must be credential-free loopback")
        if bool(self.qualification_manifest) != bool(self.qualification_sha256):
            raise ValueError("Qualification path and digest are required together")
        return self


class ParserConfig(ParseOptions):
    strategy: Literal["auto", "native", "layout", "ocr", "hybrid"] = "auto"
    engine: str | None = None
    profiles: tuple[ParserProfile, ...] = ()
    allow_partial: bool = False
    engine_priority: tuple[str, ...] = (
        "native_text",
        "native_html",
        "native_office",
        "pypdf",
        "liteparse_native",
        "pymupdf",
        "anydoc_native",
        "liteparse_tesseract",
        "docling",
        "mineru",
        "unstructured",
        "marker",
    )
    required_precision: Literal["document", "element", "page", "region", "slide", "cell"] = (
        "document"
    )
    target_pages: tuple[int, ...] = ()
    ocr_languages: tuple[str, ...] = ("eng",)
    include_notes: bool = False
    include_comments: bool = False
    include_hidden: bool = False
    include_deleted_revisions: bool = False
    deadline_seconds: float = Field(default=300, gt=0, le=86400)
    concurrency: int = Field(default=2, ge=1, le=16)
    max_resident_bytes: int = Field(default=2 * 1024 * 1024 * 1024, ge=64 * 1024 * 1024)
    max_image_pixels: int = Field(default=50_000_000, gt=0)
    max_archive_bytes: int = Field(default=512 * 1024 * 1024, gt=0)
    max_archive_members: int = Field(default=10000, gt=0)
    require_durable_audit: bool = False
    require_qualified: bool = True

    @model_validator(mode="after")
    def validate_profile(self):
        if len(set(self.target_pages)) != len(self.target_pages) or any(
            p < 1 for p in self.target_pages
        ):
            raise ValueError("target_pages must contain unique positive page numbers")
        if not self.ocr_languages or any(
            not lang.replace("_", "").replace("-", "").isalnum() for lang in self.ocr_languages
        ):
            raise ValueError("Explicit OCR languages are required")
        return self

    @classmethod
    def from_config(cls, value):
        return cls.model_validate(load_config(value))
