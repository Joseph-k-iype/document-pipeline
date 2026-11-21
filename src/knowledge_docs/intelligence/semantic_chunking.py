"""Legacy async interface to the independent source-preserving semantic planner."""

from chunk_embed.contracts import ChunkOptions as NativeOptions
from chunk_embed.errors import SDKError
from chunk_embed.semantic import SemanticChunker as _SemanticChunker

from ..contracts import ChunkSet
from ..errors import EvidenceIntegrityError


class SemanticChunker(_SemanticChunker):
    async def chunk(self, document, options, *, context, policy=None, sink=None, provenance=None):
        try:
            result = await super().chunk(
                document,
                NativeOptions.model_validate(options.model_dump()),
                context=context,
                policy=policy,
                sink=sink,
                provenance=provenance,
            )
            return ChunkSet.model_validate(result.model_dump())
        except SDKError as exc:
            raise EvidenceIntegrityError(str(exc), details=exc.details) from exc
