"""Source-preserving chunking with independently retained execution history."""

import asyncio
from collections import deque
from collections.abc import AsyncIterable, Iterable
from concurrent.futures import Future, ThreadPoolExecutor

from monitoring_audit.integration import observe_items
from monitoring_audit.monitor import context_callable, instrument
from pydantic import Field

from .audit import AuditSession
from .config import load_config
from .conformance import validate_chunk_set
from .contracts import ChunkOptions, ChunkSet, Contract
from .documents import ChunkDocument
from .errors import SDKError, ValidationFailure
from .identity import digest, identifier
from .provenance import ExecutionContext, ProvenanceBundle, RunItem, section_fingerprint
from .strategies import ChunkerRegistry


class ChunkConfig(ChunkOptions):
    window_sentences: int = Field(default=1, ge=0, le=20)
    semantic_batch_size: int = Field(default=8, ge=1, le=128)
    semantic_unit_chars: int = Field(default=2500, gt=0)
    max_semantic_units: int = Field(default=4096, ge=1)

    def legacy_options(self):
        return ChunkOptions.model_validate(self.model_dump(include=set(ChunkOptions.model_fields)))

    @classmethod
    def from_config(cls, value):
        return cls.model_validate(load_config(value))


class ChunkingResult(Contract):
    schema_version: str = "1.0"
    source_document: ChunkDocument | None = Field(default=None, exclude=True)
    chunk_set: ChunkSet
    resolved_config: ChunkConfig
    strategy_identity: dict
    fingerprint: str
    provenance: ProvenanceBundle

    @property
    def metadata(self):
        from .metadata import SemanticRun

        c = self.provenance.context
        return (
            SemanticRun(
                id=identifier("semantic-run", c.run_id, c.operation_id),
                logical_id=c.operation_id,
                created_at=None,
                tenant_id=c.tenant_id,
                run_id=c.run_id,
                operation_id=c.operation_id,
                strategy=self.resolved_config.strategy,
                state="complete",
                budgets={
                    k: v
                    for k, v in self.resolved_config.model_dump().items()
                    if k.startswith("max_") or k == "concurrency"
                    if isinstance(v, (int, float)) and not isinstance(v, bool)
                },
                input_ids=(self.source_document.generation_id,) if self.source_document else (),
                output_ids=(self.chunk_set.generation_id,),
                config_digest=digest(self.resolved_config),
            ),
        )


class BatchResult(Contract):
    index: int
    result: object | None = None
    error: dict | None = None
    provenance: object | None = None


