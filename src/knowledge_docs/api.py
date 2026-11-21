import asyncio
import time
from collections.abc import AsyncIterator, Iterable, Iterator
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any

from monitoring_audit.integration import observe_items
from monitoring_audit.monitor import context_callable, instrument
from pydantic import Field

from .conformance import validate_chunk_set, validate_document_artifact
from .contracts import (
    ChunkOptions,
    ChunkSet,
    Contract,
    DocumentArtifact,
    EvidenceBundle,
    ParseOptions,
    ProcessingContext,
    ProcessingEvent,
    ProcessingResult,
)
from .errors import (
    AdapterError,
    DeadlineExceededError,
    DocumentSDKError,
    EncryptedDocumentError,
    EngineUnavailableError,
    EvidenceIntegrityError,
    ParserError,
    ValidationFailure,
)
from .identity import digest
from .parsing import ParserRegistry, load_source, profile_bytes


class BatchItem(Contract):
    index: int
    result: ProcessingResult | None = None
    error: dict[str, Any] | None = None
    resource_class: str = "native_text"


class BatchOptions(Contract):
    concurrency: int = Field(default=4, ge=1, le=64)
    layout_concurrency: int = Field(default=2, ge=1, le=16)
    lookahead: int = Field(default=8, ge=1, le=128)


