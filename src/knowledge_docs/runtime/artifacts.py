import os
import re
import uuid
from pathlib import Path
from typing import Protocol

from pydantic import Field

from ..contracts import Contract
from ..errors import EvidenceIntegrityError, ResourceLimitError, SecurityPolicyError
from ..identity import digest


class ArtifactRef(Contract):
    key: str
    uri: str
    sha256: str
    size: int = Field(ge=0)
    content_type: str = "application/octet-stream"
    version: str | None = None


class ArtifactStore(Protocol):
    def put(
        self,
        payload: bytes,
        *,
        tenant_id: str,
        kind: str,
        content_type: str = "application/octet-stream",
    ) -> ArtifactRef: ...
    def get(self, ref: ArtifactRef) -> bytes: ...
    def delete(self, ref: ArtifactRef) -> None: ...


def safe_component(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value) or value in (".", ".."):
        raise SecurityPolicyError("Invalid storage namespace")
    return value


def _deletion_key(ref: ArtifactRef, *, remote: bool) -> list[str]:
    """Reject arbitrary paths/URIs before any destructive filesystem operation."""
    if not isinstance(ref.key, str) or not isinstance(ref.sha256, str):
        raise SecurityPolicyError("Artifact deletion requires a valid committed reference")
    parts = ref.key.split("/")
    if len(parts) != (4 if remote else 3):
        raise SecurityPolicyError("Artifact deletion key does not match this store's namespace")
    safe_component(parts[0])
    safe_component(parts[1])
    if not re.fullmatch(r"[0-9a-f]{64}", parts[2]) or parts[2] != ref.sha256:
        raise EvidenceIntegrityError("Artifact deletion key differs from its committed digest")
    if remote and not re.fullmatch(r"[0-9a-f]{32}", parts[3]):
        raise SecurityPolicyError("Artifact deletion requires its immutable object identity")
    if ref.version is not None:
        raise SecurityPolicyError("This store cannot delete an unqualified historical version")
    return parts


class LocalArtifactStore:
    def __init__(self, root: str | Path, max_bytes: int = 200 * 1024 * 1024):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.max_bytes = max_bytes

    def _path(self, key):
        path = (self.root / key).resolve()
        if not path.is_relative_to(self.root):
            raise SecurityPolicyError("Artifact path leaves configured storage root")
        return path

    def put(
        self,
        payload: bytes,
        *,
        tenant_id: str,
        kind: str,
        content_type: str = "application/octet-stream",
    ) -> ArtifactRef:
        if len(payload) > self.max_bytes:
            raise ResourceLimitError("Artifact exceeds configured byte budget")
        sha = digest(payload)
        key = f"{safe_component(tenant_id)}/{safe_component(kind)}/{sha}"
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            if digest(path.read_bytes()) != sha:
                raise EvidenceIntegrityError("Immutable artifact was altered")
        else:
            temp = path.with_name(f".{sha}.{uuid.uuid4().hex}.tmp")
            try:
                with temp.open("xb") as stream:
                    stream.write(payload)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temp, path)
            finally:
                temp.unlink(missing_ok=True)
        return ArtifactRef(
            key=key, uri=path.as_uri(), sha256=sha, size=len(payload), content_type=content_type
        )

    def get(self, ref: ArtifactRef) -> bytes:
        path = self._path(ref.key)
        if path.stat().st_size > self.max_bytes:
            raise ResourceLimitError("Artifact exceeds configured byte budget")
        payload = path.read_bytes()
        if len(payload) != ref.size or digest(payload) != ref.sha256:
            raise EvidenceIntegrityError("Artifact checksum does not match committed manifest")
        return payload

    def delete(self, ref: ArtifactRef) -> None:
        """Delete one verified immutable artifact; absent objects are successful.

        Authorization and live-reference reachability belong to the caller.
        A URI supplied by a manifest is validated, never used as a delete target.
        """
        parts = _deletion_key(ref, remote=False)
        expected = self.root.joinpath(*parts)
        try:
            path = self._path(ref.key)
        except (RuntimeError, OSError) as exc:
            raise SecurityPolicyError("Artifact deletion path cannot be resolved safely") from exc
        if path != expected or ref.uri != expected.as_uri():
            raise SecurityPolicyError(
                "Artifact deletion reference leaves its configured tenant namespace"
            )
        try:
            self.get(ref)
        except FileNotFoundError:
            return
        path.unlink(missing_ok=True)