def _sync(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    coro.close()
    raise ValidationFailure("Use the asynchronous method inside a running event loop")


def child_context(parent):
    from uuid import uuid4

    if parent is None:
        return ExecutionContext()
    return parent.model_copy(
        update={
            "run_id": str(uuid4()),
            "parent_run_id": parent.run_id,
            "operation_id": str(uuid4()),
            "attempt_id": str(uuid4()),
        }
    )


class ChunkingClient:
    def __init__(self, config=None, *, registry=None, embeddings=None, sink=None, monitor=None):
        self.config = (
            config if isinstance(config, ChunkConfig) else ChunkConfig.model_validate(config or {})
        )
        self.monitor = monitor
        self.registry = registry or ChunkerRegistry()
        self.embeddings, self.sink = embeddings, sink

    @classmethod
    def from_config(cls, value, **kwargs):
        return cls(ChunkConfig.from_config(value), **kwargs)

    def inspect_capabilities(self):
        return [s.model_dump() for s in self.registry.descriptors()]

    def chunk(self, source, options=None, *, context=None, sink=None, policy=None):
        return _sync(self.achunk(source, options, context=context, sink=sink, policy=policy))

    @instrument("chunk.execute", component="chunking")
    async def achunk(self, source, options=None, *, context=None, sink=None, policy=None):
        config = options or self.config
        if not isinstance(config, ChunkConfig):
            config = ChunkConfig.model_validate(
                config.model_dump() if hasattr(config, "model_dump") else config
            )
        session = AuditSession(context, sink=sink if sink is not None else self.sink)
        session.event("chunk.started", details={"config_digest": digest(config)})
        semantic = None
        item = None
        try:
            document = ChunkDocument.from_document(source)
            if document.provenance is None or not document.provenance.source_objects:
                session._update(
                    completeness="partial", missing_source_ids=(document.source.source_version_id,)
                )
                session.event(
                    "source.upstream_provenance_missing",
                    subject_id=document.source.source_version_id,
                )
            if document.provenance is not None:
                upstream = document.provenance
                session.import_provenance(upstream)
                if any(
                    staged.verification_status == "mismatch" for staged in upstream.staged_objects
                ):
                    from .errors import GovernanceError

                    raise GovernanceError("Staged source verification mismatch")
                bound_sources = [
                    r
                    for r in upstream.source_objects
                    if r.source_version_id == document.source.source_version_id
                    or r.id == document.source.source_version_id
                ]
                bound_ids = {r.id for r in bound_sources}
                if any(
                    r.content_sha256 and r.content_sha256 != document.source.sha256
                    for r in bound_sources
                ) or any(
                    r.source_object_id in bound_ids
                    and r.actual_sha256
                    and r.actual_sha256 != document.source.sha256
                    for r in upstream.staged_objects
                ):
                    from .errors import GovernanceError

                    session.event(
                        "source.verification_failed",
                        details={"reason": "document_capture_digest_mismatch"},
                    )
                    raise GovernanceError("Document source digest differs from its bound capture")
            legacy = config.legacy_options()
            item = RunItem(
                id=identifier(
                    "run-item",
                    session.context.run_id,
                    session.context.operation_id,
                    document.document_id,
                ),
                run_id=session.context.run_id,
                item_id=document.document_id,
                ordinal=0,
                status="complete",
            )
            session.edge(session.context.run_id, item.id, "contains")
            if config.strategy == "semantic":
                if self.embeddings is None:
                    from .errors import CapabilityUnavailableError

                    raise CapabilityUnavailableError(
                        "Semantic strategy requires an embedding provider"
                    )
                # Bound total semantic units before any external disclosure.
                import re

                from .semantic import SemanticChunker

                units = sum(
                    sum(
                        max(
                            1,
                            (len(m.group()) + config.semantic_unit_chars - 1)
                            // config.semantic_unit_chars,
                        )
                        for m in re.finditer(r".+?(?:[.!?](?:\s+|$)|$)", b.text, re.S)
                    )
                    for b in document.blocks
                )
                if units > config.max_semantic_units:
                    from .errors import ResourceLimitError

                    raise ResourceLimitError("Semantic unit budget exceeded")
                semantic = SemanticChunker(
                    self.embeddings,
                    batch_size=config.semantic_batch_size,
                    unit_chars=config.semantic_unit_chars,
                )
                session.checkpoint()
                result = await semantic.chunk(
                    document,
                    legacy,
                    context=context or session.context,
                    policy=policy,
                    sink=session.sink,
                    provenance=session.bundle,
                )
                session.import_provenance(*semantic.provenance_bundles)
                strategy = {
                    "strategy": "semantic",
                    "revision": "native-semantic-v1",
                    "model": getattr(self.embeddings, "capabilities", {}),
                }
            else:
                result = self.registry.chunk(document, legacy)
                strategy = self.registry.strategy_identity(config.strategy)
            if config.strategy == "sentence_window":
                result = self._windows(document, result, config)
            validate_chunk_set(document, result, options=legacy).raise_for_errors()
            observe_items("chunk", result.chunks, monitor=self.monitor)
            fingerprint = digest(
                {"config": config, "strategy": strategy, "generation": result.generation_id}
            )
            session.record(item.model_copy(update={"output_ids": (result.generation_id,)}))
            lookup = {b.block_id: b for b in document.blocks}
            for chunk in result.chunks:
                fp = section_fingerprint(
                    document.source.source_version_id,
                    [
                        {
                            "block_id": s.block_id,
                            "start": s.start,
                            "end": s.end,
                            "text": lookup[s.block_id].text[s.start : s.end],
                        }
                        for s in chunk.spans
                    ],
                )
                session.record(fp)
                session.edge(document.source.source_version_id, chunk.chunk_id, "derived_from")
                session.edge(fp.id, chunk.chunk_id, "fingerprints")
                session.edge(item.id, chunk.chunk_id, "generated")
            session.event(
                "chunk.accepted",
                subject_id=result.generation_id,
                details={
                    "output_digest": digest(result),
                    "chunk_count": len(result.chunks),
                    "fingerprint": fingerprint,
                },
            )
            provenance = session.finish(output_ids=[result.generation_id])
            return ChunkingResult(
                source_document=document,
                chunk_set=result,
                resolved_config=config,
                strategy_identity=strategy,
                fingerprint=fingerprint,
                provenance=provenance,
            )
        except BaseException as exc:
            if semantic is not None and session.bundle.status == "running":
                from .errors import SDKError

                try:
                    session.import_provenance(*semantic.provenance_bundles)
                except SDKError as rejected:
                    # A rejected diagnostic import must not mask the operation's
                    # original error or leave its consumer session running.
                    session.event(
                        "provenance.import.rejected", details={"error_code": rejected.code}
                    )
            if (
                item is not None
                and session.bundle.status == "running"
                and not any(record.id == item.id for record in session.bundle.records)
            ):
                session.record(
                    item.model_copy(
                        update={
                            "status": "failed",
                            "error_code": getattr(exc, "code", type(exc).__name__),
                        }
                    )
                )
            session.fail(exc)
            raise

    def _windows(self, document, result, config):
        lookup = {b.block_id: b for b in document.blocks}
        chunks = []
        for i, chunk in enumerate(result.chunks):
            current = lookup[chunk.spans[0].block_id]
            candidates = result.chunks[
                max(0, i - config.window_sentences) : i + config.window_sentences + 1
            ]
            chosen = []
            for candidate in candidates:
                blocks = [lookup[s.block_id] for s in candidate.spans]
                if any(
                    b.section_path != current.section_path
                    or b.policy_refs != current.policy_refs
                    or (config.respect_page_boundaries and b.page_number != current.page_number)
                    for b in blocks
                ):
                    continue
                chosen.extend(candidate.spans)
            text = "".join(lookup[s.block_id].text[s.start : s.end] for s in chosen)
            chunks.append(
                chunk.model_copy(
                    update={
                        "annotations": {
                            **chunk.annotations,
                            "retrieval_window": {
                                "text": text,
                                "spans": [s.model_dump() for s in chosen],
                                "embedded": False,
                            },
                        }
                    }
                )
            )
        generation = identifier("chunks-window", result.generation_id, config.window_sentences)
        remap = {c.chunk_id: identifier("chunk", generation, c.spans) for c in chunks}
        return result.model_copy(
            update={
                "generation_id": generation,
                "chunks": [
                    c.model_copy(
                        update={
                            "generation_id": generation,
                            "chunk_id": remap[c.chunk_id],
                            "dependencies": [remap[x] for x in c.dependencies],
                        }
                    )
                    for c in chunks
                ],
            }
        )

    async def aiter_chunk(self, sources: Iterable | AsyncIterable, *, context=None, concurrency=2):
        if not 1 <= concurrency <= 64:
            raise ValidationFailure("Batch concurrency must be between 1 and 64")

        async def items():
            if hasattr(sources, "__aiter__"):
                async for source in sources:
                    yield source
            else:
                for source in sources:
                    yield source

        async def one(index, source):
            try:
                child = child_context(context)
                return BatchResult(index=index, result=await self.achunk(source, context=child))
            except Exception as exc:
                return BatchResult(
                    index=index,
                    error=exc.as_dict() if isinstance(exc, SDKError) else {"code": "invalid_input"},
                    provenance=getattr(exc, "provenance", None),
                )

        pending: deque[asyncio.Task[BatchResult]] = deque()
        try:
            index = 0
            async for source in items():
                pending.append(asyncio.create_task(one(index, source)))
                index += 1
                if len(pending) >= concurrency:
                    yield await pending.popleft()
            while pending:
                yield await pending.popleft()
        finally:
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

    def iter_chunk(self, sources, *, context=None, concurrency=2):
        if not 1 <= concurrency <= 64:
            raise ValidationFailure("Batch concurrency must be between 1 and 64")
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            pending: deque[Future[BatchResult]] = deque()

            def one(index, source):
                try:
                    return BatchResult(
                        index=index, result=self.chunk(source, context=child_context(context))
                    )
                except Exception as exc:
                    return BatchResult(
                        index=index,
                        error=exc.as_dict()
                        if isinstance(exc, SDKError)
                        else {"code": "invalid_input"},
                        provenance=getattr(exc, "provenance", None),
                    )

            for index, source in enumerate(sources):
                pending.append(pool.submit(context_callable(one, index, source)))
                if len(pending) >= concurrency:
                    yield pending.popleft().result()
            while pending:
                yield pending.popleft().result()
