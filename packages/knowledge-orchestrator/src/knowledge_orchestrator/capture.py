"""Protected artifact bodies and explicit capture manifests, separate from telemetry."""

from __future__ import annotations

import base64
import dataclasses
import fnmatch
import json
import os
import re
import threading
import time
from collections.abc import Mapping
from datetime import date, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from .contracts import ArtifactRef, CapturePolicy, digest, uid


class CaptureError(RuntimeError):
    code = "capture_failed"
    capture_record: dict | None = None


def plain(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return plain(value.model_dump(mode="python"))
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: plain(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, bytes):
        return {"$bytes": base64.b64encode(value).decode("ascii")}
    if isinstance(value, Mapping):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [plain(v) for v in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise TypeError(f"Unsupported artifact value type: {type(value).__name__}")


def encode(value: Any) -> bytes:
    return json.dumps(
        plain(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def decode(data: bytes):
    def restore(item):
        if isinstance(item, dict):
            if set(item) == {"$bytes"}:
                return base64.b64decode(item["$bytes"], validate=True)
            return {k: restore(v) for k, v in item.items()}
        if isinstance(item, list):
            return [restore(v) for v in item]
        return item

    return restore(json.loads(data))


class MemoryArtifactStore:
    durable = False

    def __init__(self, *, clock=time.time):
        self.clock = clock
        self._items: dict[tuple[str, str], tuple[ArtifactRef, bytes]] = {}
        self._lock = threading.RLock()

    def put(
        self,
        data: bytes,
        *,
        tenant_id: str,
        kind: str,
        media_type="application/json",
        expires_at=None,
        redacted=False,
        original_sha256=None,
    ) -> ArtifactRef:
        ref = ArtifactRef(
            id=uid(),
            sha256=digest(data),
            size_bytes=len(data),
            kind=kind,
            media_type=media_type,
            expires_at=expires_at,
            redacted=redacted,
            original_sha256=original_sha256,
        )
        with self._lock:
            self._items[tenant_id, ref.id] = (ref, bytes(data))
        return ref

    def get(self, ref: ArtifactRef, *, tenant_id: str) -> bytes:
        ref = ArtifactRef.model_validate(ref)
        with self._lock:
            stored, data = self._items[tenant_id, ref.id]
        if stored.expires_at is not None and stored.expires_at <= self.clock():
            raise FileNotFoundError("Artifact expired")
        if stored.sha256 != ref.sha256 or digest(data) != ref.sha256:
            raise CaptureError("Artifact integrity mismatch")
        return data

    def delete(self, ref: ArtifactRef, *, tenant_id: str):
        ref = ArtifactRef.model_validate(ref)
        with self._lock:
            self._items.pop((tenant_id, ref.id), None)


class FileArtifactStore:
    """Private local artifact directory. Metadata expiry is authoritative on reads."""

    durable = True

    def __init__(self, directory, *, clock=time.time):
        self.directory = Path(directory).resolve()
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.clock = clock

    def _path(self, tenant_id, id):
        if not re.fullmatch(r"[0-9a-f-]{36}", id):
            raise ValueError("Invalid artifact identity")
        return self.directory / digest(tenant_id) / id

    @staticmethod
    def _write(path, data):
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())

    def put(
        self,
        data,
        *,
        tenant_id,
        kind,
        media_type="application/json",
        expires_at=None,
        redacted=False,
        original_sha256=None,
    ):
        ref = ArtifactRef(
            id=uid(),
            sha256=digest(data),
            size_bytes=len(data),
            kind=kind,
            media_type=media_type,
            expires_at=expires_at,
            redacted=redacted,
            original_sha256=original_sha256,
        )
        path = self._path(tenant_id, ref.id)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._write(path, data)
        self._write(path.with_suffix(".json"), ref.model_dump_json().encode())
        descriptor = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        return ref

    def get(self, ref, *, tenant_id):
        ref = ArtifactRef.model_validate(ref)
        path = self._path(tenant_id, ref.id)
        stored = ArtifactRef.model_validate_json(path.with_suffix(".json").read_bytes())
        if stored.expires_at is not None and stored.expires_at <= self.clock():
            raise FileNotFoundError("Artifact expired")
        data = path.read_bytes()
        if ref.sha256 != stored.sha256 or digest(data) != stored.sha256:
            raise CaptureError("Artifact integrity mismatch")
        return data

    def delete(self, ref, *, tenant_id):
        path = self._path(tenant_id, ArtifactRef.model_validate(ref).id)
        path.unlink(missing_ok=True)
        path.with_suffix(".json").unlink(missing_ok=True)


class CaptureSession:
    def __init__(self, store, policy: CapturePolicy, *, tenant_id):
        self.store, self.policy, self.tenant_id = store, policy, tenant_id
        self.manifest: list[dict] = []

    def required(self, kind):
        return any(
            fnmatch.fnmatchcase(kind, p) or kind.split(".")[0] == p for p in self.policy.required
        )

    def capture(self, kind, value, **metadata):
        record = {"id": uid(), "kind": kind, **metadata}
        excluded = self.policy.mode == "metadata" or any(
            fnmatch.fnmatchcase(kind, p) for p in self.policy.exclude
        )
        if excluded:
            record.update(status="excluded", artifact=None)
        else:
            try:
                original = value if isinstance(value, bytes) else encode(value)
                retained, redacted = original, False
                redactable = not isinstance(value, bytes) or kind.startswith(
                    ("request.http", "response.http")
                )
                if self.policy.redact_fields and redactable:
                    structured = json.loads(value) if isinstance(value, bytes) else plain(value)

                    def redact(item):
                        nonlocal redacted
                        if isinstance(item, dict):
                            result = {}
                            for k, v in item.items():
                                if k in self.policy.redact_fields:
                                    result[k], redacted = "[REDACTED]", True
                                else:
                                    result[k] = redact(v)
                            return result
                        if isinstance(item, list):
                            return [redact(v) for v in item]
                        return item

                    retained = encode(redact(structured))
                if len(retained) > self.policy.max_artifact_bytes:
                    raise CaptureError("Artifact exceeds configured capture bound")
                expiry = (
                    time.time() + self.policy.retention_seconds
                    if self.policy.retention_seconds
                    else None
                )
                ref = self.store.put(
                    retained,
                    tenant_id=self.tenant_id,
                    kind=kind,
                    media_type="application/octet-stream"
                    if isinstance(value, bytes)
                    else "application/json",
                    expires_at=expiry,
                    redacted=redacted,
                    original_sha256=digest(original) if redacted else None,
                )
                # Persistence acknowledgement is distinct from a caller's intent to save.
                if digest(self.store.get(ref, tenant_id=self.tenant_id)) != ref.sha256:
                    raise CaptureError("Artifact acknowledgement mismatch")
                record.update(status="retained", artifact=ref)
            except Exception as exc:
                record.update(status="failed", artifact=None, error_code=type(exc).__name__)
        self.manifest.append(record)
        if record["status"] != "retained" and self.required(kind):
            error = CaptureError(f"Required capture missing: {kind}")
            error.capture_record = record
            raise error
        return record

    def load(self, ref):
        ref = ArtifactRef.model_validate(ref)
        data = self.store.get(ref, tenant_id=self.tenant_id)
        return data if ref.media_type == "application/octet-stream" else decode(data)
