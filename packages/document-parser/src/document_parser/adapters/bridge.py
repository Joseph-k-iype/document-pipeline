"""Explicit parser bridges. URLs are operator configuration, never document data."""

import io
import json
import zlib
from urllib.parse import urlsplit

from pydantic import ValidationError

from ..contracts import DocumentArtifact, ParserCapabilities
from ..errors import AdapterError, ParserError, SecurityPolicyError, ValidationFailure
from .structured import normalize_docling, normalize_marker, normalize_mineru


def reconcile_empty_pdf_pages(document, payload, options):
    """Clear missing-content findings only for provably empty source pages.

    No text is not proof of blankness: scans, vector drawings and annotations
    stay unresolved. An absent/zero-byte content stream without annotations is
    a conservative structural proof; source bytes, parser and evidence stay pinned.
    """
    from pypdf import PdfReader
    from pypdf.generic import ArrayObject, StreamObject

    from ..errors import ResourceLimitError

    missing = {
        finding.page_number
        for finding in document.quality.findings
        if finding.code in {"uncovered_page", "empty_page"}
    }
    if not missing:
        return document
    reader = PdfReader(io.BytesIO(payload))
    verified = set()
    for number in missing:
        if number is None or not 1 <= number <= len(reader.pages):
            continue
        page = reader.pages[number - 1]
        if page.get("/Annots"):
            continue
        contents = page.get("/Contents")
        contents = contents.get_object() if contents is not None else None
        streams = (
            list(contents)
            if isinstance(contents, ArrayObject)
            else ([] if contents is None else [contents])
        )
        empty, encoded_size = True, 0
        for stream in streams:
            stream = stream.get_object()
            if not isinstance(stream, StreamObject):
                empty = False
                break
            # Inspect encoded bytes directly. ContentStream/get_data() would
            # inflate a malicious compressed page before a budget can be checked.
            raw = stream._data
            encoded_size += len(raw)
            if encoded_size > options.max_page_stream_bytes:
                raise ResourceLimitError("PDF page stream exceeds blank-page inspection budget")
            filters = stream.get("/Filter")
            if not filters:
                is_empty = not raw
            elif filters in ("/FlateDecode", ["/FlateDecode"]) and not stream.get("/DecodeParms"):
                try:
                    inflater = zlib.decompressobj()
                    decoded = inflater.decompress(raw, 1)
                    is_empty = (
                        not decoded
                        and inflater.eof
                        and not inflater.unused_data
                        and not inflater.unconsumed_tail
                    )
                except zlib.error:
                    is_empty = False
            else:
                is_empty = False
            if not is_empty:
                empty = False
                break
        if empty:
            verified.add(number)
    if not verified:
        return document
    findings = [
        finding
        for finding in document.quality.findings
        if not (
            finding.page_number in verified and finding.code in {"uncovered_page", "empty_page"}
        )
    ]
    return document.model_copy(
        update={
            "pages": [
                page.model_copy(update={"status": "blank_verified"})
                if page.page_number in verified
                else page
                for page in document.pages
            ],
            "quality": document.quality.model_copy(
                update={
                    "status": "partial" if findings else "complete",
                    "findings": findings,
                }
            ),
            "extensions": {
                **document.extensions,
                "blank_page_verification": {
                    "method": "empty_content_stream_without_annotations_v1",
                    "pages": sorted(verified),
                },
            },
        }
    )


