"""Composition of source-preserving chunking and independently governed embeddings."""

from dataclasses import dataclass

from monitoring_audit.monitor import instrument

from .audit import AuditSession, StageAuditSink
from .client import BatchResult, ChunkingClient, _sync, child_context
from .embeddings import EmbeddingInput
from .identity import digest, identifier
from .provenance import ExecutionContext


@dataclass(frozen=True)
class PipelineResult:
    chunking: object
    embeddings: object
    provenance: object
    fingerprint: str
    schema_version: str = "1.0"


_StageSink = StageAuditSink


class ChunkEmbeddingPipeline:
    def __init__(self, chunking=None, embeddings=None, *, sink=None, monitor=None):
        if embeddings is None:
            raise ValueError("An embedding client is required")
        self.chunking, self.embeddings = chunking or ChunkingClient(), embeddings
        self.sink = sink
        self.monitor = monitor

    def process(self, source, *, context=None, policy=None):
        return _sync(self.aprocess(source, context=context, policy=policy))

    @instrument("chunk_embedding.pipeline", component="pipeline")
    async def aprocess(self, source, *, context=None, policy=None):
        context = context or ExecutionContext()
        sink = self.sink or self.embeddings.sink or self.chunking.sink
        stage_sink = _StageSink(sink, context.run_id) if sink else None
        chunk_context = context.model_copy(
            update={
                "operation_id": identifier("chunk-operation", context.run_id, context.operation_id)
            }
        )
        embed_context = context.model_copy(
            update={
                "operation_id": identifier("embed-operation", context.run_id, context.operation_id)
            }
        )
        try:
            chunked = await self.chunking.achunk(
                source, context=chunk_context, sink=stage_sink, policy=policy
            )
            inputs = [
                EmbeddingInput(
                    text=c.embedding_text,
                    input_id=c.chunk_id,
                    run_item_id=identifier(
                        "run-item", chunk_context.run_id, chunk_context.operation_id, c.document_id
                    ),
                    source_version_id=c.source_version_id,
                    chunk_id=c.chunk_id,
                    document_generation_id=chunked.chunk_set.document_generation_id,
                    spans=tuple(s.model_dump() for s in c.spans),
                    refs=tuple(c.evidence_refs),
                    provenance=chunked.provenance,
                )
                for c in chunked.chunk_set.chunks
            ]
            embedded = await self.embeddings.aembed_documents(
                inputs, context=embed_context, policy=policy, sink=stage_sink
            )
            # Child stages retained all provenance; final acceptance closes only the outer run.
            bundle = embedded.provenance.model_copy(
                update={
                    "context": context,
                    "status": "running",
                }
            )
            session = AuditSession(
                context,
                sink=sink,
                bundle=bundle,
                require_durable=self.embeddings.config.require_durable_audit,
            )
            session.import_provenance(chunked.provenance)
            for chunk, item in zip(chunked.chunk_set.chunks, embedded.items, strict=True):
                session.edge(chunk.chunk_id, item["embedding_id"], "embedded_as")
            fingerprint = digest(
                {"chunking": chunked.fingerprint, "embedding_profile": dict(embedded.profile)}
            )
            session.event("pipeline.accepted", details={"fingerprint": fingerprint})
            provenance = session.finish(output_ids=[i["embedding_id"] for i in embedded.items])
            return PipelineResult(chunked, embedded, provenance, fingerprint)
        except BaseException as exc:
            bundle = getattr(exc, "provenance", None)
            if bundle is not None and sink:
                session = AuditSession(
                    bundle=bundle.model_copy(update={"status": "running"}), sink=sink
                )
                session.fail(exc)
            raise

    async def aiter_process(self, sources, *, context=None, policy=None, concurrency=2):
        import asyncio
        from collections import deque

        if not 1 <= concurrency <= 64:
            raise ValueError("Batch concurrency must be between 1 and 64")

        async def one(index, source):
            child = child_context(context)
            try:
                return BatchResult(
                    index=index, result=await self.aprocess(source, context=child, policy=policy)
                )
            except Exception as exc:
                return BatchResult(
                    index=index,
                    error={"code": getattr(exc, "code", "processing_failed")},
                    provenance=getattr(exc, "provenance", None),
                )

        pending: deque[asyncio.Task[BatchResult]] = deque()
        try:
            for index, source in enumerate(sources):
                pending.append(asyncio.create_task(one(index, source)))
                if len(pending) >= concurrency:
                    yield await pending.popleft()
            while pending:
                yield await pending.popleft()
        finally:
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

    def iter_process(self, sources, *, context=None, policy=None):
        for index, source in enumerate(sources):
            try:
                yield BatchResult(
                    index=index,
                    result=self.process(source, context=child_context(context), policy=policy),
                )
            except Exception as exc:
                yield BatchResult(
                    index=index,
                    error={"code": getattr(exc, "code", "processing_failed")},
                    provenance=getattr(exc, "provenance", None),
                )
