"""Side-effect-free configuration with explicit > file > environment > defaults."""

from __future__ import annotations

import json
import os
import tomllib
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .errors import CapabilityUnavailableError, MetadataError


class RuleConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    name: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.-]+$")
    measurement: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.-]+$")
    threshold: float = Field(ge=0, allow_inf_nan=False)
    severity: Literal["warning", "error"] = "warning"


class OTLPConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    protocol: Literal["grpc", "http/protobuf"] | None = None
    endpoint: str | None = Field(default=None, max_length=2048)
    traces_endpoint: str | None = Field(default=None, max_length=2048)
    metrics_endpoint: str | None = Field(default=None, max_length=2048)
    logs_endpoint: str | None = Field(default=None, max_length=2048)
    headers_env: str | None = Field(default=None, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    certificate_file: str | None = Field(default=None, repr=False, max_length=4096)
    client_key_file: str | None = Field(default=None, repr=False, max_length=4096)
    client_certificate_file: str | None = Field(default=None, repr=False, max_length=4096)
    compression: Literal["gzip", "none"] | None = None

    @field_validator("endpoint", "traces_endpoint", "metrics_endpoint", "logs_endpoint")
    @classmethod
    def safe_endpoint(cls, value):
        if value is not None:
            parsed = urlsplit(value)
            if (
                parsed.scheme not in ("http", "https")
                or not parsed.hostname
                or parsed.username
                or parsed.password
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError("OTLP endpoint must be HTTP(S) without credentials or queries")
        return value


class MonitoringAuditConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    otlp: OTLPConfig = Field(default_factory=OTLPConfig)
    metrics_transport: Literal["otlp", "prometheus"] = "otlp"
    tracing: bool = True
    metrics: bool = True
    logs: bool = True
    components: tuple[str, ...] = ()
    page_spans: bool = True
    chunk_spans: bool = True
    page_span_limit: int = Field(default=1000, ge=0, le=1_000_000)
    chunk_span_limit: int = Field(default=1000, ge=0, le=1_000_000)
    metadata_allowlist: tuple[str, ...] = ()
    rules: tuple[RuleConfig, ...] = ()
    experimental_genai: bool = False
    service_name: str = Field(default="uslayer", min_length=1, max_length=128)
    service_version: str = Field(default="0.1.0", min_length=1, max_length=128)
    environment: str = Field(default="development", min_length=1, max_length=128)
    export_timeout_seconds: float = Field(default=5.0, gt=0, le=300, allow_inf_nan=False)
    audit_timeout_seconds: float = Field(default=5.0, gt=0, le=300, allow_inf_nan=False)

    @classmethod
    def _environment(cls) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for field in cls.model_fields:
            raw = os.getenv(f"MA_{field.upper()}")
            if raw is None:
                continue
            try:
                values[field] = json.loads(raw)
            except (ValueError, TypeError):
                values[field] = raw
        return values

    @classmethod
    def from_env(cls, **overrides: Any) -> MonitoringAuditConfig:
        return cls.model_validate({**cls._environment(), **overrides})

    @classmethod
    def from_file(cls, path: str | Path, **overrides: Any) -> MonitoringAuditConfig:
        location = Path(path)
        # Avoid unbounded configuration reads; no content appears in errors.
        if location.stat().st_size > 1_048_576:
            raise MetadataError("configuration exceeds size limit")
        suffix = location.suffix.lower()
        if suffix == ".json":
            data = json.loads(location.read_text())
        elif suffix == ".toml":
            data = tomllib.loads(location.read_text())
        elif suffix in {".yaml", ".yml"}:
            try:
                import yaml
            except ImportError:
                raise CapabilityUnavailableError("install monitoring-audit[yaml]") from None
            data = yaml.safe_load(location.read_text())
        else:
            raise MetadataError("unsupported configuration format")
        if not isinstance(data, dict):
            raise MetadataError("configuration must be an object")
        return cls.model_validate({**cls._environment(), **data, **overrides})
