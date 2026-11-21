"""Immutable, content-free audit contracts."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any, Literal, NoReturn
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .metadata import sanitize_metadata

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@\-]{0,255}$")


class _FrozenDict(dict):
    def _blocked(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise TypeError("audit attributes are immutable")

    __setitem__ = __delitem__ = clear = pop = popitem = setdefault = update = _blocked
    __ior__ = _blocked


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return _FrozenDict({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, (tuple, list)):
        return tuple(_freeze(item) for item in value)
    return value


class AuditContext(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", validate_default=True)
    tenant_id: str | None = None
    actor_id: str | None = None
    ingestion_id: str | None = None
    run_id: str | None = None
    operation_id: str | None = None
    attempt_id: str | None = None
    batch_id: str | None = None
    item_id: str | None = None
    trace_id: str | None = None
    span_id: str | None = None
    policy_revision: str | None = None
    config_revision: str | None = None
    emitter: str = "monitoring-audit"

    @field_validator("*")
    @classmethod
    def safe_identifier(cls, value: str | None) -> str | None:
        if value is not None and not _ID.fullmatch(value):
            raise ValueError("identity must be an opaque bounded identifier")
        return value


class AuditRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", validate_default=True)
    schema_version: Literal["1.0"] = "1.0"
    event_id: str = Field(default_factory=lambda: str(uuid4()))
    event_name: str
    action: str
    target_ref: str | None = None
    target_type: str | None = None
    outcome: Literal["success", "failure", "denied", "cancelled", "unknown"] = "unknown"
    reason_code: str | None = None
    context: AuditContext = Field(default_factory=AuditContext)
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    observed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    attributes: dict[str, Any] = Field(default_factory=dict)

    @field_validator("event_id")
    @classmethod
    def valid_uuid(cls, value: str) -> str:
        return str(UUID(value))

    @field_validator("event_name", "action", "target_ref", "target_type", "reason_code")
    @classmethod
    def safe_identifier(cls, value: str | None) -> str | None:
        return AuditContext.safe_identifier(value)

    @field_validator("occurred_at", "observed_at")
    @classmethod
    def aware_timestamp(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("audit timestamps must include a timezone")
        return value.astimezone(UTC)

    @field_validator("attributes", mode="after")
    @classmethod
    def safe_attributes(cls, value: dict[str, Any]) -> dict[str, Any]:
        return _freeze(sanitize_metadata(value))
