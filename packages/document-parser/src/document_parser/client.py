"""Local parsing with immutable outputs and end-to-end execution evidence."""

import asyncio
import threading
import time
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from chunk_embed.audit import AuditSession
from chunk_embed.client import BatchResult, child_context
from chunk_embed.documents import ChunkDocument
from chunk_embed.errors import AuditPersistenceError, SDKError
from chunk_embed.identity import digest, identifier
from chunk_embed.provenance import (
    ArtifactVersion,
    DataSource,
    DerivationMapping,
    DocumentScan,
    DocumentSection,
    FingerprintSpan,
    IngestEvent,
    LineageReference,
    ProcessingDefinition,
    ProvenanceBundle,
    RunIssue,
    RunItem,
    SourceObject,
    SourceRecord,
    StagedObject,
    section_fingerprint,
)
from monitoring_audit.attempts import AttemptHookError
from monitoring_audit.integration import observe_items
from monitoring_audit.monitor import instrument

from .config import ParserConfig
from .contracts import ContentBlock, Contract, DocumentArtifact
from .errors import (
    DeadlineExceededError,
    DocumentSDKError,
    EncryptedDocumentError,
    EngineUnavailableError,
    EvidenceIntegrityError,
    ParserError,
    ProcessingCancelledError,
)
from .sources import ParserProfileReport, capture, profile_source
from .validation import validate
from .workers import invoke


class ParseResult(Contract):
    schema_version: str = "1.1"
    document: DocumentArtifact
    sections: tuple[DocumentSection, ...]
    resolved_config: ParserConfig
    profile: ParserProfileReport
    routing_attempts: tuple[dict, ...]
    artifact: ArtifactVersion
    fingerprint: str
    provenance: ProvenanceBundle

    def to_chunk_document(self):
        values = {**self.document.model_dump(), "provenance": self.provenance}
        return ChunkDocument.model_validate(
            {k: v for k, v in values.items() if k in ChunkDocument.model_fields}
        )


def _sections(document):
    groups: list[list[ContentBlock]] = []
    for block in document.blocks:
        if (
            not groups
            or block.type == "heading"
            or (
                document.extensions.get("section_continuity") == "page_local"
                and groups[-1][-1].page_number != block.page_number
            )
        ):
            groups.append([])
        groups[-1].append(block)
    output = []
    parents: dict[tuple[str, ...], str] = {}
    for index, blocks in enumerate(groups):
        bid = identifier("section", document.generation_id, index, [b.block_id for b in blocks])
        fingerprint = section_fingerprint(
            document.source.source_version_id,
            [
                {"block_id": b.block_id, "start": 0, "end": len(b.text), "text": b.text}
                for b in blocks
            ],
        )
        # Explicit path labels stay in protected document content; audit holds only IDs.
        path = tuple(blocks[0].section_path)
        parent = parents.get(path[:-1]) if path else None
        section = DocumentSection(
            id=bid,
            document_id=document.document_id,
            document_generation_id=document.generation_id,
            source_version_id=document.source.source_version_id,
            parent_id=parent,
            block_ids=tuple(b.block_id for b in blocks),
            spans=tuple(
                FingerprintSpan(block_id=b.block_id, start=0, end=len(b.text)) for b in blocks
            ),
            evidence_refs=tuple(dict.fromkeys(e for b in blocks for e in b.evidence_refs)),
            path_refs=(parent,) if parent else (),
            fingerprint_id=fingerprint.id,
            structural_origin="source" if path else "document_root",
        )
        parents[path] = bid
        output.append((section, fingerprint))
    return output