class DocumentClient:
    """Synchronous facade plus bounded asynchronous/batch execution.

    No model or network operations happen implicitly. Native text sizing uses
    Python character and UTF-8 byte counts, not a tokenizer or token estimate.
    """

    def __init__(
        self,
        *,
        registry: ParserRegistry | None = None,
        parse: ParseOptions | None = None,
        chunk: ChunkOptions | None = None,
        chunker=None,
        artifact_reader=None,
        chunkers=None,
        monitor=None,
    ):
        self.monitor = monitor
        self.registry = registry or ParserRegistry()
        self.default_parse = parse or ParseOptions()
        self.default_chunk = chunk or ChunkOptions()
        from .strategies import ChunkerRegistry

        self.chunk_registry = chunkers or ChunkerRegistry()
        self.chunker = chunker or self.chunk_registry.chunk
        self.artifact_reader = artifact_reader

    def _source(self, source, media_type):
        if hasattr(source, "sha256") and hasattr(source, "key"):
            if self.artifact_reader is None:
                raise EngineUnavailableError(
                    "Immutable artifact references require an injected artifact_reader"
                )
            payload = self.artifact_reader.get(source)
            if (
                not isinstance(payload, bytes)
                or len(payload) != getattr(source, "size", None)
                or digest(payload) != source.sha256
            ):
                raise EvidenceIntegrityError(
                    "Artifact reader bytes do not match the committed checksum and size"
                )
            return payload, media_type or getattr(source, "content_type", None)
        return source, media_type

    @classmethod
    def from_config(cls, path: str | Path):
        import yaml

        with Path(path).open() as stream:
            config = yaml.safe_load(stream) or {}
        unknown = set(config) - {"parsing", "chunking"}
        if unknown:
            raise ValueError(f"Unknown core configuration sections: {', '.join(sorted(unknown))}")
        return cls(
            parse=ParseOptions(**config.get("parsing", {})),
            chunk=ChunkOptions(**config.get("chunking", {})),
        )

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    def inspect_capabilities(self):
        return self.registry.capabilities()

    def inspect_option_contracts(self):
        """Public option schemas for generated clients and upload requirement forms."""
        return {
            "parse": ParseOptions.model_json_schema(),
            "chunk": ChunkOptions.model_json_schema(),
        }

    @instrument("parse.profile", component="parser")
    def profile(
        self, source, *, options: ParseOptions | None = None, media_type: str | None = None
    ):
        options = options or self.default_parse
        source, media_type = self._source(source, media_type)
        payload, descriptor = load_source(source, options, media_type)
        return profile_bytes(payload, descriptor, options)

    @instrument("parse.execute", component="parser")
    def parse(
        self,
        source,
        *,
        options: ParseOptions | None = None,
        engine: str | None = None,
        media_type: str | None = None,
        context: ProcessingContext | None = None,
        document_id: str | None = None,
    ) -> DocumentArtifact:
        options = options or self.default_parse
        source, media_type = self._source(source, media_type)
        payload, descriptor = load_source(source, options, media_type, context, document_id)
        profile = profile_bytes(payload, descriptor, options)
        if profile.encrypted:
            raise EncryptedDocumentError("Encrypted PDFs require an explicitly decrypted source")
        requested = engine or options.strategy
        available = {
            c.engine_id: c
            for c in self.registry.capabilities()
            if c.available
            and descriptor.media_type in c.formats
            and (not options.require_regions or c.bounding_boxes)
            and (not options.require_tables or c.tables)
        }
        priority = list(getattr(self.registry, "priority", []))
        if requested != "auto":
            attempts = [requested]
        else:
            ordered = [id for id in priority if id in available]
            ordered += [id for id in available if id not in ordered]
            if descriptor.media_type != "application/pdf":
                ordered = ["native_text"] if "native_text" in available else ordered
            elif profile.native_text_coverage is not None and profile.native_text_coverage < 0.9:
                # OCR-capable configured engines receive priority on sampled low-text PDFs.
                ordered = [id for id in ordered if available[id].ocr] + [
                    id for id in ordered if not available[id].ocr
                ]
            if not ordered:
                ordered = [profile.recommended_engine]
            ordered += [id for id in available if id not in ordered]
            attempts = ordered[: 1 + options.max_fallback_attempts]
        routing: list[dict[str, Any]] = []
        accepted: list[tuple[DocumentArtifact, int]] = []
        last_error: DocumentSDKError | None = None
        for selected in attempts:
            record = {
                "requested": requested,
                "effective": selected,
                "reason": profile.reason,
                "sampled_pages": profile.sampled_pages,
                "selected": False,
            }
            try:
                parser = self.registry.get(selected)
                caps = parser.capabilities
                if not caps.available or descriptor.media_type not in caps.formats:
                    raise EngineUnavailableError(
                        "Selected parser is not configured for this media type"
                    )
                if options.require_regions and not caps.bounding_boxes:
                    raise EvidenceIntegrityError("Selected parser does not provide region evidence")
                if options.require_tables and not caps.tables:
                    raise EvidenceIntegrityError(
                        "Selected parser does not provide structured tables"
                    )
                document = parser.parse(payload, descriptor, options)
                validate_document_artifact(
                    document, source=descriptor, requirements=options, producer=caps
                ).raise_for_errors()
                record.update(
                    state=document.quality.status,
                    checks={
                        "blocks": len(document.blocks),
                        "pages": len(document.pages),
                        "accepted_pages": sum(p.status == "accepted" for p in document.pages),
                        "error_findings": sum(
                            f.severity == "error" for f in document.quality.findings
                        ),
                    },
                )
                accepted.append((document, len(routing)))
                routing.append(record)
                if document.quality.status == "complete":
                    break
            except (
                EngineUnavailableError,
                EncryptedDocumentError,
                ParserError,
                EvidenceIntegrityError,
                AdapterError,
                ValidationFailure,
            ) as exc:
                last_error = exc
                record.update(state="failed", error_code=exc.code)
                routing.append(record)
                if requested != "auto":
                    raise
        if not accepted:
            if last_error is not None:
                raise last_error
            raise ParserError("No configured parser produced a canonical artifact")
        # Retain one entire generation. Cross-engine concatenation would corrupt evidence.
        document, index = max(
            accepted,
            key=lambda item: (
                item[0].quality.status == "complete",
                sum(p.status == "accepted" for p in item[0].pages),
                -sum(f.severity == "error" for f in item[0].quality.findings),
            ),
        )
        routing[index]["selected"] = True
        if document.quality.status != "complete" and not options.allow_partial:
            raise EvidenceIntegrityError(
                "Parse is partial and the requested profile requires completeness"
            )
        observe_items("page", document.pages, monitor=self.monitor)
        return document.model_copy(update={"routing": routing})

    @instrument("chunk.execute", component="chunking")
    def chunk(self, document: DocumentArtifact, config: ChunkOptions | None = None) -> ChunkSet:
        options = config or self.default_chunk
        chunks = self.chunker(document, options)
        validate_chunk_set(document, chunks, options=options).raise_for_errors()
        observe_items("chunk", chunks.chunks, monitor=self.monitor)
        return chunks

    def rechunk(
        self, document_id: str, artifact: DocumentArtifact, config: ChunkOptions | None = None
    ):
        if artifact.document_id != document_id:
            raise EvidenceIntegrityError("Document ID does not match the immutable artifact")
        return self.chunk(artifact, config)

    @instrument("document.pipeline", component="pipeline")
    def process(
        self,
        source,
        *,
        parse: ParseOptions | None = None,
        chunk: ChunkOptions | None = None,
        context: ProcessingContext | None = None,
        deadline_seconds: float = 30,
        media_type: str | None = None,
        document_id: str | None = None,
    ) -> ProcessingResult:
        started = time.monotonic()
        if deadline_seconds <= 0:
            raise DeadlineExceededError("Processing deadline has expired")
        doc = self.parse(
            source, options=parse, context=context, media_type=media_type, document_id=document_id
        )
        if time.monotonic() - started >= deadline_seconds:
            raise DeadlineExceededError("Parsing exceeded processing deadline")
        chunks = self.chunk(doc, chunk)
        if time.monotonic() - started >= deadline_seconds:
            raise DeadlineExceededError("Processing exceeded deadline")
        return ProcessingResult(
            document=doc,
            chunks=chunks,
            evidence=EvidenceBundle(
                document_id=doc.document_id,
                source_version_id=doc.source.source_version_id,
                regions=doc.evidence,
            ),
        )

    async def aprocess(self, source, **kwargs) -> ProcessingResult:
        deadline = kwargs.get("deadline_seconds", 30)
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(self.process, source, **kwargs), timeout=deadline
            )
        except TimeoutError as exc:
            raise DeadlineExceededError("Asynchronous processing deadline exceeded") from exc

    async def astream(self, source, **kwargs) -> AsyncIterator[ProcessingEvent]:
        yield ProcessingEvent(stage="processing")
        try:
            result = await self.aprocess(source, **kwargs)
        except DocumentSDKError as exc:
            yield ProcessingEvent(stage="failed", terminal=True, data=exc.as_dict())
            return
        yield ProcessingEvent(
            stage="parsed", completed=len(result.document.pages), total=len(result.document.pages)
        )
        yield ProcessingEvent(
            stage="complete",
            terminal=True,
            data={
                "document_generation_id": result.document.generation_id,
                "chunk_generation_id": result.chunks.generation_id,
                "status": result.document.quality.status,
            },
        )

    def process_batch(
        self, sources: Iterable, concurrency: int = 4, batch: BatchOptions | None = None, **kwargs
    ) -> Iterator[BatchItem]:
        """Bounded lookahead, shortest-known-file-first, separate layout permits.

        Results arrive as files finish and carry original indices. At most the
        lookahead window is read from the input iterator. One file's failure does
        not cancel its siblings. No LLM is needed for routing or delegation.
        """
        import threading

        options = batch or BatchOptions(concurrency=concurrency)
        layout_slots = threading.BoundedSemaphore(options.layout_concurrency)

        def classify(item):
            if isinstance(item, (str, Path)):
                path = Path(item)
                return (
                    "layout" if path.suffix.lower() == ".pdf" else "native_text",
                    path.stat().st_size if path.is_file() else 0,
                )
            return (
                "layout"
                if isinstance(item, bytes) and item[:1024].lstrip().startswith(b"%PDF-")
                else "native_text",
                len(item) if isinstance(item, bytes) else 0,
            )

        def run(index, item, resource):
            try:
                if resource == "layout":
                    with layout_slots:
                        result = self.process(item, **kwargs)
                else:
                    result = self.process(item, **kwargs)
                return BatchItem(index=index, result=result, resource_class=resource)
            except DocumentSDKError as exc:
                return BatchItem(index=index, error=exc.as_dict(), resource_class=resource)
            except Exception as exc:
                return BatchItem(
                    index=index,
                    error={
                        "code": "processing_failed",
                        "message": "File processing failed",
                        "exception_type": type(exc).__name__,
                        "retryable": False,
                    },
                    resource_class=resource,
                )

        iterator = enumerate(sources)
        with ThreadPoolExecutor(
            max_workers=options.concurrency, thread_name_prefix="kdocs"
        ) as executor:
            pending: dict[Future[BatchItem], str] = {}
            buffered: list[tuple[int, int, Any, str]] = []
            exhausted = False
            while pending or buffered or not exhausted:
                for _ in range(max(0, options.lookahead - len(pending) - len(buffered))):
                    try:
                        index, item = next(iterator)
                    except StopIteration:
                        exhausted = True
                        break
                    try:
                        resource, size = classify(item)
                    except OSError:
                        resource, size = "native_text", 0
                    buffered.append((size, index, item, resource))
                buffered.sort(key=lambda item: (item[0], item[1]))
                while len(pending) < options.concurrency:
                    running_layout = sum(resource == "layout" for resource in pending.values())
                    eligible = next(
                        (
                            i
                            for i, item in enumerate(buffered)
                            if item[3] != "layout" or running_layout < options.layout_concurrency
                        ),
                        None,
                    )
                    if eligible is None:
                        break
                    _, index, item, resource = buffered.pop(eligible)
                    pending[executor.submit(context_callable(run, index, item, resource))] = (
                        resource
                    )
                if pending:
                    done, _ = wait(pending, return_when=FIRST_COMPLETED)
                    for future in done:
                        pending.pop(future)
                        yield future.result()

    async def aprocess_batch(self, sources: Iterable, **kwargs) -> AsyncIterator[BatchItem]:
        iterator = self.process_batch(sources, **kwargs)
        sentinel = object()
        try:
            while True:
                item = await asyncio.to_thread(next, iterator, sentinel)
                if item is sentinel:
                    break
                if isinstance(item, BatchItem):
                    yield item
        finally:
            close = getattr(iterator, "close", None)
            if close:
                await asyncio.to_thread(close)

    def export(
        self, result: ProcessingResult | DocumentArtifact | ChunkSet, format: str = "json"
    ) -> bytes:
        if format == "json":
            return result.model_dump_json(indent=2).encode("utf-8")
        if format == "markdown":
            doc = result.document if isinstance(result, ProcessingResult) else result
            if isinstance(doc, DocumentArtifact):
                return "\n\n".join(b.text for b in doc.blocks).encode()
            return "\n\n".join(c.display_text for c in doc.chunks).encode()
        raise ValueError("Supported core exports: json, markdown (lossy)")
