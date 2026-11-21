"""Same-run parser/chunker/embedder/extractor composition."""

from dataclasses import dataclass

from chunk_embed.audit import AuditSession, StageAuditSink
from chunk_embed.client import _sync
from chunk_embed.provenance import ExecutionContext

from .identity import identifier


@dataclass(frozen=True)
class ExtractionPipelineResult:
    document_pipeline: object
    extraction: object
    provenance: object


class ExtractionPipeline:
    def __init__(self, *, extraction, document_pipeline=None, sink=None):
        self.extraction, self.document_pipeline, self.sink = extraction, document_pipeline, sink

    def process(self, source, **kwargs):
        return _sync(self.aprocess(source, **kwargs))

    async def aprocess(
        self, source, *, context=None, policy=None, ontology=None, class_uris=None, **parse_kwargs
    ):
        from document_parser import DocumentPipeline

        context = context or ExecutionContext(tenant_id="local")
        sink = self.sink or self.extraction.sink
        stage_sink = StageAuditSink(sink, context.run_id) if sink else None
        pipeline = self.document_pipeline or DocumentPipeline()
        session = AuditSession(context, sink=sink)
        try:
            # Construct a composition with a nonterminal persistence sink; never mutate injected clients.
            composed = DocumentPipeline(
                pipeline.parser, pipeline.chunking, pipeline.embeddings, sink=stage_sink
            )
            upstream = await composed.aprocess(source, context=context, **parse_kwargs)
            stage = context.model_copy(
                update={
                    "operation_id": identifier(
                        "extract-operation", context.run_id, context.operation_id
                    )
                }
            )
            result = await self.extraction.aextract(
                upstream,
                context=stage,
                policy=policy,
                ontology=ontology,
                class_uris=class_uris,
                sink=stage_sink,
            )
            session.import_provenance(result.provenance)
            return ExtractionPipelineResult(
                upstream, result, session.finish(status=result.state, output_ids=[result.id])
            )
        except BaseException as exc:
            session.fail(exc)
            raise
