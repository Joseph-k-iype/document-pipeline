"""Bounded metadata-only envelopes for durable workflow activities.

Source content, model prompts and raw model results belong in immutable artifacts.
A workflow refers to one authoritative operation rather than embedding its job.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .artifacts import ArtifactRef

ResourceClass = Literal["native", "layout", "model", "graph", "index", "validation"]
StageName = Literal[
    "process",
    "release",
    "route",
    "route_assist",
    "prepare",
    "extract",
    "integrate",
    "activate",
    "release_seal",
    "release_validate",
    "release_embed",
    "release_project",
    "release_accept",
]


class StageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenant_id: str = Field(min_length=1, max_length=128)
    operation_id: str = Field(min_length=1, max_length=256)
    stage: StageName = "process"
    resource_class: ResourceClass = "native"
    actor_id: str | None = Field(default=None, max_length=128)


class StageReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenant_id: str = Field(min_length=1, max_length=128)
    operation_id: str = Field(min_length=1, max_length=256)
    stage: StageName
    stage_id: str | None = Field(default=None, max_length=256)
    resource_class: ResourceClass | None = None
    next_resource_class: ResourceClass | None = None
    next_stage: StageName | None = None
    state: Literal["complete", "ready", "published", "cancelled", "partial"]
    artifact: ArtifactRef | None = None
    document_id: str | None = Field(default=None, max_length=256)
    document_generation_id: str | None = Field(default=None, max_length=256)
    graph: str | None = Field(default=None, max_length=256)
    index: str | None = Field(default=None, max_length=256)
