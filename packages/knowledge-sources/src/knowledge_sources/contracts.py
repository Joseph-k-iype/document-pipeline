"""Immutable metadata contracts; no connector credentials or source bodies."""

from __future__ import annotations

import hashlib
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


def fingerprint(value) -> str:
    if isinstance(value, bytes):
        return hashlib.sha256(value).hexdigest()
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


class Contract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    schema_version: str = "1.0"


class SyncContext(Contract):
    tenant_id: str = Field(min_length=1, max_length=128)
    actor_id: str = Field(min_length=1, max_length=128)
    workspace_id: str = Field(default="default", min_length=1)
    corpus_id: str = Field(default="default", min_length=1)
    policy_revision: str = Field(default="trusted-host-v1", min_length=1)


class SourceRegistration(Contract):
    id: str = Field(min_length=1, max_length=128)
    kind: Literal["filesystem", "s3"]
    location: str = Field(min_length=1)
    prefix: str = ""
    revision: str = Field(default="1", min_length=1)
    enabled: bool = True

    @model_validator(mode="after")
    def scope(self):
        if self.kind == "filesystem" and (self.prefix or not self.location.startswith("/")):
            raise ValueError("Filesystem registration needs an absolute root and no prefix")
        if self.kind == "s3" and ("/" in self.location or ":" in self.location):
            raise ValueError("S3 location must be a bucket name, not an endpoint or URI")
        return self

    @property
    def scope_fingerprint(self) -> str:
        return fingerprint([self.kind, self.location, self.prefix])


class SyncLimits(Contract):
    max_entries: int = Field(default=100, ge=1, le=10000)
    max_source_bytes: int = Field(default=50 * 1024 * 1024, ge=1)
    max_capture_bytes: int = Field(default=200 * 1024 * 1024, ge=1)
    max_seconds: float = Field(default=30, gt=0, le=3600)
    lease_seconds: float = Field(default=120, gt=0, le=7200)


class SourceArtifact(Contract):
    key: str = Field(min_length=1)
    tenant_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: int = Field(ge=0)


class SourceEntry(Contract):
    key: str
    revision: str
    size_bytes: int = Field(ge=0)
    media_type: str | None = None
    version_id: str | None = None


class ListingPage(Contract):
    entries: tuple[SourceEntry, ...] = ()
    directories: tuple[str, ...] = ()
    cursor: str | None = None
    complete: bool = True


class SourceChangeEvent(Contract):
    id: str
    tenant_id: str
    source_id: str
    sequence: int = Field(ge=1)
    key: str
    document_id: str
    lifecycle_id: str
    version: int = Field(ge=1)
    action: Literal["added", "updated", "deleted", "revoked"]
    content_changed: bool = True
    artifact: SourceArtifact | None = None
    previous_artifact: SourceArtifact | None = None
    upstream_revision: str | None = None
    media_type: str | None = None
    registration_revision: str
    workspace_id: str = "default"
    corpus_id: str = "default"
    policy_revision: str = "trusted-host-v1"

    @model_validator(mode="after")
    def evidence(self):
        if self.action in ("added", "updated") and self.artifact is None:
            raise ValueError("Content changes require acknowledged captured artifacts")
        return self

    def source_record(self):
        from chunk_embed.provenance import SourceRecord

        return SourceRecord(
            id=fingerprint([self.id, "source-record"]),
            created_at=None,
            tenant_id=self.tenant_id,
            workspace_id=self.workspace_id,
            corpus_id=self.corpus_id,
            source_id=self.source_id,
            logical_record_id=self.document_id,
            record_version_id=fingerprint([self.lifecycle_id, self.version]),
            kind="file",
            namespace=self.workspace_id,
            upstream_revision=self.upstream_revision,
            checkpoint_ref=self.id,
        )


class SyncReport(Contract):
    source_id: str
    scan_id: str | None
    state: Literal["partial", "complete", "disabled"]
    inventory_complete: bool = False
    events: tuple[SourceChangeEvent, ...] = ()
    failures: tuple[dict, ...] = ()
    observed: int = 0
    captured_bytes: int = 0
    durability: Literal["memory", "durable"] = "memory"
    continuation: bool = False


class SyncCheckpoint(Contract):
    source_id: str
    scan_id: str
    phase: Literal["listing", "reconcile", "complete"]
    sequence: int
    registration_revision: str
