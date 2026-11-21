"""Compatibility bridge to the independently installable chunk-embed algorithms."""

from chunk_embed.chunking import NATIVE_CHUNKER_REVISION as NATIVE_CHUNKER_REVISION
from chunk_embed.chunking import _segments as _native_segments
from chunk_embed.chunking import chunk_document as _chunk_document
from chunk_embed.contracts import ChunkOptions as NativeOptions
from chunk_embed.errors import SDKError

from .contracts import ChunkSet
from .errors import CapabilityUnavailableError, EvidenceIntegrityError


def _segments(text, limit, byte_limit):
    try:
        return _native_segments(text, limit, byte_limit)
    except SDKError as exc:
        raise EvidenceIntegrityError(str(exc), details=exc.details) from exc


def chunk_document(document, options, **kwargs):
    try:
        result = _chunk_document(
            document, NativeOptions.model_validate(options.model_dump()), **kwargs
        )
        if options.strategy == "sentence_window":
            from chunk_embed.client import ChunkConfig, ChunkingClient

            result = ChunkingClient()._windows(
                document, result, ChunkConfig(**options.model_dump())
            )
        return ChunkSet.model_validate(result.model_dump())
    except SDKError as exc:
        error = (
            CapabilityUnavailableError
            if exc.code == "capability_unavailable"
            else EvidenceIntegrityError
        )
        raise error(str(exc), details=exc.details) from exc
