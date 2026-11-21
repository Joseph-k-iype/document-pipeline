"""Bounded local capture and signature-based format detection."""

import io
import zipfile
from pathlib import Path

from chunk_embed.identity import digest, identifier

from .contracts import Contract, DocumentProfile, SourceDescriptor
from .errors import (
    EngineUnavailableError,
    InputValidationError,
    ResourceLimitError,
    UnsupportedFormatError,
)
from .native import _read_bounded, profile_bytes


class PageProfile(Contract):
    page_number: int
    native_characters: int
    rotation_degrees: int
    image_count: int
    image_coverage: float | None = None


class ParserProfileReport(DocumentProfile):
    schema_version: str = "1.1"
    page_profiles: tuple[PageProfile, ...] = ()


OFFICE = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


def safe_archive(payload, config):
    try:
        archive = zipfile.ZipFile(io.BytesIO(payload))
        members = archive.infolist()
        if (
            len(members) > config.max_archive_members
            or sum(m.file_size for m in members) > config.max_archive_bytes
        ):
            raise ResourceLimitError("Office archive exceeds expansion budget")
        names = [m.filename for m in members]
        if len(names) != len(set(names)) or any(
            n.startswith("/") or ".." in Path(n).parts for n in names
        ):
            raise InputValidationError("Unsafe or duplicate archive member")
        return archive
    except zipfile.BadZipFile as exc:
        raise InputValidationError("Malformed Office archive") from exc


def capture(
    source, config, *, media_type=None, context=None, document_id=None, artifact_reader=None
):
    name = None
    if hasattr(source, "sha256") and hasattr(source, "key"):
        if artifact_reader is None:
            raise EngineUnavailableError("Artifact references require an explicit reader")
        ref = source
        source = artifact_reader.get(ref)
        if not isinstance(source, bytes) or len(source) != ref.size or digest(source) != ref.sha256:
            from .errors import EvidenceIntegrityError

            raise EvidenceIntegrityError("Captured artifact checksum or size mismatch")
        ref_type = getattr(ref, "content_type", None)
        media_type = media_type or (None if ref_type == "application/octet-stream" else ref_type)
    if isinstance(source, (str, Path)):
        if "://" in str(source):
            raise InputValidationError("Only local document paths are accepted")
        path = Path(source)
        if not path.is_file():
            raise InputValidationError("Source is not a readable local file")
        name = path.name
        if path.stat().st_size > config.max_source_bytes:
            raise ResourceLimitError("Source exceeds byte budget")
        with path.open("rb") as stream:
            payload = _read_bounded(stream, config.max_source_bytes)
    elif isinstance(source, bytes):
        payload = source
    elif hasattr(source, "read"):
        payload = _read_bounded(source, config.max_source_bytes)
    else:
        raise InputValidationError("Expected local path, bytes or binary stream")
    if not payload:
        raise InputValidationError("Source must contain nonempty bytes")
    if len(payload) > config.max_source_bytes:
        raise ResourceLimitError("Source exceeds byte budget")
    detected = None
    if payload[:1024].lstrip().startswith(b"%PDF-"):
        detected = "application/pdf"
    elif payload.startswith(b"\x89PNG\r\n\x1a\n"):
        detected = "image/png"
    elif payload.startswith(b"\xff\xd8\xff"):
        detected = "image/jpeg"
    elif payload.startswith((b"II*\x00", b"MM\x00*")):
        detected = "image/tiff"
    elif payload.startswith(b"PK"):
        with safe_archive(payload, config) as archive:
            names = set(archive.namelist())
            for part, key in [
                ("word/document.xml", "docx"),
                ("ppt/presentation.xml", "pptx"),
                ("xl/workbook.xml", "xlsx"),
            ]:
                if part in names:
                    detected = OFFICE[key]
                    break
    else:
        suffix = Path(name or "").suffix.lower()
        detected = (
            media_type
            if media_type in ("text/plain", "text/markdown", "text/html")
            else {
                ".txt": "text/plain",
                ".md": "text/markdown",
                ".markdown": "text/markdown",
                ".html": "text/html",
                ".htm": "text/html",
            }.get(suffix)
        )
    if detected is None:
        raise UnsupportedFormatError(
            "Unknown format; provide a supported media_type for text bytes"
        )
    if media_type and detected != media_type:
        raise InputValidationError("Source signature does not match declared media type")
    if detected.startswith("image/"):
        try:
            from PIL import Image

            with Image.open(io.BytesIO(payload)) as image:
                if (
                    image.width * image.height > config.max_image_pixels
                    or getattr(image, "n_frames", 1) > config.max_pages
                ):
                    raise ResourceLimitError("Image exceeds pixel/frame budget")
        except ImportError as exc:
            raise EngineUnavailableError(
                "Install document-parser[images] for bounded image input"
            ) from exc
        except ResourceLimitError:
            raise
        except Exception as exc:
            raise InputValidationError("Invalid or oversized image source") from exc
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
        policy_refs=[context.policy_ref or context.policy_id]
        if context and (context.policy_ref or context.policy_id)
        else [],
    )
    return payload, descriptor


def profile_source(payload, source, config, *, remaining=None, cancel=None, audit_session=None):
    if source.media_type == "application/pdf":
        try:
            from .workers import invoke

            return invoke(
                ProfileAdapter(),
                payload,
                source,
                config,
                remaining or config.deadline_seconds,
                cancel,
                audit_session=audit_session,
                action="profile",
            )
        except ImportError as exc:
            raise EngineUnavailableError("Install document-parser[pdf] for PDF profiling") from exc
    return ParserProfileReport(
        source_sha256=source.sha256,
        media_type=source.media_type,
        byte_size=len(payload),
        recommended_engine="native_office"
        if source.media_type in OFFICE.values()
        else "native_text",
        reason="native_format",
    )


class ProfileAdapter:
    """Sample PDF text only inside the same killable process envelope as parsing."""

    is_profiler = True

    def parse(self, payload, source, config):
        import io

        from pypdf import PdfReader

        base = profile_bytes(payload, source, config)
        if base.encrypted:
            return ParserProfileReport(**base.model_dump())
        reader = PdfReader(io.BytesIO(payload))
        details = []
        for number in base.sampled_pages:
            page = reader.pages[number - 1]
            images = 0
            resources = page.get("/Resources", {})
            if hasattr(resources, "get_object"):
                resources = resources.get_object()
            xobjects = resources.get("/XObject", {})
            if hasattr(xobjects, "get_object"):
                xobjects = xobjects.get_object()
            for value in xobjects.values():
                obj = value.get_object()
                images += obj.get("/Subtype") == "/Image"
            details.append(
                PageProfile(
                    page_number=number,
                    native_characters=len(page.extract_text() or ""),
                    rotation_degrees=int(page.get("/Rotate", 0)) % 360,
                    image_count=images,
                )
            )
        return ParserProfileReport(**base.model_dump(), page_profiles=tuple(details))
