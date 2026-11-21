"""Native parsing and a lazy capability registry."""

import io
import re
from pathlib import Path
from typing import BinaryIO, Protocol

from .contracts import (
    ContentBlock,
    DocumentArtifact,
    DocumentProfile,
    EvidenceRegion,
    Page,
    ParseOptions,
    ParseQualityReport,
    ParserCapabilities,
    ProcessingContext,
    QualityFinding,
    SourceDescriptor,
)
from .errors import (
    EncryptedDocumentError,
    EngineUnavailableError,
    InputValidationError,
    ParserError,
    ResourceLimitError,
    UnsupportedFormatError,
)
from .identity import digest, identifier


class ParserPlugin(Protocol):
    @property
    def capabilities(self) -> ParserCapabilities: ...

    def parse(
        self, payload: bytes, source: SourceDescriptor, options: ParseOptions
    ) -> DocumentArtifact: ...


def _read_bounded(stream, limit):
    output = io.BytesIO()
    while True:
        part = stream.read(min(65536, limit - output.tell() + 1))
        if not isinstance(part, bytes):
            raise InputValidationError("Source stream must return binary data")
        if not part:
            return output.getvalue()
        output.write(part)
        if output.tell() > limit:
            raise ResourceLimitError("Source exceeds byte budget")


def load_source(
    source: str | Path | bytes | BinaryIO,
    options: ParseOptions,
    media_type: str | None = None,
    context: ProcessingContext | None = None,
    document_id: str | None = None,
) -> tuple[bytes, SourceDescriptor]:
    name = None
    if isinstance(source, (str, Path)):
        if isinstance(source, str) and "://" in source:
            raise InputValidationError("Remote URIs require an explicit artifact adapter")
        path = Path(source)
        if not path.is_file():
            raise InputValidationError("Source is not a readable file")
        if path.stat().st_size > options.max_source_bytes:
            raise ResourceLimitError("Source exceeds byte budget")
        name = path.name
        with path.open("rb") as stream:
            payload = _read_bounded(stream, options.max_source_bytes)
    elif isinstance(source, bytes):
        payload = source
    elif hasattr(source, "read"):
        payload = _read_bounded(source, options.max_source_bytes)
        stream_name = getattr(source, "name", None)
        name = Path(stream_name).name if isinstance(stream_name, (str, Path)) else None
    else:
        raise InputValidationError("Expected bytes, a local path, or a binary stream")
    if not isinstance(payload, bytes) or not payload:
        raise InputValidationError("Source must contain non-empty bytes")
    if len(payload) > options.max_source_bytes:
        raise ResourceLimitError("Source exceeds byte budget")
    suffix = Path(name or "").suffix.lower()
    if payload[:1024].lstrip().startswith(b"%PDF-"):
        detected = "application/pdf"
    elif media_type in ("text/plain", "text/markdown", "text/html"):
        detected = media_type
    elif suffix in (".txt", ".md", ".markdown", ".html", ".htm"):
        detected = {
            ".md": "text/markdown",
            ".markdown": "text/markdown",
            ".html": "text/html",
            ".htm": "text/html",
        }.get(suffix, "text/plain")
    elif media_type == "application/pdf":
        raise InputValidationError("PDF signature does not match declared media type")
    else:
        raise UnsupportedFormatError("Unknown format; specify a supported media_type")
    sha = digest(payload)
    scope = (context.tenant_id, context.workspace_id) if context else ("standalone",)
    descriptor = SourceDescriptor(
        document_id=document_id or identifier("doc", scope, sha),
        source_version_id=sha,
        sha256=sha,
        media_type=detected,
        byte_size=len(payload),
        filename=name,
        tenant_id=context.tenant_id if context else None,
        workspace_id=context.workspace_id if context else None,
        policy_refs=[context.source_policy_ref] if context else [],
        classification=context.classification if context else None,
    )
    return payload, descriptor


def generation(source: SourceDescriptor, options: ParseOptions, engine: str, version: str) -> str:
    return identifier("parse", source, engine, version, options, "cir-1.0")


def _native_text_ranges(text):
    """Partition explicit text paragraphs/headings, preserving original offsets."""
    start, end, fence = None, 0, None
    offset = 0
    for line in text.splitlines(keepends=True):
        value = line.rstrip("\r\n")
        marker = re.match(r"^[ \t]{0,3}(`{3,}|~{3,})", value)
        if fence:
            end = offset + len(line)
            if marker and marker.group(1)[0] == fence[0] and len(marker.group(1)) >= fence[1]:
                yield start, end
                start, fence = None, None
        elif marker:
            if start is not None:
                yield start, end
            start, end = offset, offset + len(line)
            fence = (marker.group(1)[0], len(marker.group(1)))
        elif not value.strip():
            if start is not None:
                yield start, end
                start = None
        elif re.match(r"^#{1,6}[ \t]+", value):
            if start is not None:
                yield start, end
            yield offset, offset + len(value)
            start = None
        else:
            if start is None:
                start = offset + len(value) - len(value.lstrip())
            end = offset + len(line)
        offset += len(line)
    if start is not None:
        yield start, end


