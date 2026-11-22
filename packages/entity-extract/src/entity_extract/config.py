"""Explicit, bounded extraction configuration."""

import json
import tomllib
from pathlib import Path
from typing import Literal

from chunk_embed.contracts import Contract
from pydantic import Field


class ExtractionConfig(Contract):
    strategy: str = "agentic_deep"
    ontology_mode: Literal["guidance", "strict"] = "guidance"
    window_chars: int = Field(default=10000, ge=128, le=20000)
    window_bytes: int = Field(default=40000, ge=4)
    max_document_chars: int = Field(default=128000, gt=0)
    max_document_bytes: int = Field(default=512000, gt=0)
    max_windows: int = Field(default=64, ge=1, le=256)
    concurrency: int = Field(default=2, ge=1, le=8)
    deadline_seconds: float = Field(default=300, gt=0)
    request_timeout_seconds: float = Field(default=60, gt=0)
    max_tool_actions: int = Field(default=256, ge=1, le=1024)
    max_calls: int = Field(default=128, ge=1)
    max_attempts: int = Field(default=2, ge=1, le=4)
    max_repairs: int = Field(default=1, ge=0, le=3)
    max_input_codepoints: int = Field(default=64000, gt=0)
    max_input_bytes: int = Field(default=256000, gt=0)
    response_reserve_chars: int = Field(default=8000, ge=0)
    allow_partial: bool = False
    max_candidates: int = Field(default=200, ge=1, le=2000)
    model: str | None = None
    response_model_aliases: tuple[str, ...] = ()
    prompt_revision: str = "source-claims-v2"
    structured_context_chars: int = Field(default=12000, ge=1000, le=32000)

    @classmethod
    def from_file(cls, path):
        p = Path(path)
        if p.suffix == ".toml":
            value = tomllib.loads(p.read_text())
        elif p.suffix in {".yaml", ".yml"}:
            import yaml

            value = yaml.safe_load(p.read_text())
        else:
            value = json.loads(p.read_text())
        return cls.model_validate(value.get("extraction", value))