class ParserBridge:
    # Exposed for host preflight. The subprocess currently has no acknowledged
    # relay for provider admission, shared deadlines and protected raw bodies.
    supports_attempt_observer = False

    def __init__(
        self,
        engine_id,
        endpoint,
        *,
        version="configured",
        wire_format="kdocs-cir-v1",
        timeout=120,
        ocr=False,
        tables=False,
        regions=False,
        transport=None,
    ):
        parts = urlsplit(endpoint)
        if (
            parts.username
            or parts.password
            or parts.scheme not in ["http", "https"]
            or (parts.scheme == "http" and parts.hostname not in ["localhost", "127.0.0.1", "::1"])
        ):
            raise SecurityPolicyError(
                "Parser bridge requires trusted HTTPS or a loopback HTTP endpoint without URL credentials"
            )
        formats = {
            "kdocs-cir-v1": None,
            "docling-serve-v1": "docling",
            "mineru-structured-v4": "mineru",
            "marker-json-v1": "marker",
        }
        if wire_format not in formats or formats[wire_format] not in [None, engine_id]:
            raise ValidationFailure("Parser wire format does not match the configured engine")
        self.endpoint, self.wire_format, self.timeout, self.transport = (
            endpoint,
            wire_format,
            timeout,
            transport,
        )
        self.capabilities = ParserCapabilities(
            engine_id=engine_id,
            version=version,
            formats=["application/pdf"],
            ocr=ocr,
            tables=tables,
            bounding_boxes=regions,
        )

    def parse(self, payload, source, options):
        from ..workers import ensure_observer_support

        ensure_observer_support(self)
        import httpx

        try:
            with httpx.Client(
                timeout=self.timeout, follow_redirects=False, transport=self.transport
            ) as client:
                form = (
                    {
                        "to_formats": "json",
                        "do_ocr": str(self.capabilities.ocr).lower(),
                        "do_table_structure": str(self.capabilities.tables).lower(),
                        "image_export_mode": "placeholder",
                    }
                    if self.wire_format == "docling-serve-v1"
                    else {"source": source.model_dump_json(), "options": options.model_dump_json()}
                )
                with client.stream(
                    "POST",
                    self.endpoint,
                    files={"files": (source.filename or "source.pdf", payload, source.media_type)},
                    data=form,
                ) as response:
                    if response.status_code != 200:
                        raise AdapterError(
                            "Configured parser rejected the request",
                            stage="parse",
                            details={"http_status": response.status_code},
                        )
                    parts = []
                    size = 0
                    for part in response.iter_bytes():
                        size += len(part)
                        if size > 128 * 1024 * 1024:
                            raise ValidationFailure(
                                "Parser output exceeds the canonical artifact budget"
                            )
                        parts.append(part)
            value = json.loads(b"".join(parts))
            if self.wire_format == "docling-serve-v1":
                value = value.get("document", {}).get("json_content")
                if not isinstance(value, dict):
                    raise ParserError("Docling Serve returned no structured JSON document")
                document = normalize_docling(
                    value, source, options, version=self.capabilities.version
                )
                return reconcile_empty_pdf_pages(document, payload, options)
            if self.wire_format in ["mineru-structured-v4", "marker-json-v1"]:
                from pypdf import PdfReader

                reader = PdfReader(io.BytesIO(payload))
                pages = {
                    n: (float(p.cropbox.width), float(p.cropbox.height))
                    if int(p.rotation) % 180 == 0
                    else (float(p.cropbox.height), float(p.cropbox.width))
                    for n, p in enumerate(reader.pages, 1)
                }
                normalize = (
                    normalize_mineru
                    if self.wire_format == "mineru-structured-v4"
                    else normalize_marker
                )
                document = normalize(
                    value, source, options, version=self.capabilities.version, pages=pages
                )
                return reconcile_empty_pdf_pages(document, payload, options)
            document = DocumentArtifact.model_validate(value)
            if (
                document.source != source
                or document.parser_id != self.capabilities.engine_id
                or document.parser_version != self.capabilities.version
            ):
                raise ParserError(
                    "Parser bridge returned different source/access, engine identity, or pinned version"
                )
            return document
        except httpx.HTTPError as exc:
            raise ParserError("Configured parser bridge is unavailable") from exc
        except (ValueError, ValidationError) as exc:
            raise ParserError("Parser bridge returned invalid structured JSON") from exc
