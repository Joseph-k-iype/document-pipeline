"""Immutable, finite, versioned contracts and canonical content fingerprints."""

from __future__ import annotations

import hashlib
import json
import math
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, model_validator


def new_id() -> str:
    return str(uuid4())


def utc_now() -> datetime:
    return datetime.now(UTC)


class FrozenDict(dict):
    def _blocked(self, *args, **kwargs):
        raise TypeError("Contract mappings are immutable")

    __setitem__ = __delitem__ = clear = pop = popitem = setdefault = update = _blocked
    __ior__ = _blocked


class FrozenList(list):
    def _blocked(self, *args, **kwargs):
        raise TypeError("Contract sequences are immutable")

    __setitem__ = __delitem__ = append = clear = extend = insert = pop = remove = _blocked
    reverse = sort = __iadd__ = __imul__ = _blocked


def freeze(value):
    if isinstance(value, dict):
        return FrozenDict({k: freeze(v) for k, v in value.items()})
    if isinstance(value, list):
        return FrozenList(freeze(v) for v in value)
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Numeric values must be finite")
    return value


class Contract(BaseModel):
    model_config = ConfigDict(
        frozen=True, extra="forbid", allow_inf_nan=False, validate_default=True
    )
    schema_version: str = "1.0"

    @model_validator(mode="after")
    def immutable_fields(self):
        for name in type(self).model_fields:
            value = getattr(self, name)
            if isinstance(value, datetime):
                if value.utcoffset() is None:
                    raise ValueError("Timestamps must include a timezone")
                value = value.astimezone(UTC)
            object.__setattr__(self, name, freeze(value))
        return self


def canonical(value: Any) -> bytes:
    def encode(item):
        if isinstance(item, BaseModel):
            return item.model_dump(mode="json")
        if isinstance(item, datetime):
            return item.isoformat()
        raise TypeError(f"Not canonical JSON: {type(item).__name__}")

    return json.dumps(
        value,
        default=encode,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def content_id(kind: str, value: Any) -> str:
    return f"{kind}:{digest(value)}"
