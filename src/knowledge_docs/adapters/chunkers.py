"""Compatibility registration for the qualified standalone range planners."""

import importlib as importlib
from importlib import metadata as metadata

from chunk_embed.contracts import ChunkOptions as NativeOptions
from chunk_embed.errors import SDKError
from chunk_embed.library import LibraryChunker as _LibraryChunker
from chunk_embed.library import register_library_chunkers as _register

from ..contracts import ChunkSet
from ..errors import CapabilityUnavailableError, EvidenceIntegrityError, ValidationFailure


def _translate(exc):
    types = {
        "capability_unavailable": CapabilityUnavailableError,
        "evidence_integrity": EvidenceIntegrityError,
        "validation_failed": ValidationFailure,
    }
    return types.get(exc.code, ValidationFailure)(str(exc), details=exc.details)


class LibraryChunker(_LibraryChunker):
    def cache_identity(self):
        try:
            return super().cache_identity()
        except SDKError as exc:
            raise _translate(exc) from exc

    def __call__(self, document, options):
        try:
            return ChunkSet.model_validate(
                super()
                .__call__(document, NativeOptions.model_validate(options.model_dump()))
                .model_dump()
            )
        except SDKError as exc:
            raise _translate(exc) from exc


def register_library_chunkers(registry, names):
    from chunk_embed.strategies import ChunkerRegistry

    from ..strategies import ChunkStrategy

    temp = ChunkerRegistry()
    try:
        _register(temp, names)
    except SDKError as exc:
        raise _translate(exc) from exc
    for descriptor in temp.descriptors():
        if descriptor.id in names:
            registry.register(
                ChunkStrategy.model_validate(descriptor.model_dump()), LibraryChunker(descriptor.id)
            )
