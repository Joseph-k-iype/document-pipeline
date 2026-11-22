"""Content-addressed capture with bounded streaming and tenant-isolated reads."""

from __future__ import annotations

import hashlib
import io
import os
import tempfile
from pathlib import Path

from .contracts import SourceArtifact, fingerprint


def _copy(chunks, stream, max_bytes):
    size, digest = 0, hashlib.sha256()
    for chunk in chunks:
        if not isinstance(chunk, bytes):
            raise TypeError("Capture chunks must be bytes")
        size += len(chunk)
        if size > max_bytes:
            raise ValueError("Source exceeds capture byte budget")
        digest.update(chunk)
        stream.write(chunk)
    return digest.hexdigest(), size


def _ref(tenant, sha, size):
    return SourceArtifact(
        key=f"{fingerprint(tenant)}/{sha}",
        tenant_fingerprint=fingerprint(tenant),
        sha256=sha,
        size_bytes=size,
    )


def _validate(ref, tenant):
    ref = SourceArtifact.model_validate(ref)
    if (
        ref.tenant_fingerprint != fingerprint(tenant)
        or ref.key != f"{fingerprint(tenant)}/{ref.sha256}"
    ):
        raise PermissionError("Artifact scope mismatch")
    return ref


def _verify(data, ref):
    if len(data) != ref.size_bytes or fingerprint(data) != ref.sha256:
        raise ValueError("Captured artifact integrity mismatch")
    return data


class MemoryArtifactStore:
    durable = False

    def __init__(self):
        self._items = {}

    def put_stream(self, chunks, *, tenant_id, max_bytes):
        stream = io.BytesIO()
        sha, size = _copy(chunks, stream, max_bytes)
        ref = _ref(tenant_id, sha, size)
        self._items[ref.key] = stream.getvalue()
        return ref

    def read(self, ref, *, tenant_id):
        ref = _validate(ref, tenant_id)
        return _verify(self._items[ref.key], ref)


class FileArtifactStore:
    durable = True

    def __init__(self, directory):
        self.directory = Path(directory).absolute()

    def put_stream(self, chunks, *, tenant_id, max_bytes):
        folder = self.directory / fingerprint(tenant_id)
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        descriptor, temporary = tempfile.mkstemp(prefix=".capture-", dir=folder)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                sha, size = _copy(chunks, stream, max_bytes)
                stream.flush()
                os.fsync(stream.fileno())
            target = folder / sha
            os.replace(temporary, target)
            directory_fd = os.open(folder, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
            return _ref(tenant_id, sha, size)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def read(self, ref, *, tenant_id):
        ref = _validate(ref, tenant_id)
        with (self.directory / ref.key).open("rb") as stream:
            data = stream.read(ref.size_bytes + 1)
        return _verify(data, ref)
