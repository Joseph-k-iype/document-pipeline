"""Compatibility validator for existing provenance bytes and schema behavior.

New monitoring/audit records use the stricter metadata policy. This profile exists
only to avoid silently rewriting accepted historical provenance contracts.
"""

import json
import re
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

_SENSITIVE = re.compile(
    r"(^|_)(password|passwd|secret|token|credential|authorization|cookie|api_key|"
    r"request_body|response_body|raw|text|content|vector|embedding|prompt)(_|$)",
    re.I,
)
_RESERVED = {
    "ingestion_id",
    "run_id",
    "operation_id",
    "attempt_id",
    "tenant_id",
    "workspace_id",
    "corpus_id",
    "actor_id",
    "policy_id",
    "schema_version",
}
_CREDENTIAL_VALUE = re.compile(
    r"(?:\b(?:Bearer|Basic)\s+\S+)|"
    r"(?:\b(?:password|secret|token|api[_-]?key)\s*[:=]\s*\S+)|"
    r"(?:://[^/\s:@]+:[^/@\s]+@)",
    re.I,
)


def _check_scalar(value: Any) -> None:
    if isinstance(value, str) and _CREDENTIAL_VALUE.search(value):
        raise ValueError("credentials cannot enter provenance metadata")


def _safe_mapping(value: Mapping[str, Any] | None, *, annotations: bool = False) -> Mapping:
    """Bound extension data and reject common routes for accidental payload logging."""
    if value is None:
        value = {}
    if not isinstance(value, Mapping) or len(value) > 32:
        raise ValueError("metadata must be a mapping with at most 32 entries")
    result: dict[str, Any] = {}
    for key, item in value.items():
        if (
            not isinstance(key, str)
            or len(key) > 64
            or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]*", key)
        ):
            raise ValueError("metadata keys must be bounded identifiers")
        normalized = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", key)
        normalized = re.sub(r"[.\-]", "_", normalized).lower()
        if _SENSITIVE.search(normalized) or (annotations and normalized in _RESERVED):
            raise ValueError("metadata cannot contain payloads, credentials, or reserved fields")
        if isinstance(item, Mapping) and not annotations:
            result[key] = _safe_mapping(item)
        elif isinstance(item, (tuple, list)) and not annotations:
            if len(item) > 128 or any(
                not isinstance(v, (str, int, float, bool, type(None))) for v in item
            ):
                raise ValueError("metadata sequences must contain bounded scalar references")
            if any(isinstance(v, str) and len(v) > 1024 for v in item):
                raise ValueError("metadata values are too large")
            for entry in item:
                _check_scalar(entry)
            result[key] = tuple(item)
        elif isinstance(item, (str, int, float, bool, type(None))):
            _check_scalar(item)
            if isinstance(item, str) and len(item) > 1024:
                raise ValueError("metadata values are too large")
            result[key] = item
        else:
            raise ValueError("metadata values must be bounded scalar references")
    if len(json.dumps(_thaw(result), allow_nan=False).encode()) > 8192:
        raise ValueError("metadata exceeds 8192 bytes")
    return MappingProxyType(result)


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw(item) for item in value]
    return value