def _bound_source_records(bundle, source):
    """Select input ancestors from a potentially multi-document upstream batch."""
    matched = {
        record.id
        for record in bundle.records
        if isinstance(record, (ArtifactVersion, SourceObject))
        and record.content_sha256 == source.sha256
        and (
            record.logical_artifact_id
            if isinstance(record, ArtifactVersion)
            else record.logical_object_id
        )
        == source.document_id
    }
    parents: dict[str, set[str]] = {}
    for edge in bundle.edges:
        parents.setdefault(edge.child_id, set()).add(edge.parent_id)
    frontier = list(matched)
    ancestors = set(matched)
    while frontier:
        for parent in parents.get(frontier.pop(), ()):
            if parent not in ancestors:
                if len(ancestors) >= 10000:
                    raise EvidenceIntegrityError("Upstream input lineage exceeds traversal budget")
                ancestors.add(parent)
                frontier.append(parent)
    return tuple(
        record
        for record in bundle.source_records
        if record.id in ancestors or set(record.source_object_ids) & matched
    )


class ParserClient:
    def __init__(
        self, config=None, *, registry=None, sink=None, artifact_reader=None, monitor=None
    ):
        self.config = (
            config
            if isinstance(config, ParserConfig)
            else ParserConfig.model_validate(config or {})
        )
        from .registry import configured_registry

        self.registry = (
            registry if registry is not None else configured_registry(self.config.profiles)
        )
        self.sink, self.artifact_reader = sink, artifact_reader
        self.monitor = monitor

    @classmethod
    def from_config(cls, value, **kwargs):
        return cls(ParserConfig.from_config(value), **kwargs)

    def inspect_capabilities(self):
        return [c.model_dump() for c in self.registry.capabilities()]

    @instrument("parse.profile", component="parser")
    def profile(self, source, *, media_type=None, context=None):
        payload, descriptor = capture(
            source,
            self.config,
            media_type=media_type,
            context=context,
            artifact_reader=self.artifact_reader,
        )
        return profile_source(payload, descriptor, self.config)

    @instrument("parse.execute", component="parser")
    def parse(
        self,
        source,
        *,
        config=None,
        media_type=None,
        context=None,
        document_id=None,
        provenance=None,
        source_records=(),
        sink=None,
        _cancel=None,
    ):
        config = (
            config
            if isinstance(config, ParserConfig)
            else (ParserConfig.model_validate(config) if config is not None else self.config)
        )
        session = AuditSession(
            context,
            sink=sink if sink is not None else self.sink,
            require_durable=config.require_durable_audit,
        )
        started = time.monotonic()
        descriptor = None

        def remaining():
            if _cancel is not None and _cancel.is_set():
                raise ProcessingCancelledError("Parsing was cancelled")
            value = config.deadline_seconds - (time.monotonic() - started)
            if value <= 0:
                raise DeadlineExceededError("Parsing deadline exceeded")
            return value

        try:
            session.event("parse.started", details={"config_digest": digest(config)})
            payload, descriptor = capture(
                source,
                config,
                media_type=media_type,
                context=session.context,
                document_id=document_id,
                artifact_reader=self.artifact_reader,
            )
            if provenance is not None:
                session.import_provenance(provenance)
                upstream = provenance
                for staged in upstream.staged_objects:
                    if staged.verification_status == "mismatch":
                        raise EvidenceIntegrityError("Upstream capture verification failed")
                for obj in upstream.source_objects:
                    if (
                        obj.source_version_id == descriptor.source_version_id
                        and obj.content_sha256
                        and obj.content_sha256 != descriptor.sha256
                    ):
                        raise EvidenceIntegrityError("Source bytes do not match upstream evidence")
            supplied = tuple(source_records) or _bound_source_records(session.bundle, descriptor)
            for record in supplied:
                if record.tenant_id not in (None, session.context.tenant_id):
                    raise EvidenceIntegrityError("Source record crosses tenant scope")
                session.record(record)
            if not supplied:
                supplied = (
                    SourceRecord(
                        id=identifier(
                            "local-source-record",
                            descriptor.document_id,
                            descriptor.sha256,
                            "file" if isinstance(source, (str, Path)) else "inline",
                        ),
                        source_id=identifier(
                            "local-capture", session.context.tenant_id, session.context.workspace_id
                        ),
                        logical_record_id=descriptor.document_id,
                        record_version_id=descriptor.sha256,
                        kind="file" if isinstance(source, (str, Path)) else "inline",
                        created_at=None,
                        tenant_id=session.context.tenant_id,
                        workspace_id=session.context.workspace_id,
                    ),
                )
                session.record(supplied[0])
                session._update(
                    completeness="partial",
                    missing_source_ids=tuple(
                        dict.fromkeys(
                            (*session.bundle.missing_source_ids, descriptor.source_version_id)
                        )
                    ),
                )
            captured = ArtifactVersion(
                id=identifier(
                    "captured-artifact",
                    descriptor.document_id,
                    descriptor.sha256,
                    descriptor.media_type,
                ),
                logical_artifact_id=descriptor.document_id,
                artifact_kind="captured",
                content_sha256=descriptor.sha256,
                source_version_id=descriptor.source_version_id,
                media_type=descriptor.media_type,
                size_bytes=len(payload),
                tenant_id=session.context.tenant_id,
            )
            session.record(captured)
            if hasattr(source, "sha256") and hasattr(source, "key"):
                host_artifact = ArtifactVersion(
                    id=identifier(
                        "host-artifact-version",
                        str(source.key),
                        getattr(source, "version", None),
                        descriptor.sha256,
                    ),
                    logical_artifact_id=identifier("host-artifact", str(source.key)),
                    artifact_kind="captured",
                    content_sha256=descriptor.sha256,
                    artifact_ref=identifier("host-storage", str(source.key)),
                    storage_version=getattr(source, "version", None),
                    media_type=descriptor.media_type,
                    size_bytes=len(payload),
                    tenant_id=session.context.tenant_id,
                )
                session.record(host_artifact)
                session.edge(host_artifact.id, captured.id, "read_as")
            local_source = DataSource(
                id=identifier(
                    "sdk-capture-source", session.context.tenant_id, session.context.workspace_id
                ),
                kind="sdk_capture",
                created_at=None,
                tenant_id=session.context.tenant_id,
                config_revision="capture-v1",
            )
            local_object = SourceObject(
                id=identifier(
                    "sdk-capture-object",
                    descriptor.document_id,
                    descriptor.sha256,
                    descriptor.media_type,
                ),
                source_id=local_source.id,
                logical_object_id=descriptor.document_id,
                version=descriptor.sha256,
                source_version_id=descriptor.source_version_id,
                content_sha256=descriptor.sha256,
                size_bytes=len(payload),
                media_type=descriptor.media_type,
                created_at=None,
                tenant_id=session.context.tenant_id,
            )
            ingest = IngestEvent(
                id=identifier(
                    "capture-event", session.context.run_id, session.context.operation_id
                ),
                source_object_id=local_object.id,
                ingestion_id=session.context.ingestion_id,
                event_type="local_capture",
                source_id=local_source.id,
                run_id=session.context.run_id,
                operation_id=session.context.operation_id,
                tenant_id=session.context.tenant_id,
            )
            staged = StagedObject(
                id=identifier("staged", ingest.id),
                source_object_id=local_object.id,
                staging_ref=captured.id,
                expected_sha256=descriptor.sha256,
                actual_sha256=descriptor.sha256,
                size_bytes=len(payload),
                media_type=descriptor.media_type,
                capture_operation_id=session.context.operation_id,
                captured_at=ingest.observed_at,
                verified_at=ingest.observed_at,
                tenant_id=session.context.tenant_id,
            )
            for observed in (local_source, local_object, ingest, staged):
                session.record(observed)
            session.edge(local_source.id, local_object.id, "contains")
            session.edge(local_object.id, ingest.id, "observed_in")
            session.edge(ingest.id, staged.id, "captured_as")
            session.edge(staged.id, captured.id, "references")
            for record in supplied:
                session.edge(record.id, captured.id, "captured_as")
            session.checkpoint()
            profile = profile_source(
                payload,
                descriptor,
                config,
                remaining=remaining(),
                cancel=_cancel,
                audit_session=session,
            )
            inspection = DocumentScan(
                source_object_id=local_object.id,
                staged_object_id=staged.id,
                staged_sha256=descriptor.sha256,
                status="inspected",
                inspector="document-parser",
                inspector_version="0.1.0",
                media_type=descriptor.media_type,
                page_count=profile.page_count,
                encrypted=profile.encrypted,
                readiness="blocked" if profile.encrypted else "ready",
                completeness="partial" if profile.sampled_pages else "complete",
                config_digest=digest(config),
                run_id=session.context.run_id,
                operation_id=session.context.operation_id,
                started_at=ingest.observed_at,
                completed_at=datetime.now(UTC),
            )
            session.record(inspection)
            session.edge(captured.id, inspection.id, "inspected_by")
            if profile.encrypted:
                raise EncryptedDocumentError(
                    "Encrypted documents require explicitly decrypted bytes"
                )
            if descriptor.media_type == "application/pdf" and (
                config.target_pages
                or config.strategy == "hybrid"
                or (
                    config.strategy == "auto"
                    and not config.engine
                    and profile.native_text_coverage is not None
                    and 0 < profile.native_text_coverage < 1
                )
            ):
                from .hybrid import parse_hybrid

                document, routes = parse_hybrid(
                    self, payload, descriptor, config, session, remaining, _cancel, profile=profile
                )
            else:
                document, routes = self._route(
                    payload, descriptor, config, session, remaining, _cancel, profile=profile
                )
            remaining()
            conversion = document.extensions.get("conversion")
            if conversion:
                conversion_id = identifier(
                    "conversion-operation", session.context.run_id, session.context.operation_id
                )
                rendition = ArtifactVersion(
                    id=identifier(
                        "conversion-artifact",
                        descriptor.document_id,
                        descriptor.sha256,
                        conversion["rendition_sha256"],
                        conversion["converter_version"],
                        conversion["config_digest"],
                    ),
                    logical_artifact_id=descriptor.document_id,
                    artifact_kind="converted",
                    content_sha256=conversion["rendition_sha256"],
                    media_type="application/pdf",
                    source_version_id=descriptor.source_version_id,
                    artifact_ref=conversion["artifact_ref"],
                    size_bytes=conversion["size_bytes"],
                    tenant_id=session.context.tenant_id,
                )
                converter = ProcessingDefinition(
                    id=identifier(
                        "conversion-definition",
                        conversion["converter_version"],
                        conversion["config_digest"],
                    ),
                    name="convert:libreoffice",
                    implementation_version=conversion["converter_version"],
                    config_digest=conversion["config_digest"],
                )
                session.record(rendition)
                session.record(converter)
                session.edge(captured.id, rendition.id, "converted_as")
                session.edge(converter.id, conversion_id, "executed_as")
                session.edge(session.context.run_id, conversion_id, "contains")
                session.edge(conversion_id, rendition.id, "generated")
                session.record(
                    DerivationMapping(
                        id=identifier("conversion-mapping", conversion_id, rendition.id),
                        run_id=session.context.run_id,
                        operation_id=conversion_id,
                        input_ids=(captured.id,),
                        output_ids=(rendition.id,),
                        transformation="office_render",
                    )
                )
                session.event(
                    "conversion.accepted",
                    subject_id=rendition.id,
                    details={"rendition_sha256": rendition.content_sha256},
                    operation_id=conversion_id,
                )
            pairs = _sections(document)
            artifact = ArtifactVersion(
                id=identifier("parsed-artifact", document.generation_id, digest(document)),
                logical_artifact_id=descriptor.document_id,
                artifact_kind="parsed",
                content_sha256=digest(document),
                source_version_id=descriptor.source_version_id,
                media_type="application/json",
                artifact_schema_version=document.schema_version,
                tenant_id=session.context.tenant_id,
            )
            session.record(artifact)
            session.edge(document.generation_id, artifact.id, "enveloped_as")
            session.edge(rendition.id if conversion else captured.id, artifact.id, "parsed_as")
            session.edge(session.context.operation_id, artifact.id, "generated")
            definition = ProcessingDefinition(
                id=identifier(
                    "parser-definition", document.parser_id, document.parser_version, digest(config)
                ),
                name="parse:" + document.parser_id,
                implementation_version="document-parser-0.1.0",
                engine_version=document.parser_version,
                config_digest=digest(config),
                normalizer_version="cir-1.1",
                routing_version="deterministic-v1",
            )
            session.record(definition)
            session.edge(definition.id, session.context.operation_id, "executed_as")
            session.edge(session.context.run_id, session.context.operation_id, "contains")
            for section, fingerprint in pairs:
                session.record(section)
                session.record(fingerprint)
                session.edge(artifact.id, section.id, "contains")
                session.edge(section.id, fingerprint.id, "fingerprinted_as")
                for block_id in section.block_ids:
                    session.edge(section.id, block_id, "contains")
                mapping = DerivationMapping(
                    id=identifier("partition-mapping", session.context.run_id, section.id),
                    run_id=session.context.run_id,
                    operation_id=session.context.operation_id,
                    input_ids=(rendition.id if conversion else captured.id,),
                    output_ids=(section.id,),
                    transformation="partition",
                    spans=section.spans,
                    evidence_refs=section.evidence_refs,
                )
                session.record(mapping)
            item = RunItem(
                id=identifier(
                    "parse-item",
                    session.context.run_id,
                    session.context.operation_id,
                    descriptor.document_id,
                ),
                run_id=session.context.run_id,
                operation_id=session.context.operation_id,
                item_id=descriptor.document_id,
                ordinal=0,
                status="accepted"
                if document.quality.status == "complete"
                else ("complete" if config.allow_partial else "failed"),
                output_ids=(artifact.id,),
                input_ids=(captured.id,),
                source_record_ids=tuple(record.id for record in supplied),
                attempt_ids=tuple(r["attempt_id"] for r in routes),
                started_at=session.context.created_at,
                completed_at=datetime.now(UTC),
            )
            session.record(item)
            session.edge(session.context.operation_id, item.id, "contains")
            for record in supplied:
                session.edge(record.id, item.id, "input_to")
            session.edge(item.id, artifact.id, "produced")
            fingerprint = digest(
                {
                    "artifact": artifact.id,
                    "config": config.model_dump(),
                    "source": descriptor.sha256,
                }
            )
            if document.quality.status != "complete" and not config.allow_partial:
                partial = ParseResult(
                    document=document,
                    sections=tuple(s for s, _ in pairs),
                    resolved_config=config,
                    profile=profile,
                    routing_attempts=tuple(routes),
                    artifact=artifact,
                    fingerprint=fingerprint,
                    provenance=session.bundle,
                )
                raise EvidenceIntegrityError(
                    "Parsing is incomplete under the strict profile", partial_result=partial
                )
            session.event(
                "parse.accepted", subject_id=artifact.id, details={"fingerprint": fingerprint}
            )
            bundle = session.finish(
                status="partial" if document.quality.status != "complete" else "complete",
                output_ids=[artifact.id],
            )
            observe_items("page", document.pages, monitor=self.monitor)
            return ParseResult(
                document=document,
                sections=tuple(s for s, _ in pairs),
                resolved_config=config,
                profile=profile,
                routing_attempts=tuple(routes),
                artifact=artifact,
                fingerprint=fingerprint,
                provenance=bundle,
            )
        except BaseException as exc:
            if session.bundle.status == "running" and not any(
                isinstance(record, RunItem) and record.operation_id == session.context.operation_id
                for record in session.bundle.records
            ):
                failure = RunItem(
                    id=identifier(
                        "failed-parse-item", session.context.run_id, session.context.operation_id
                    ),
                    run_id=session.context.run_id,
                    operation_id=session.context.operation_id,
                    item_id=descriptor.document_id if descriptor else session.context.operation_id,
                    ordinal=0,
                    status="failed",
                    error_code=getattr(exc, "code", "parser_error"),
                    attempt_ids=tuple(
                        event.details["parser_attempt_id"]
                        for event in session.bundle.events
                        if event.event_type == "parse.attempt.started"
                    ),
                    started_at=session.context.created_at,
                    completed_at=datetime.now(UTC),
                )
                session.record(failure)
                session.edge(session.context.operation_id, failure.id, "contains")
            session.fail(exc)
            if isinstance(exc, SDKError):
                exc.provenance = session.bundle
                if isinstance(exc, DocumentSDKError) and exc.partial_result is not None:
                    exc.partial_result = exc.partial_result.model_copy(
                        update={"provenance": session.bundle}
                    )
                raise
            if isinstance(exc, (KeyboardInterrupt, SystemExit, AttemptHookError)):
                raise
            error = ParserError(
                "Local parsing failed",
                provenance=session.bundle,
                details={"exception_type": type(exc).__name__},
            )
            raise error from exc

    @instrument("parse.route", component="parser")
    def _route(
        self,
        payload,
        source,
        config,
        session,
        remaining,
        cancel,
        profile=None,
        input_artifact_id=None,
    ):
        candidates = []
        for plugin in self.registry.candidates():
            caps = plugin.capabilities
            if config.engine and caps.engine_id != config.engine:
                continue
            if source.media_type not in caps.formats or not caps.available:
                continue
            if (
                config.require_qualified
                and caps.qualification not in {"passed", "local_fixture_passed"}
                and caps.engine_id != "native_text"
            ):
                continue
            if (
                config.require_regions or config.required_precision == "region"
            ) and not caps.bounding_boxes:
                continue
            if config.require_tables and not caps.tables:
                continue
            if config.strategy == "ocr" and not caps.ocr:
                continue
            if config.strategy == "native" and caps.ocr:
                continue
            if config.strategy == "layout" and not (caps.bounding_boxes or caps.tables):
                continue
            candidates.append(plugin)
        if config.engine and not candidates:
            raise EngineUnavailableError("Explicit parser cannot satisfy this format/profile")
        priority = {engine: i for i, engine in enumerate(config.engine_priority)}
        candidates.sort(key=lambda p: priority.get(p.capabilities.engine_id, len(priority)))
        # Sparse PDFs need OCR before further native-only candidates.
        if source.media_type == "application/pdf":
            profile = profile or profile_source(
                payload, source, config, remaining=remaining(), cancel=cancel, audit_session=session
            )
            if profile.native_text_coverage is not None and profile.native_text_coverage < 0.9:
                candidates.sort(key=lambda p: not p.capabilities.ocr)
        routes = []
        pending_issues: list[RunIssue] = []
        affected = LineageReference(
            identity=input_artifact_id
            or identifier(
                "captured-artifact", source.document_id, source.sha256, source.media_type
            ),
            kind="artifact",
        )
        best = None
        last = None
        for plugin in candidates[: 1 if config.engine else 1 + config.max_fallback_attempts]:
            attempt_id = str(uuid4())
            route = {
                "engine": plugin.capabilities.engine_id,
                "version": plugin.capabilities.version,
                "attempt_id": attempt_id,
                "selected": False,
            }
            session.event(
                "parse.attempt.started",
                details={"engine": plugin.capabilities.engine_id, "parser_attempt_id": attempt_id},
            )
            try:
                from .qualification import verify_runtime

                verify_runtime(plugin, config)
                endpoint = getattr(plugin, "endpoint", None)
                if endpoint:
                    from urllib.parse import urlsplit

                    if urlsplit(endpoint).hostname not in {"localhost", "127.0.0.1", "::1"}:
                        raise EvidenceIntegrityError("Parser service must be loopback local")
                document = invoke(
                    plugin,
                    payload,
                    source,
                    config,
                    remaining(),
                    cancel,
                    audit_session=session,
                    input_artifact_id=input_artifact_id,
                    attempt_id=attempt_id,
                )
                document = validate(
                    document,
                    source,
                    config,
                    plugin.capabilities,
                    page_count=profile.page_count if profile else None,
                )
                remaining()
                route["state"] = document.quality.status
                routes.append(route)
                if best is None or (document.quality.status == "complete", len(document.blocks)) > (
                    best.quality.status == "complete",
                    len(best.blocks),
                ):
                    best = document
                    for previous in routes:
                        previous["selected"] = False
                    route["selected"] = True
                completed = session.event(
                    "parse.attempt.completed",
                    details={
                        "engine": plugin.capabilities.engine_id,
                        "parser_attempt_id": attempt_id,
                    },
                )
                for finding in document.quality.findings:
                    if finding.severity in {"warning", "error"}:
                        observed = session.event(
                            "parse.quality.finding",
                            subject_id=affected.node_id,
                            details={
                                "code": finding.code,
                                "severity": finding.severity,
                                "page_number": finding.page_number,
                            },
                        )
                        session.issue(
                            finding.code,
                            stage="parse_quality",
                            severity=finding.severity,
                            occurrence=observed,
                            attempt_id=attempt_id,
                            targets=(affected,),
                        )
                if document.quality.status == "complete":
                    session.recover_issues(pending_issues, occurrence=completed)
                    break
                pending_issues.append(
                    session.issue(
                        "parse_partial",
                        stage="parse",
                        severity="warning",
                        occurrence=completed,
                        attempt_id=attempt_id,
                        targets=(affected,),
                    )
                )
            except (
                DeadlineExceededError,
                ProcessingCancelledError,
                AuditPersistenceError,
                AttemptHookError,
            ):
                raise
            except Exception as exc:
                last = exc
                route.update(state="failed", error_code=getattr(exc, "code", "parser_error"))
                routes.append(route)
                failed = session.event(
                    "parse.attempt.failed",
                    details={
                        "engine": plugin.capabilities.engine_id,
                        "error_code": route["error_code"],
                        "parser_attempt_id": attempt_id,
                    },
                )
                pending_issues.append(
                    session.issue(
                        route["error_code"],
                        stage="parse",
                        occurrence=failed,
                        attempt_id=attempt_id,
                        targets=(affected,),
                    )
                )
                if config.engine:
                    raise
        if best is None:
            if last:
                raise last
            raise EngineUnavailableError("No configured qualified parser satisfies this profile")
        # Execution attempt IDs belong to receipts, not deterministic artifact content.
        return best, routes

    async def aparse(self, source, **kwargs):
        cancel = threading.Event()
        work = asyncio.create_task(asyncio.to_thread(self.parse, source, _cancel=cancel, **kwargs))
        try:
            return await asyncio.shield(work)
        except asyncio.CancelledError:
            cancel.set()
            try:
                await asyncio.shield(work)
            except BaseException:
                pass
            raise

    def iter_parse(self, sources, *, context=None, **kwargs):
        for index, source in enumerate(sources):
            try:
                result = self.parse(source, context=child_context(context), **kwargs)
                yield BatchResult(index=index, result=result, provenance=result.provenance)
            except Exception as exc:
                yield BatchResult(
                    index=index,
                    error={"code": getattr(exc, "code", "parser_error")},
                    provenance=getattr(exc, "provenance", None),
                )

    async def aiter_parse(self, sources, *, context=None, concurrency=None, **kwargs):
        count = concurrency or self.config.concurrency
        if not 1 <= count <= 16:
            raise ValueError("Batch concurrency must be 1..16")

        async def one(index, source):
            try:
                result = await self.aparse(source, context=child_context(context), **kwargs)
                return BatchResult(index=index, result=result, provenance=result.provenance)
            except Exception as exc:
                return BatchResult(
                    index=index,
                    error={"code": getattr(exc, "code", "parser_error")},
                    provenance=getattr(exc, "provenance", None),
                )

        pending: deque[asyncio.Task[BatchResult]] = deque()
        try:
            for index, source in enumerate(sources):
                pending.append(asyncio.create_task(one(index, source)))
                if len(pending) >= count:
                    yield await pending.popleft()
            while pending:
                yield await pending.popleft()
        finally:
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
