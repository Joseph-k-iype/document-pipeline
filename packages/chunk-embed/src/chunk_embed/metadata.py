"""Shared semantic-operation metadata; no vector payload or downstream SDK dependency."""

import math
import re
from collections.abc import Mapping
from types import MappingProxyType
from typing import Literal

from pydantic import Field, field_serializer, field_validator, model_validator

from .provenance import MetadataRecord
from .related import attach_metadata as attach_metadata


class LifecycleRecord(MetadataRecord):
    @field_validator("budgets", "usage", check_fields=False)
    @classmethod
    def measurements(cls, value):
        if len(value) > 128 or any(
            not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,63}", k)
            or re.search(r"password|secret|credential|authorization|api.?key", k, re.I)
            or isinstance(v, bool)
            or not isinstance(v, (int, float))
            or not math.isfinite(v)
            or v < 0
            for k, v in value.items()
        ):
            raise ValueError("Run measurements require bounded nonnegative numeric values")
        return MappingProxyType(dict(value))

    @field_serializer("budgets", "usage", check_fields=False)
    def serialize_measurements(self, value):
        return dict(value)

    logical_id: str | None = None
    revision: int = Field(default=1, ge=1)
    previous_id: str | None = None

    @model_validator(mode="after")
    def identity(self):
        if self.logical_id is None:
            object.__setattr__(self, "logical_id", self.id)
        if (self.revision == 1) != (self.previous_id is None):
            raise ValueError("revisions after the first require a predecessor")
        return self


class SemanticRun(LifecycleRecord):
    record_type: Literal["semantic_run"] = "semantic_run"
    strategy: str
    state: Literal["running", "complete", "partial", "failed", "cancelled"] = "running"
    input_ids: tuple[str, ...] = ()
    output_ids: tuple[str, ...] = ()
    config_digest: str | None = None
    profile_id: str | None = None
    calls: int = Field(default=0, ge=0)
    budgets: Mapping[str, int | float] = Field(default_factory=dict)
    usage: Mapping[str, int | float] = Field(default_factory=dict)


class ChunkVector(LifecycleRecord):
    record_type: Literal["chunk_vector"] = "chunk_vector"
    chunk_id: str
    document_generation_id: str | None = None
    profile_id: str
    dimensions: int = Field(gt=0)
    input_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    vector_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    storage_state: Literal["returned_only", "materialized"] = "returned_only"
    artifact_ref: str | None = None
    receipt_ref: str | None = None

    @model_validator(mode="after")
    def materialized(self):
        if self.storage_state == "materialized" and not (self.artifact_ref and self.receipt_ref):
            raise ValueError("materialized vectors require an artifact and observed receipt")
        return self
