"""One-run parser/chunker/embedder composition with exact derivation mappings."""

from dataclasses import dataclass

from chunk_embed.audit import AuditSession, StageAuditSink
from chunk_embed.client import ChunkingClient, _sync
from chunk_embed.identity import digest, identifier
from chunk_embed.provenance import (
    ArtifactVersion,
    DerivationMapping,
    ExecutionContext,
    FingerprintSpan,
    ProcessingDefinition,
)
from monitoring_audit.monitor import instrument

from .client import ParserClient


@dataclass(frozen=True)
class DocumentPipelineResult:
    parsing: object
    chunking: object
    embeddings: object | None
    provenance: object
    fingerprint: str
    schema_version: str = "1.1"


class DocumentPipeline:
    def __init__(self, parser=None, chunking=None, embeddings=None, *, sink=None, monitor=None):
        self.parser, self.chunking, self.embeddings = (
            parser or ParserClient(),
            chunking or ChunkingClient(),
            embeddings,
        )
        self.sink = sink
        self.monitor = monitor

    def process(self, source, **kwargs):
        return _sync(self.aprocess(source, **kwargs))

    @instrument("document.pipeline", component="pipeline")
    async def aprocess(self, source, *, context=None, policy=None, **parse_kwargs):
        context = context or ExecutionContext()
        sink = (
            self.sink
            or self.parser.sink
            or self.chunking.sink
            or (self.embeddings.sink if self.embeddings else None)
        )
        stage_sink = StageAuditSink(sink, context.run_id) if sink else None
        session = None
        try:
            parse_context = context.model_copy(
                update={
                    "operation_id": identifier(
                        "parse-operation", context.run_id, context.operation_id
                    )
                }
            )
            parsed = await self.parser.aparse(
                source, context=parse_context, sink=stage_sink, **parse_kwargs
            )
            chunk_context = context.model_copy(
                update={
                    "operation_id": identifier(
                        "chunk-operation", context.run_id, context.operation_id
                    )
                }
            )
            if self.embeddings:
                from chunk_embed.pipeline import ChunkEmbeddingPipeline

                composed = await ChunkEmbeddingPipeline(
                    self.chunking, self.embeddings, sink=stage_sink
                ).aprocess(parsed.to_chunk_document(), context=chunk_context, policy=policy)
                chunked, embedded, bundle = (
                    composed.chunking,
                    composed.embeddings,
                    composed.provenance,
                )
            else:
                chunked = await self.chunking.achunk(
                    parsed.to_chunk_document(),
                    context=chunk_context,
                    sink=stage_sink,
                    policy=policy,
                )
                embedded, bundle = None, chunked.provenance
            session = AuditSession(
                context,
                bundle=bundle.model_copy(update={"context": context, "status": "running"}),
                sink=sink,
                require_durable=self.parser.config.require_durable_audit
                or bool(self.embeddings and self.embeddings.config.require_durable_audit),
            )
            chunk_definition = ProcessingDefinition(
                id=identifier(
                    "chunk-definition", digest(chunked.resolved_config), chunked.strategy_identity
                ),
                name="chunk",
                implementation_version="chunk-embed-0.1.0",
                config_digest=digest(chunked.resolved_config),
            )
            session.record(chunk_definition)
            session.edge(
                chunk_definition.id, chunked.provenance.context.operation_id, "executed_as"
            )
            session.edge(context.run_id, chunked.provenance.context.operation_id, "contains")
            chunk_artifact = ArtifactVersion(
                id=identifier(
                    "chunk-artifact", chunked.chunk_set.generation_id, digest(chunked.chunk_set)
                ),
                logical_artifact_id=parsed.document.document_id,
                artifact_kind="chunked",
                content_sha256=digest(chunked.chunk_set),
                artifact_schema_version=chunked.chunk_set.schema_version,
                source_version_id=parsed.document.source.source_version_id,
                tenant_id=context.tenant_id,
            )
            session.record(chunk_artifact)
            session.edge(parsed.artifact.id, chunk_artifact.id, "chunked_as")
            by_block = {
                block: section.id for section in parsed.sections for block in section.block_ids
            }
            for chunk in chunked.chunk_set.chunks:
                mapping = DerivationMapping(
                    id=identifier("chunk-mapping", context.run_id, chunk.chunk_id),
                    run_id=context.run_id,
                    operation_id=chunked.provenance.context.operation_id,
                    input_ids=tuple(dict.fromkeys(by_block[s.block_id] for s in chunk.spans)),
                    output_ids=(chunk.chunk_id,),
                    transformation="chunk",
                    spans=tuple(
                        FingerprintSpan(block_id=s.block_id, start=s.start, end=s.end)
                        for s in chunk.spans
                    ),
                    evidence_refs=tuple(chunk.evidence_refs),
                )
                session.record(mapping)
                session.edge(chunk_artifact.id, chunk.chunk_id, "contains")
                for section in mapping.input_ids:
                    session.edge(section, chunk.chunk_id, "chunked_as")
                for span in chunk.spans:
                    session.edge(span.block_id, chunk.chunk_id, "sliced_as")
            outputs = [chunk_artifact.id]
            if embedded:
                # Vector payload belongs to the result artifact, never to the audit metadata.
                vectors_digest = digest(
                    {
                        "items": embedded.items,
                        "vectors": embedded.vectors,
                        "profile": dict(embedded.profile),
                    }
                )
                artifact = ArtifactVersion(
                    id=identifier("embedding-artifact", vectors_digest),
                    logical_artifact_id=parsed.document.document_id,
                    artifact_kind="embedded",
                    content_sha256=vectors_digest,
                    source_version_id=parsed.document.source.source_version_id,
                    artifact_schema_version=embedded.schema_version,
                    tenant_id=context.tenant_id,
                )
                embed_definition = ProcessingDefinition(
                    id=identifier("embedding-definition", dict(embedded.profile)),
                    name="embed",
                    implementation_version="chunk-embed-0.1.0",
                    config_digest=digest(dict(embedded.profile)),
                )
                session.record(embed_definition)
                session.edge(
                    embed_definition.id, embedded.provenance.context.operation_id, "executed_as"
                )
                session.edge(context.run_id, embedded.provenance.context.operation_id, "contains")
                session.record(artifact)
                session.edge(chunk_artifact.id, artifact.id, "embedded_as")
                for item in embedded.items:
                    session.edge(item["embedding_id"], artifact.id, "materialized_in")
                outputs = [artifact.id]
            fingerprint = digest(
                {
                    "parse": parsed.fingerprint,
                    "chunk": chunked.fingerprint,
                    "embedding": dict(embedded.profile) if embedded else None,
                }
            )
            session.event("document_pipeline.accepted", details={"fingerprint": fingerprint})
            result = session.finish(
                status="partial" if parsed.document.quality.status != "complete" else "complete",
                output_ids=outputs,
            )
            return DocumentPipelineResult(parsed, chunked, embedded, result, fingerprint)
        except BaseException as exc:
            if session is None:
                bundle = getattr(exc, "provenance", None)
                if bundle is not None:
                    session = AuditSession(
                        bundle=bundle.model_copy(update={"status": "running"}), sink=sink
                    )
            if session is not None:
                session.fail(exc)
                setattr(exc, "provenance", session.bundle)  # noqa: B010
            raise
