"""Bounded, fail-closed metadata sanitization shared by all destinations."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from typing import Any

_SENSITIVE = re.compile(
    r"(^|[_.\-])(text|content|prompt|completion|vector|embedding|password|passwd|secret|"
    r"token|authorization|credential|cookie|body|path|filename|exception|message|url|uri|"
    r"api_key|apikey|raw|query|source)([_.\-]|$)",
    re.IGNORECASE,
)
_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9_.\-]{0,127}$")
_MODEL = re.compile(r"^[A-Za-z0-9_.:\-]+(/[A-Za-z0-9_.:\-]+)?$")
_UNSAFE_VALUE = re.compile(
    r"(?:https?://|file://|[/\\]|[?&][^=\s]+=?|\b(?:bearer|basic)\s|\b(?:password|passwd|secret|token|api[_-]?key)\s*[:=]\s*\S+|\bsk-[A-Za-z0-9])",
    re.I,
)
_DROP = object()
_TOKEN_MEASUREMENTS = frozenset(
    {
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "usage_input_tokens",
        "usage_output_tokens",
        "usage_total_tokens",
        "token_count",
    }
)


def sanitize_metadata(
    values: Mapping[str, Any] | None,
    *,
    allowed_keys: Any = None,
    max_fields: int = 32,
    max_depth: int = 4,
    max_sequence: int = 128,
    max_string: int = 1024,
    max_bytes: int = 8192,
) -> dict[str, Any]:
    """Return a JSON-safe copy, dropping unsafe fields and reporting redaction counts.

    Limits apply while traversing rather than after copying arbitrary input. Allowlisting
    narrows permissible keys; it never permits sensitive keys or free-form bodies.
    """
    if not isinstance(values, Mapping):
        return {}
    if min(max_fields, max_depth, max_sequence, max_string, max_bytes) <= 0:
        return {}
    allowed = frozenset(allowed_keys) if allowed_keys is not None else None
    budget = [max_bytes]
    seen: set[int] = set()

    def visit(value: Any, depth: int) -> Any:
        if depth > max_depth or budget[0] <= 0:
            return _DROP
        if value is None or isinstance(value, (bool, int)):
            if isinstance(value, int) and value.bit_length() > 128:
                return _DROP
            budget[0] -= 8
            return value
        if isinstance(value, float):
            budget[0] -= 24
            return value if math.isfinite(value) else _DROP
        if isinstance(value, str):
            if len(value) > max_string or _UNSAFE_VALUE.search(value):
                return _DROP
            size = len(value.encode("utf-8")) + 2
            if size > budget[0]:
                return _DROP
            budget[0] -= size
            return value
        if isinstance(value, Mapping):
            if id(value) in seen:
                return _DROP
            seen.add(id(value))
            output: dict[str, Any] = {}
            prior_redacted = value.get("redacted_fields", 0)
            dropped = (
                min(prior_redacted, 1_000_000)
                if type(prior_redacted) is int and prior_redacted >= 0
                else 0
            )
            for index, (key, item) in enumerate(value.items()):
                if index >= max_fields:
                    dropped += 1
                    break
                if key == "redacted_fields":
                    continue
                if key in _TOKEN_MEASUREMENTS and (type(item) is not int or item < 0):
                    dropped += 1
                    continue
                if (
                    not isinstance(key, str)
                    or not _KEY.fullmatch(key)
                    or (_SENSITIVE.search(key) and key not in _TOKEN_MEASUREMENTS)
                    or (depth == 0 and allowed is not None and key not in allowed)
                ):
                    dropped += 1
                    continue
                budget[0] -= len(key) + 4
                if (
                    key == "model"
                    and isinstance(item, str)
                    and len(item) <= min(256, max_string)
                    and _MODEL.fullmatch(item)
                    and len(item) + 2 <= budget[0]
                ):
                    clean = item
                    budget[0] -= len(item) + 2
                else:
                    clean = visit(item, depth + 1)
                if clean is _DROP:
                    dropped += 1
                else:
                    output[key] = clean
            if dropped:
                output["redacted_fields"] = dropped
            seen.remove(id(value))
            return output
        if isinstance(value, (list, tuple)):
            if id(value) in seen:
                return _DROP
            seen.add(id(value))
            result = []
            for index, item in enumerate(value):
                if index >= max_sequence:
                    break
                clean = visit(item, depth + 1)
                if clean is not _DROP:
                    result.append(clean)
            seen.remove(id(value))
            return result
        return _DROP

    result = visit(values, 0)
    if not isinstance(result, dict):
        return {}
    # Serialized framing and escaping also count toward the destination bound.
    while len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()) > max_bytes:
        keys = [key for key in result if key != "redacted_fields"]
        if not keys:
            return {}
        result.pop(keys[-1])
        result["redacted_fields"] = result.get("redacted_fields", 0) + 1
    return result