def text_blocks(
    text: str,
    source: SourceDescriptor,
    gen: str,
    engine: str,
    page: int | None = None,
    start_order: int = 0,
) -> tuple[list[ContentBlock], list[EvidenceRegion]]:
    blocks: list[ContentBlock] = []
    evidence: list[EvidenceRegion] = []
    section: list[str] = []
    ranges = (
        _native_text_ranges(text)
        if page is None
        else (
            (match.start(), match.end())
            for match in re.finditer(r"\S.*?(?=\n[ \t]*\n|\Z)", text, re.S)
        )
    )
    for start, end in ranges:
        raw = text[start:end].rstrip()
        heading = re.match(r"^(#{1,6})[ \t]+(.+)$", raw) if page is None else None
        if heading:
            value = heading.group(2)
            start += heading.start(2)
            section = section[: len(heading.group(1)) - 1] + [value]
            kind = "heading"
        else:
            value = raw
            kind = "list_item" if re.match(r"^\s*(?:[-*]|\d+[.)])\s", value) else "paragraph"
        bid = identifier("block", gen, page, start, value)
        eid = identifier("ev", bid)
        evidence.append(
            EvidenceRegion(
                evidence_id=eid,
                source_version_id=source.source_version_id,
                page_number=page,
                precision="page" if page else "text",
                engine=engine,
                start=start,
                end=start + len(value),
                locator={"text_space": "page_extracted" if page else "source_utf8"},
            )
        )
        blocks.append(
            ContentBlock(
                block_id=bid,
                type=kind,
                text=value,
                raw_text=value,
                reading_order=start_order + len(blocks),
                page_number=page,
                parent_section_id=identifier("section", gen, section) if section else None,
                section_path=list(section),
                evidence_refs=[eid],
                policy_refs=source.policy_refs,
                extensions={"normalization": "identity"},
            )
        )
    return blocks, evidence


class NativeTextParser:
    capabilities = ParserCapabilities(
        engine_id="native_text", version="2", formats=["text/plain", "text/markdown"]
    )

    def parse(
        self, payload: bytes, source: SourceDescriptor, options: ParseOptions
    ) -> DocumentArtifact:
        try:
            text = payload.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise InputValidationError("Text source must be UTF-8") from exc
        gen = generation(source, options, "native_text", "2")
        blocks, evidence = text_blocks(text, source, gen, "native_text")
        if not blocks:
            raise ParserError("Source contains no visible text")
        return DocumentArtifact(
            document_id=source.document_id,
            generation_id=gen,
            source=source,
            parser_id="native_text",
            parser_version="2",
            config_digest=digest(options),
            blocks=blocks,
            evidence=evidence,
            quality=ParseQualityReport(status="complete"),
        )


