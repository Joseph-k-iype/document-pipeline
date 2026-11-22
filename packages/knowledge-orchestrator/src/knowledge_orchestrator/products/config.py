"""Explicit product configuration; credentials stay in the host environment."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from entity_extract.ontology.product_schema import ProductSchema
from pydantic import BaseModel, ConfigDict, Field, model_validator


class CompletionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: Literal["openrouter", "gateway"] = "openrouter"
    model: str = Field(min_length=1)
    base_url: str | None = None
    api_key_env: str = "OPENROUTER_API_KEY"
    max_output_tokens: int = Field(default=12000, gt=0)


class KnowledgeProductConfig(BaseModel):
    """Model and extraction settings, separate from source identities and consent."""

    model_config = ConfigDict(extra="forbid")
    completion: CompletionConfig
    embedding: dict
    quote_grounding: bool = True
    invalid_candidates: Literal["raise", "omit"] = "omit"
    extraction: dict = Field(default_factory=dict)
    parser: dict = Field(default_factory=dict)
    automatic_review: dict | None = None
    grounding: dict = Field(default_factory=dict)
    semantic_reference: dict | None = None
    product_schema: ProductSchema = Field(default_factory=ProductSchema)
    max_provider_attempts: int = Field(default=256, gt=0)
    deadline_seconds: float = Field(default=1800, gt=0)

    @model_validator(mode="after")
    def flat_embedding_config(self):
        if self.semantic_reference is not None:
            from entity_extract.structured.evaluation import ReferenceCase

            sources = self.semantic_reference.get("sources")
            if not isinstance(sources, dict) or not sources:
                raise ValueError("Semantic reference requires nonempty sources")
            for sha, source in sources.items():
                if (
                    not isinstance(sha, str)
                    or len(sha) != 64
                    or any(c not in "0123456789abcdef" for c in sha)
                ):
                    raise ValueError("Semantic reference source must be a SHA256")
                if not source.get("cases"):
                    raise ValueError("Semantic reference cases must be nonempty")
                cases = [ReferenceCase.model_validate(c) for c in source["cases"]]
                if len({c.id for c in cases}) != len(cases):
                    raise ValueError("Semantic reference case identities must be unique")
        if "embedding" in self.embedding or "api_key" in self.embedding:
            raise ValueError("Embedding settings must be flat and use api_key_env")
        if not self.embedding.get("model") or not self.embedding.get("api_key_env"):
            raise ValueError("Explicit embedding model and api_key_env are required")
        if set(self.grounding) - {"max_entities", "max_assertions"}:
            raise ValueError("Unknown grounding generation setting")
        if any(
            isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 200
            for v in self.grounding.values()
        ):
            raise ValueError("Grounding generation limits must be integers from 1 to 200")
        return self

    @classmethod
    def from_env(cls, env_file: str | Path | None = None):
        """Read OpenRouter settings; optionally parse an explicit .env as data.

        Existing process variables take precedence. Only the credential variable
        is installed into the process environment for the SDK HTTP providers.
        The input file is never executed or modified. Credentials never enter the
        returned configuration. This explicit helper requires python-dotenv.
        """
        values = {}
        if env_file is not None:
            from dotenv import dotenv_values

            path = Path(env_file)
            if not path.is_file():
                raise ValueError("Explicit environment file does not exist")
            values.update({k: v for k, v in dotenv_values(path).items() if v is not None})
        values.update(os.environ)
        for key in ("OPENROUTER_MODEL", "OPENROUTER_EMBEDDING_MODEL"):
            if not values.get(key):
                raise ValueError(f"Set {key} explicitly")
        if values.get("OPENROUTER_API_KEY"):
            os.environ.setdefault("OPENROUTER_API_KEY", values["OPENROUTER_API_KEY"])
        embedding = {
            "provider": "openrouter",
            "model": values["OPENROUTER_EMBEDDING_MODEL"],
            "api_key_env": "OPENROUTER_API_KEY",
            "max_attempts": 2,
            "deadline_seconds": 180,
        }
        if embedding["model"] == "openai/text-embedding-3-small":
            embedding["response_model_aliases"] = {
                "openai/text-embedding-3-small": ("text-embedding-3-small",)
            }
        if values.get("OPENROUTER_EMBEDDING_DIMENSIONS"):
            embedding["dimensions"] = int(values["OPENROUTER_EMBEDDING_DIMENSIONS"])
        return cls(
            max_provider_attempts=1024,
            deadline_seconds=2400,
            completion=CompletionConfig(model=values["OPENROUTER_MODEL"], max_output_tokens=8192),
            embedding=embedding,
            parser={
                "engine": "pymupdf",
                "strategy": "layout",
                "profiles": [{"engine": "pymupdf"}],
                "require_qualified": False,
                "allow_partial": True,
                "preserve_math_scripts": True,
                "recover_native_glyphs": True,
                "ocr_images": True,
            },
            automatic_review=None,
            quote_grounding=False,
            grounding={},
            extraction={
                "max_document_chars": 256000,
                "max_document_bytes": 1024000,
                "max_windows": 128,
                "strategy": "structured",
                "window_chars": 6000,
                "window_bytes": 24000,
                "request_timeout_seconds": 180,
                "deadline_seconds": 1800,
                "max_calls": 768,
                "concurrency": 4,
                "max_input_codepoints": 128000,
                "max_input_bytes": 512000,
                "max_attempts": 2,
                "max_repairs": 2,
            },
        )