class FsspecArtifactStore:
    """Explicitly configured S3, GCS or custom fsspec backend, no implicit fetching.

    Writes use unique immutable keys and verify bytes before returning a manifest.
    No distributed transaction or atomic object rename is assumed.
    """

    def __init__(
        self,
        base_uri: str,
        *,
        storage_options: dict | None = None,
        max_bytes: int = 200 * 1024 * 1024,
    ):
        import fsspec

        if base_uri.startswith(("gs://", "gcs://")):
            # Pin the qualified flat-object HTTP profile. Newer gcsfs defaults
            # to experimental HNS/gRPC discovery, which may bypass a supplied
            # HTTP emulator endpoint. HNS needs its own adapter qualification.
            from gcsfs.core import GCSFileSystem

            self.fs = GCSFileSystem(**(storage_options or {}))
            self.base = self.fs._strip_protocol(base_uri)
        else:
            self.fs, self.base = fsspec.core.url_to_fs(base_uri, **(storage_options or {}))
        self.base = self.base.rstrip("/")
        self.base_uri = base_uri.rstrip("/")
        self.max_bytes = max_bytes

    def _path(self, key):
        if key.startswith("/") or any(p in ("", ".", "..") for p in key.split("/")):
            raise SecurityPolicyError("Invalid artifact key")
        return f"{self.base}/{key}"

    def put(
        self,
        payload: bytes,
        *,
        tenant_id: str,
        kind: str,
        content_type: str = "application/octet-stream",
    ) -> ArtifactRef:
        if len(payload) > self.max_bytes:
            raise ResourceLimitError("Artifact exceeds configured byte budget")
        sha = digest(payload)
        key = f"{safe_component(tenant_id)}/{safe_component(kind)}/{sha}/{uuid.uuid4().hex}"
        path = self._path(key)
        self.fs.makedirs(path.rsplit("/", 1)[0], exist_ok=True)
        with self.fs.open(path, "wb") as stream:
            stream.write(payload)
        ref = ArtifactRef(
            key=key,
            uri=f"{self.base_uri}/{key}",
            sha256=sha,
            size=len(payload),
            content_type=content_type,
        )
        self.get(ref)
        return ref

    def get(self, ref: ArtifactRef) -> bytes:
        with self.fs.open(self._path(ref.key), "rb") as stream:
            payload = stream.read(self.max_bytes + 1)
        if len(payload) > self.max_bytes:
            raise ResourceLimitError("Artifact exceeds configured byte budget")
        if len(payload) != ref.size or digest(payload) != ref.sha256:
            raise EvidenceIntegrityError("Remote artifact failed verification")
        return payload

    def delete(self, ref: ArtifactRef) -> None:
        _deletion_key(ref, remote=True)
        if ref.uri != f"{self.base_uri}/{ref.key}":
            raise SecurityPolicyError(
                "Artifact deletion reference belongs to another configured store"
            )
        path = self._path(ref.key)
        protocol = self.fs.protocol
        protocols = (protocol,) if isinstance(protocol, str) else protocol
        if any(name in ("file", "local") for name in protocols):
            # fsspec's local backend follows directory symlinks. Apply the same
            # namespace confinement as LocalArtifactStore before delegating rm.
            base = Path(self.base).resolve()
            expected = base.joinpath(*ref.key.split("/"))
            try:
                resolved = Path(path).resolve()
            except (RuntimeError, OSError) as exc:
                raise SecurityPolicyError(
                    "Artifact deletion path cannot be resolved safely"
                ) from exc
            if resolved != expected:
                raise SecurityPolicyError("Artifact deletion path redirects to another namespace")
        try:
            self.get(ref)
            self.fs.rm(path, recursive=False)
        except FileNotFoundError:
            return