class PyPdfParser:
    @property
    def capabilities(self):
        from importlib.metadata import PackageNotFoundError, distribution

        try:
            installed = distribution("pypdf").version
        except PackageNotFoundError:
            return ParserCapabilities(
                engine_id="pypdf",
                version="not_installed",
                formats=["application/pdf"],
                available=False,
            )
        return ParserCapabilities(engine_id="pypdf", version=installed, formats=["application/pdf"])

    def parse(
        self, payload: bytes, source: SourceDescriptor, options: ParseOptions
    ) -> DocumentArtifact:
        from pypdf import PdfReader, __version__

        try:
            reader = PdfReader(io.BytesIO(payload))
            if reader.is_encrypted:
                raise EncryptedDocumentError(
                    "Encrypted PDFs require an explicitly decrypted source"
                )
            if len(reader.pages) > options.max_pages:
                raise ResourceLimitError("PDF exceeds page budget")
            gen = generation(source, options, "pypdf", __version__)
            pages: list[Page] = []
            blocks: list[ContentBlock] = []
            evidence: list[EvidenceRegion] = []
            findings: list[QualityFinding] = []
            for number, page in enumerate(reader.pages, 1):
                rotation = int(page.get("/Rotate", 0)) % 360
                width, height = float(page.mediabox.width), float(page.mediabox.height)
                if rotation in (90, 270):
                    width, height = height, width
                contents = page.get_contents()
                if contents and len(contents.get_data()) > options.max_page_stream_bytes:
                    raise ResourceLimitError("PDF page content exceeds decompressed byte budget")
                text = page.extract_text() or ""
                page_blocks, refs = text_blocks(text, source, gen, "pypdf", number, len(blocks))
                status = "accepted" if page_blocks else "review_required"
                if not page_blocks:
                    findings.append(
                        QualityFinding(
                            code="empty_page",
                            severity="error",
                            message="No native text; OCR or review required",
                            page_number=number,
                        )
                    )
                pages.append(
                    Page(
                        page_number=number,
                        width_pt=width,
                        height_pt=height,
                        rotation_degrees=rotation,
                        status=status,
                    )
                )
                blocks.extend(page_blocks)
                evidence.extend(refs)
        except (EncryptedDocumentError, ResourceLimitError):
            raise
        except Exception as exc:
            raise ParserError(
                "PDF parsing failed", details={"exception_type": type(exc).__name__}
            ) from exc
        if not blocks:
            raise ParserError("PDF contains no usable native text; select an OCR-capable parser")
        return DocumentArtifact(
            document_id=source.document_id,
            generation_id=gen,
            source=source,
            parser_id="pypdf",
            parser_version=__version__,
            config_digest=digest(options),
            pages=pages,
            blocks=blocks,
            evidence=evidence,
            quality=ParseQualityReport(
                status="partial" if findings else "complete", findings=findings
            ),
            extensions={"evidence_precision": "page", "source_text_preserved": True},
        )


class ParserRegistry:
    def __init__(self):
        self.priority: list[str] = [
            "docling",
            "mineru",
            "unstructured",
            "marker",
            "pymupdf",
            "pypdf",
        ]
        self._plugins: dict[str, ParserPlugin] = {}
        self.register(NativeTextParser())
        self.register(PyPdfParser())

    def register(self, plugin: ParserPlugin):
        self._plugins[plugin.capabilities.engine_id] = plugin

    def get(self, name: str) -> ParserPlugin:
        if name in self._plugins:
            return self._plugins[name]
        raise EngineUnavailableError(f"Parser {name!r} is not registered")

    def capabilities(self) -> list[ParserCapabilities]:
        registered = [p.capabilities for p in self._plugins.values()]
        for name in ("docling", "mineru", "unstructured", "marker", "pymupdf"):
            if name not in self._plugins:
                registered.append(
                    ParserCapabilities(
                        engine_id=name,
                        version="requires_explicit_configuration",
                        formats=["application/pdf"],
                        ocr=name != "pymupdf",
                        tables=True,
                        bounding_boxes=True,
                        available=False,
                    )
                )
        return registered


def profile_bytes(
    payload: bytes, source: SourceDescriptor, options: ParseOptions
) -> DocumentProfile:
    if source.media_type != "application/pdf":
        return DocumentProfile(
            source_sha256=source.sha256,
            media_type=source.media_type,
            byte_size=len(payload),
            recommended_engine="native_text",
            reason="native_text",
        )
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(payload))
        if reader.is_encrypted:
            return DocumentProfile(
                source_sha256=source.sha256,
                media_type=source.media_type,
                byte_size=len(payload),
                encrypted=True,
                recommended_engine="pypdf",
                reason="encrypted",
            )
        n = len(reader.pages)
        if n > options.max_pages:
            raise ResourceLimitError("PDF exceeds page budget")
        samples = sorted(
            {
                round(i * (n - 1) / max(1, min(n, options.sample_pages_max) - 1))
                for i in range(min(n, options.sample_pages_max))
            }
        )
        usable = 0
        for i in samples:
            contents = reader.pages[i].get_contents()
            if contents and len(contents.get_data()) > options.max_page_stream_bytes:
                raise ResourceLimitError("Sampled page content exceeds decompressed byte budget")
            usable += bool((reader.pages[i].extract_text() or "").strip())
        coverage = usable / max(1, len(samples))
        return DocumentProfile(
            source_sha256=source.sha256,
            media_type=source.media_type,
            byte_size=len(payload),
            page_count=n,
            sampled_pages=[i + 1 for i in samples],
            native_text_coverage=coverage,
            recommended_engine="docling"
            if coverage < 0.9 or options.require_regions or options.require_tables
            else "pypdf",
            reason="ocr_or_structure_required"
            if coverage < 0.9 or options.require_regions or options.require_tables
            else "native_text_eligible",
        )
    except ResourceLimitError:
        raise
    except Exception as exc:
        raise ParserError("PDF preflight failed") from exc
