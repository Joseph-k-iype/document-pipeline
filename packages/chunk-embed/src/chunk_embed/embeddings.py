"""Governed, bounded native HTTP embeddings with explicit representation identity.

Use ``from_config``/``afrom_config`` for automatic advisory model discovery.
Constructing directly deliberately does not perform network I/O. Unknown vector
size is pinned atomically from the first accepted real embedding operation.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import random
import time
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from queue import Queue
from threading import RLock, Thread
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

from monitoring_audit.attempts import bound_timeout, capture_payload, provider_attempt
from monitoring_audit.monitor import context_callable, current_operation, get_monitor, instrument

from .cache import CacheEntry, cache_key
from .errors import (
    ConfigurationError,
    GovernanceError,
    ProviderError,
    ResourceLimitError,
    ValidationFailure,
)
from .governance import GovernancePolicy
from .identity import digest, identifier

if TYPE_CHECKING:
    from .audit import AuditSink
    from .operations import EmbeddingOperation
    from .provenance import ExecutionContext


@dataclass(frozen=True)
class EmbeddingConfig:
    provider: str = "openrouter"
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = field(default=None, repr=False, compare=False)
    api_key_env: str | None = None
    dimensions: int | None = None
    model_revision: str | None = None
    batch_size: int = 8
    concurrency: int = 2
    max_request_chars: int = 48_000
    max_request_bytes: int = 192_000
    max_item_chars: int | None = None
    max_item_bytes: int | None = None
    deadline_seconds: float = 60.0
    max_attempts: int | None = None
    input_type_mapping: Mapping[str, str] = field(default_factory=dict)
    supported_parameters: tuple[str, ...] | None = None
    response_model_aliases: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    output_transforms: tuple[str, ...] = ()
    require_durable_audit: bool = False

    def __post_init__(self):
        provider = {
            "litellm": "gateway",
            "openai_compatible": "gateway",
            "litellm_gateway": "gateway",
        }.get(self.provider, self.provider)
        if provider not in ("openrouter", "gateway"):
            raise ConfigurationError("Unsupported embedding provider", stage="initialization")
        object.__setattr__(self, "provider", provider)
        base_url = self.base_url or (
            "https://openrouter.ai/api/v1" if provider == "openrouter" else None
        )
        if not base_url or not isinstance(base_url, str):
            raise ConfigurationError("Gateway base_url is required", stage="initialization")
        parsed = urlsplit(base_url)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.netloc
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ConfigurationError("Invalid embedding endpoint", stage="initialization")
        object.__setattr__(self, "base_url", base_url.rstrip("/"))
        model = self.model or (
            "openai/text-embedding-3-small" if provider == "openrouter" else None
        )
        if not isinstance(model, str) or not model.strip() or len(model) > 512:
            raise ConfigurationError("Gateway model is required", stage="initialization")
        object.__setattr__(self, "model", model)
        if self.api_key_env:
            if self.api_key is not None:
                raise ConfigurationError(
                    "Configure only one credential source", stage="initialization"
                )
            value = os.getenv(self.api_key_env)
            if not value:
                raise ConfigurationError(
                    "Embedding credential environment variable is unavailable",
                    stage="initialization",
                )
            object.__setattr__(self, "api_key", value)
        if self.api_key is not None and (
            not isinstance(self.api_key, str) or not self.api_key.strip()
        ):
            raise ConfigurationError("Invalid embedding credential", stage="initialization")
        for name in (
            "dimensions",
            "batch_size",
            "concurrency",
            "max_request_chars",
            "max_request_bytes",
            "max_item_chars",
            "max_item_bytes",
            "max_attempts",
        ):
            value = getattr(self, name)
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 1
            ):
                raise ConfigurationError(
                    "Embedding integer limits must be positive",
                    stage="initialization",
                    details={"field": name},
                )
        if (
            not isinstance(self.deadline_seconds, (int, float))
            or isinstance(self.deadline_seconds, bool)
            or not math.isfinite(self.deadline_seconds)
            or self.deadline_seconds <= 0
        ):
            raise ConfigurationError("Embedding deadline must be positive", stage="initialization")
        if self.max_attempts is None:
            object.__setattr__(self, "max_attempts", 2 if provider == "openrouter" else 1)
        mapping = dict(self.input_type_mapping)
        if any(
            k not in ("document", "query") or not isinstance(v, str) or not v
            for k, v in mapping.items()
        ):
            raise ConfigurationError("Invalid input_type mapping", stage="initialization")
        if self.supported_parameters is not None:
            supported = tuple(self.supported_parameters)
            required = {"input_type"} if mapping else set()
            if self.dimensions is not None:
                required.add("dimensions")
            if not required.issubset(supported):
                raise ConfigurationError(
                    "Configured parameter unsupported by selected model", stage="initialization"
                )
            object.__setattr__(self, "supported_parameters", supported)
        transforms = tuple(self.output_transforms)
        if any(t != "l2_normalize" for t in transforms) or len(set(transforms)) != len(transforms):
            raise ConfigurationError("Unsupported output transform", stage="initialization")
        object.__setattr__(self, "output_transforms", transforms)
        object.__setattr__(self, "input_type_mapping", MappingProxyType(mapping))
        aliases = {
            k: (v,) if isinstance(v, str) else tuple(v)
            for k, v in self.response_model_aliases.items()
        }
        if any(
            not isinstance(k, str) or not all(isinstance(a, str) for a in v)
            for k, v in aliases.items()
        ):
            raise ConfigurationError("Invalid response model aliases", stage="initialization")
        object.__setattr__(self, "response_model_aliases", MappingProxyType(aliases))

    @classmethod
    def from_dict(cls, value):
        if not isinstance(value, Mapping):
            raise ConfigurationError(
                "Embedding configuration must be a mapping", stage="initialization"
            )
        value = dict(value)
        if "embedding" in value:
            value = value["embedding"]
        if not isinstance(value, Mapping):
            raise ConfigurationError(
                "Embedding configuration must be a mapping", stage="initialization"
            )
        unknown = set(value) - set(cls.__dataclass_fields__)
        if unknown:
            raise ConfigurationError(
                "Unknown embedding configuration fields",
                stage="initialization",
                details={"fields": sorted(unknown)},
            )
        try:
            return cls(**value)
        except ConfigurationError:
            raise
        except (TypeError, ValueError):
            raise ConfigurationError(
                "Invalid embedding configuration", stage="initialization"
            ) from None

    @classmethod
    def from_file(cls, path):
        try:
            with Path(path).open(encoding="utf-8") as stream:
                if str(path).lower().endswith(".json"):
                    value = json.load(stream)
                elif str(path).lower().endswith(".toml"):
                    import tomllib

                    value = tomllib.loads(stream.read())
                else:
                    import yaml

                    value = yaml.safe_load(stream)
        except (OSError, ValueError, TypeError):
            raise ConfigurationError(
                "Cannot read embedding configuration", stage="initialization"
            ) from None
        return cls.from_dict(value)


@dataclass(frozen=True)
class EmbeddingInput:
    text: str = field(repr=False)
    input_id: str | None = None
    run_item_id: str | None = None
    source_object_version_id: str | None = None
    source_version_id: str | None = None
    chunk_id: str | None = None
    spans: tuple[Any, ...] = ()
    refs: tuple[Any, ...] = ()
    provenance: Any = field(default=None, repr=False, compare=False)
    document_generation_id: str | None = None


@dataclass(frozen=True)
class EmbeddingProfile(Mapping):
    provider: str
    endpoint: str
    model: str
    reported_model: str | None
    dimensions: int | None
    purpose: str
    requested_revision: str | None = None
    reported_revision: str | None = None
    input_type: str | None = None
    output_transforms: tuple[str, ...] = ()
    revision_status: str = "unknown"

    def __getitem__(self, name):
        if name not in self.__dataclass_fields__:
            raise KeyError(name)
        return getattr(self, name)

    def __iter__(self):
        return iter(self.__dataclass_fields__)

    def __len__(self):
        return len(self.__dataclass_fields__)

    @property
    def profile_id(self):
        return identifier("embedding_profile", dict(self))


@dataclass
class EmbeddingResult:
    vectors: list[list[float]]
    model: str
    reported_model: str | None
    dimensions: int | None
    usage: dict[str, int | float]
    profile: Any
    provenance: Any
    items: list[dict[str, Any]]
    schema_version: str = "1.0"
    resolved_config: dict[str, Any] = field(default_factory=dict)
    representation_fingerprint: str | None = None

    @property
    def metadata(self):
        from .metadata import ChunkVector, SemanticRun

        c = self.provenance.context
        profile_id = self.representation_fingerprint or digest(dict(self.profile))
        records: list[SemanticRun | ChunkVector] = [
            SemanticRun(
                id=identifier("semantic-run", c.run_id, c.operation_id),
                logical_id=c.operation_id,
                created_at=None,
                tenant_id=c.tenant_id,
                run_id=c.run_id,
                operation_id=c.operation_id,
                strategy="embedding",
                state="complete",
                budgets={
                    k: v
                    for k, v in self.resolved_config.items()
                    if k.startswith("max_") or k in {"concurrency", "deadline_seconds"}
                    if isinstance(v, (int, float)) and not isinstance(v, bool)
                },
                usage=dict(self.usage),
                profile_id=profile_id,
                output_ids=tuple(i["embedding_id"] for i in self.items),
                calls=sum(
                    r.record_type == "external_service_call"
                    and r.status == "intent"
                    and r.run_id == c.run_id
                    and r.operation_id == c.operation_id
                    for r in self.provenance.records
                ),
            )
        ]
        for item, vector in zip(self.items, self.vectors, strict=True):
            if not item.get("chunk_id"):
                continue  # Query/anonymous vectors are not documentary chunk vectors.
            records.append(
                ChunkVector(
                    id=item["embedding_id"],
                    logical_id=item["embedding_id"],
                    created_at=None,
                    chunk_id=item["chunk_id"],
                    document_generation_id=item.get("document_generation_id"),
                    profile_id=profile_id,
                    dimensions=len(vector),
                    input_sha256=item["input_sha256"],
                    vector_sha256=digest(vector),
                    tenant_id=c.tenant_id,
                    run_id=c.run_id,
                    operation_id=c.operation_id,
                )
            )
        return tuple(records)

    def record_materialization(
        self, embedding_id, *, artifact_ref, receipt_ref, actual_sha256, context=None
    ):
        from .metadata import ChunkVector

        record = next(
            (r for r in self.metadata if isinstance(r, ChunkVector) and r.id == embedding_id), None
        )
        if record is None or record.vector_sha256 != actual_sha256:
            raise ValueError("Vector materialization checksum or identity differs")
        from .provenance import ExecutionContext

        context = context or ExecutionContext(
            tenant_id=record.tenant_id, parent_run_id=record.run_id
        )
        if context.tenant_id != record.tenant_id or context.run_id == record.run_id:
            raise ValueError("Vector materialization requires a separate scoped execution")
        return ChunkVector.model_validate(
            {
                **record.model_dump(),
                "run_id": context.run_id,
                "operation_id": context.operation_id,
                "id": identifier("vector-materialization", embedding_id, artifact_ref, receipt_ref),
                "revision": 2,
                "previous_id": record.id,
                "storage_state": "materialized",
                "artifact_ref": artifact_ref,
                "receipt_ref": receipt_ref,
            }
        )

    def as_envelope(self) -> dict[str, Any]:
        """JSON-ready result; credentials and raw provider payloads are excluded."""
        from pydantic import TypeAdapter

        return TypeAdapter(dict[str, Any]).dump_python(
            {
                "schema_version": self.schema_version,
                "resolved_config": self.resolved_config,
                "representation_fingerprint": self.representation_fingerprint,
                "profile": dict(self.profile),
                "vectors": self.vectors,
                "metadata": [r.model_dump(mode="json") for r in self.metadata],
                "items": self.items,
                "provenance": self.provenance.model_dump(mode="json"),
            },
            mode="json",
        )


class EmbeddingClient:
    def __init__(
        self,
        config=None,
        *,
        provider=None,
        cache=None,
        context=None,
        policy=None,
        sink=None,
        monitor=None,
    ):
        self.config = (
            config
            if isinstance(config, EmbeddingConfig)
            else EmbeddingConfig.from_file(config)
            if isinstance(config, (str, Path))
            else EmbeddingConfig.from_dict(config or {})
        )
        assert self.config.model is not None and self.config.base_url is not None
        self._model: str = self.config.model
        self._endpoint: str = self.config.base_url
        if provider is None:
            from .providers import HTTPProvider

            provider = HTTPProvider(self.config)
        self.provider = provider
        self.cache = cache
        self.context = context
        self._policy_explicit = policy is not None
        self.policy = policy or GovernancePolicy()
        self._initial_policy = self.policy
        self.sink = sink
        self.monitor = monitor
        self._dimensions = self.config.dimensions
        self._lock = RLock()
        self.discovery = None
        self.diagnostics = []
        self.discovery_provenance = None

    @classmethod
    def from_config(cls, config, **kwargs):
        client = cls(config, **kwargs)
        client._discover()
        return client

    @classmethod
    async def afrom_config(cls, config, **kwargs):
        client = cls(config, **kwargs)
        await client._adiscover()
        return client

    @property
    def capabilities(self):
        with self._lock:
            return {
                "embedding_model": self._model,
                "dimensions": self._dimensions,
                "provider": self.config.provider,
                "model_revision": self.config.model_revision,
            }

    def pin_dimensions(self, dimensions: int) -> int:
        """Require an accepted release's dimension without discovery or probes.

        The host must establish the trusted release identity first. New remote
        results continue to pin dimensions only after validated acceptance.
        """
        if isinstance(dimensions, bool) or not isinstance(dimensions, int) or dimensions < 1:
            raise ValidationFailure("Embedding dimensions must be positive", stage="embedding")
        with self._lock:
            if self._dimensions not in (None, dimensions):
                raise ValidationFailure(
                    "Embedding dimensions differ from pinned value", stage="embedding"
                )
            self._dimensions = dimensions
        return dimensions

    def operation(
        self,
        values: list[str | EmbeddingInput] | tuple[str | EmbeddingInput, ...],
        *,
        purpose: Literal["document", "query"] = "document",
        context: ExecutionContext | None = None,
        host_policy: GovernancePolicy | None = None,
        sink: AuditSink | None = None,
    ) -> EmbeddingOperation:
        """Bind exact inputs and trusted host restrictions to one public operation.

        Host policy is explicit application authority, never input metadata.
        Omitted SDK policy can receive host consent; an explicitly configured SDK
        restriction, including denial, remains a floor. No network I/O occurs.
        """
        from .operations import EmbeddingOperation

        policy = self.policy
        if host_policy is not None:
            if not isinstance(host_policy, GovernancePolicy):
                raise ConfigurationError("Host policy must be typed", stage="governance")
            base = self.policy
            explicit = self._policy_explicit or base is not self._initial_policy

            def authorize(**kwargs):
                host_policy.check(
                    **{key: value for key, value in kwargs.items() if key != "policy"}
                )
                return base.authorizer is None or base.authorizer(**kwargs) is True

            policy = replace(
                base,
                remote_processing_consent=base.remote_processing_consent
                if explicit
                else host_policy.remote_processing_consent,
                authorizer=authorize,
                require_trusted_context=True,
                classification=host_policy.classification
                if host_policy.classification is not None
                else base.classification,
                require_durable_audit=base.require_durable_audit
                or host_policy.require_durable_audit,
                cache_scope=digest((base.cache_scope, host_policy.cache_scope))
                if base.cache_scope and host_policy.cache_scope
                else base.cache_scope or host_policy.cache_scope,
                policy_revision=digest({"sdk": base.fingerprint, "host": host_policy.fingerprint}),
            )
        session = self._session(context, sink, policy)
        return EmbeddingOperation(self, values, session.context, purpose, policy, session.sink)

    def _session(self, context=None, sink=None, policy=None):
        from .audit import AuditSession

        policy = policy or self.policy
        if context is None and self.context is not None:
            from .provenance import ExecutionContext, new_id, utc_now

            fields = self.context.model_dump()
            fields.update(
                run_id=new_id(),
                operation_id=new_id(),
                attempt_id=new_id(),
                parent_run_id=self.context.run_id,
                parent_operation_id=self.context.operation_id,
                created_at=utc_now(),
            )
            context = ExecutionContext.model_validate(fields)
        return AuditSession(
            context,
            sink=self.sink if sink is None else sink,
            require_durable=self.config.require_durable_audit or policy.require_durable_audit,
        )

    @instrument("embedding.authorize", component="embedding")
    def _check(self, session, policy, purpose, phase, inputs=()):
        policy.check(
            context=session.context,
            provider=self.config.provider,
            model=self._model,
            purpose=purpose,
            phase=phase,
            inputs=inputs,
        )
        for item in inputs:
            self._verify_staged(item.provenance)

    @staticmethod
    def _verify_staged(bundle):
        if bundle is None:
            return
        records = getattr(bundle, "records", getattr(bundle, "staged_objects", ()))
        if isinstance(records, dict):
            records = records.values()
        for staged in records:
            state = getattr(staged, "verification_state", getattr(staged, "state", None))
            if (
                state in ("mismatch", "failed", "verification_mismatch")
                or getattr(staged, "verification_status", None) == "mismatch"
                or getattr(staged, "expected_sha256", None)
                and getattr(staged, "actual_sha256", None)
                and staged.expected_sha256 != staged.actual_sha256
            ):
                raise GovernanceError(
                    "Upstream staged-object verification mismatch", stage="governance"
                )

    def _remaining(self, deadline):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ResourceLimitError("Embedding operation deadline exceeded", stage="embedding")
        return remaining

    def _delay(self, exception, attempt, deadline):
        retry_after = exception.details.get("retry_after")
        delay = None
        if retry_after is not None:
            try:
                delay = max(0.0, float(retry_after))
            except (TypeError, ValueError):
                try:
                    delay = max(
                        0.0,
                        (parsedate_to_datetime(retry_after) - datetime.now(UTC)).total_seconds(),
                    )
                except (TypeError, ValueError, OverflowError):
                    pass
        if delay is None or not math.isfinite(delay):
            delay = min(2.0, 0.1 * (2 ** (attempt - 1))) * random.uniform(0.5, 1.5)
        if delay >= self._remaining(deadline):
            raise ResourceLimitError(
                "Embedding retry exceeds operation deadline", stage="embedding"
            ) from None
        return delay

    def _intent(self, session, purpose, inputs, attempt, discovery, previous=None):
        from .provenance import ExternalServiceCall, new_id

        metadata = getattr(self.provider, "request_metadata", None)
        request_bytes = (
            metadata(
                texts=[item.text for item in inputs], purpose=purpose, discovery=discovery
            ).get("request_bytes")
            if callable(metadata)
            else None
        )
        with self._lock:
            call = ExternalServiceCall(
                run_id=session.context.run_id,
                operation_id=session.context.operation_id,
                attempt_id=new_id(),
                service=self.config.provider,
                action="model_discovery" if discovery else "embedding",
                model=self._model,
                endpoint_ref=identifier("endpoint", self._endpoint),
                status="intent",
                started_at=datetime.now(UTC),
                input_ids=tuple(item.input_id for item in inputs),
                run_item_ids=tuple(item.run_item_id for item in inputs),
                input_digest=digest([item.text for item in inputs]),
                request_bytes=request_bytes,
                retry_of_call_id=previous.id if previous else None,
                annotations={"purpose": purpose, "input_count": len(inputs), "attempt": attempt},
            )
            session.record(call)
            if previous:
                session.edge(previous.id, call.id, "retries")
            for item in inputs:
                session.edge(item.run_item_id, call.id, "submitted_to")
            session.event(
                "external_service_intent",
                subject_id=call.id,
                details={"purpose": purpose, "input_count": len(inputs), "attempt": attempt},
            )
            session.checkpoint()
        return call

    def _safe_reported_model(self, model):
        allowed = {
            self._model,
            *self.config.response_model_aliases.get(self._model, ()),
        }
        if self.config.provider == "openrouter" and self._model == "openai/text-embedding-3-small":
            allowed.add("text-embedding-3-small")
        return model if isinstance(model, str) and model in allowed else None

    def _receipt(self, session, call, status, response=None, error=None):
        from .provenance import ExternalServiceCall

        response = response or {}
        http = response.get("_sdk_http") or (getattr(error, "details", {}) or {}).get("http", {})
        provider_id = http.get("provider_request_id")
        if not isinstance(provider_id, str) or len(provider_id) > 256:
            provider_id = None
        usage = response.get("usage", {})
        if not isinstance(usage, dict):
            usage = {}
        usage = {
            k: v
            for k, v in usage.items()
            if isinstance(k, str)
            and len(k) < 64
            and isinstance(v, (int, float))
            and not isinstance(v, bool)
            and math.isfinite(v)
            and v >= 0
        }
        ended = datetime.now(UTC)
        record = ExternalServiceCall(
            run_id=session.context.run_id,
            operation_id=session.context.operation_id,
            service=call.service,
            action=call.action,
            status=status,
            parent_id=call.id,
            attempt_id=call.attempt_id,
            request_id=call.id,
            retry_of_call_id=call.retry_of_call_id,
            endpoint_ref=call.endpoint_ref,
            model=call.model,
            input_ids=call.input_ids,
            run_item_ids=call.run_item_ids,
            input_digest=call.input_digest,
            output_digest=digest(response.get("data")) if response else None,
            started_at=call.started_at,
            completed_at=ended,
            duration_ms=max(0.0, (ended - call.started_at).total_seconds() * 1000),
            request_bytes=http.get("request_bytes", call.request_bytes),
            response_bytes=http.get("response_bytes"),
            provider_request_id=provider_id,
            usage=usage,
            error_code=getattr(error, "code", None),
            annotations={
                **dict(call.annotations),
                **(
                    {"reported_model": self._safe_reported_model(response.get("model"))}
                    if self._safe_reported_model(response.get("model"))
                    else {}
                ),
            },
        )
        with self._lock:
            session.record(record)
            session.edge(call.id, record.id, "outcome")
            observed = session.event(
                "external_service_result",
                subject_id=record.id,
                details={"status": status, "intent_id": call.id},
            )
            issue = None
            if status in {"failed", "unknown"}:
                from .provenance import LineageReference

                issue = session.issue(
                    getattr(error, "code", None) or "external_outcome_unknown",
                    stage="embedding_attempt",
                    occurrence=observed,
                    attempt_id=call.attempt_id,
                    targets=(LineageReference(identity=call.id, kind="service_call"),),
                )
            session.checkpoint()
        return issue

    async def _acall(self, session, policy, purpose, inputs, deadline, discovery=False):
        previous = None
        retry_issues = []
        for attempt in range(1, int(self.config.max_attempts or 1) + 1):
            self._remaining(deadline)
            self._check(session, policy, purpose, "attempt", inputs)
            call = self._intent(session, purpose, inputs, attempt, discovery, previous)
            try:
                attempt_context = session.context.model_copy(update={"attempt_id": call.attempt_id})
                with get_monitor(self.monitor).operation(
                    "embedding.attempt",
                    component="embedding",
                    context=attempt_context,
                    attributes={
                        "attempt": attempt,
                        "batch_size": len(inputs),
                        "purpose": purpose,
                        "provider": self.config.provider,
                    },
                ):
                    async with provider_attempt(
                        {
                            "provider": self.config.provider,
                            "model": self._model,
                            "remote": True,
                            "stage": "model_discovery" if discovery else "embedding",
                            "attempt": attempt,
                            "run_id": session.context.run_id,
                            "operation_id": session.context.operation_id,
                            "sdk_call_id": call.id,
                        }
                    ):
                        await capture_payload(
                            "request.normalized",
                            {
                                "texts": [i.text for i in inputs],
                                "purpose": purpose,
                                "discovery": discovery,
                            },
                        )
                        timeout = bound_timeout(self._remaining(deadline))
                        async with asyncio.timeout(timeout):
                            result = (
                                await self.provider.adiscover(timeout=timeout)
                                if discovery
                                else await self.provider.aembed(
                                    [i.text for i in inputs], purpose=purpose, timeout=timeout
                                )
                            )
                        await capture_payload("response.normalized", result)
            except ProviderError as exc:
                issue = self._receipt(
                    session, call, exc.details.get("remote_outcome", "failed"), error=exc
                )
                if issue is not None:
                    retry_issues.append(issue.id)
                if not exc.retryable or attempt == self.config.max_attempts:
                    raise
                get_monitor(self.monitor).measure(
                    "retry_count", 1, attributes={"component": "embedding"}
                )
                previous = call
                await asyncio.sleep(self._delay(exc, attempt, deadline))
                continue
            except TimeoutError as exc:
                self._receipt(session, call, "unknown", error=exc)
                raise ResourceLimitError(
                    "Embedding operation deadline exceeded", stage="embedding"
                ) from None
            except BaseException as exc:
                self._receipt(session, call, "unknown", error=exc)
                raise
            self._receipt(session, call, "complete", result)
            self._remaining(deadline)
            self._check(session, policy, purpose, "after_response", inputs)
            return {
                **result,
                "_sdk_retry_issues": tuple(retry_issues),
                "_sdk_success_call_id": call.id,
            }
        raise AssertionError("unreachable")

    @staticmethod
    def _run_sync(awaitable):
        # HTTP uses cancellable async I/O, so a per-operation timeout covers all
        # connect/read phases and trickling bodies, including the synchronous API.
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(awaitable)
        result: Queue[tuple[bool, Any]] = Queue(maxsize=1)

        def run():
            try:
                result.put((True, asyncio.run(awaitable)))
            except BaseException as exc:
                result.put((False, exc))

        worker = Thread(target=context_callable(run), daemon=True)
        worker.start()
        ok, value = result.get()
        worker.join()
        if ok:
            return value
        raise value

    def _catalog(self, result):
        data = result.get("data")
        if not isinstance(data, list):
            raise ProviderError("Invalid model discovery response", stage="initialization")
        selected = next(
            (row for row in data if isinstance(row, dict) and row.get("id") == self._model),
            None,
        )
        self.discovery = selected
        # Metadata is advisory: no silent model or dimension substitutions.
        if selected is None:
            self.diagnostics.append("configured_model_not_listed")

    def _discovery_failure(self, exc):
        if isinstance(exc, ProviderError) and self.config.dimensions is not None:
            self.diagnostics.append("model_discovery_unavailable_using_configured_profile")
            return
        if isinstance(exc, ProviderError):
            raise ConfigurationError(
                "Model discovery failed without a complete configured profile",
                stage="initialization",
                provenance=getattr(exc, "provenance", None),
            ) from None
        raise exc

    def _discover(self):
        return self._run_sync(self._adiscover())

    @instrument("embedding.discovery", component="embedding")
    async def _adiscover(self):
        session = self._session()
        try:
            response = await self._acall(
                session,
                self.policy,
                "discovery",
                (),
                time.monotonic() + self.config.deadline_seconds,
                True,
            )
            self._catalog(response)
            self._check(session, self.policy, "discovery", "accept")
            accepted = session.event("model_discovery.accepted")
            self._recover_retry_issues(session, (response,), accepted)
            session.checkpoint()
            self.discovery_provenance = session.finish()
        except BaseException as exc:
            session.fail(exc)
            self.discovery_provenance = session.bundle
            self._discovery_failure(exc)

    def _inputs(self, values):
        if not isinstance(values, (list, tuple)):
            raise ValidationFailure("Embedding inputs must be a sequence", stage="embedding")
        result = []
        for index, value in enumerate(values):
            item = EmbeddingInput(value) if isinstance(value, str) else value
            if (
                not isinstance(item, EmbeddingInput)
                or not isinstance(item.text, str)
                or not item.text.strip()
            ):
                raise ValidationFailure(
                    "Embedding input must contain nonempty text",
                    stage="embedding",
                    details={"input_index": index},
                )
            chars, size = len(item.text), len(item.text.encode("utf-8"))
            if (
                chars > self.config.max_request_chars
                or size > self.config.max_request_bytes
                or self.config.max_item_chars is not None
                and chars > self.config.max_item_chars
                or self.config.max_item_bytes is not None
                and size > self.config.max_item_bytes
            ):
                raise ResourceLimitError(
                    "Embedding input exceeds configured budget",
                    stage="embedding",
                    details={"input_index": index},
                )
            result.append(item)
        return result

    def _batches(self, indexed):
        batches: list[list[tuple[int, EmbeddingInput]]] = []
        batch: list[tuple[int, EmbeddingInput]] = []
        chars, size = 0, 0
        for index, item in indexed:
            nchar, nbytes = len(item.text), len(item.text.encode("utf-8"))
            if batch and (
                len(batch) == self.config.batch_size
                or chars + nchar > self.config.max_request_chars
                or size + nbytes > self.config.max_request_bytes
            ):
                batches.append(batch)
                batch, chars, size = [], 0, 0
            batch.append((index, item))
            chars += nchar
            size += nbytes
        if batch:
            batches.append(batch)
        return batches

    def _validate(self, response, count, expected, *, transform=True):
        if not isinstance(response, dict):
            raise ValidationFailure("Invalid embedding response", stage="embedding")
        reported = response.get("model")
        allowed = {
            self._model,
            *self.config.response_model_aliases.get(self._model, ()),
        }
        if self.config.provider == "openrouter" and self._model == "openai/text-embedding-3-small":
            allowed.add("text-embedding-3-small")
        if reported is not None and (not isinstance(reported, str) or reported not in allowed):
            raise ValidationFailure(
                "Embedding response model does not match configured model", stage="embedding"
            )
        data = response.get("data")
        if not isinstance(data, list) or len(data) != count:
            raise ValidationFailure("Embedding response cardinality mismatch", stage="embedding")
        vectors: list[Any] = [None] * count
        dimension = expected
        for row in data:
            if not isinstance(row, dict):
                raise ValidationFailure("Invalid embedding response item", stage="embedding")
            index, vector = row.get("index"), row.get("embedding")
            if (
                isinstance(index, bool)
                or not isinstance(index, int)
                or index < 0
                or index >= count
                or vectors[index] is not None
            ):
                raise ValidationFailure("Invalid embedding response index", stage="embedding")
            if (
                not isinstance(vector, list)
                or not vector
                or any(
                    isinstance(v, bool) or not isinstance(v, (float, int)) or not math.isfinite(v)
                    for v in vector
                )
            ):
                raise ValidationFailure("Invalid embedding vector values", stage="embedding")
            if not any(v != 0 for v in vector):
                raise ValidationFailure("Zero embedding vector rejected", stage="embedding")
            if dimension is None:
                dimension = len(vector)
            if len(vector) != dimension:
                raise ValidationFailure("Embedding dimension mismatch", stage="embedding")
            vector = [float(v) for v in vector]
            if transform and "l2_normalize" in self.config.output_transforms:
                norm = math.hypot(*vector)
                if not math.isfinite(norm) or norm == 0:
                    raise ValidationFailure("Embedding normalization overflow", stage="embedding")
                vector = [v / norm for v in vector]
            vectors[index] = vector
        usage = response.get("usage") or {}
        if not isinstance(usage, dict) or any(
            isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0
            for v in usage.values()
        ):
            raise ValidationFailure("Invalid embedding usage metadata", stage="embedding")
        return vectors, reported, usage, dimension

    def _scope(self, context, policy):
        # A caller-supplied tenant string is provenance, not an authorization grant.
        return policy.cache_scope

    def _key(self, item, purpose, dimensions, scope, policy):
        return cache_key(
            endpoint=self._endpoint,
            model=self._model,
            revision=self.config.model_revision,
            dimensions=dimensions,
            purpose=purpose,
            text=item.text,
            transforms=(
                tuple(sorted(self.config.input_type_mapping.items())),
                self.config.output_transforms,
            ),
            tenant_scope=scope,
            policy_scope=policy.fingerprint,
        )

    def _import_provenance(self, session, inputs):
        from .provenance import ProvenanceBundle

        bundles = {}
        for item in inputs:
            upstream = item.provenance
            if upstream is None:
                continue
            if not isinstance(upstream, ProvenanceBundle):
                raise ValidationFailure(
                    "Input provenance must be a typed provenance bundle", stage="embedding"
                )
            bundles[id(upstream)] = upstream
        session.import_provenance(*bundles.values())
        for upstream in bundles.values():
            session.event(
                "upstream_provenance_linked", details={"upstream_run_id": upstream.context.run_id}
            )

    def _prepare(self, values, purpose, context, policy, sink):
        policy = policy or self.policy
        session = self._session(context, sink, policy)
        try:
            items = [
                replace(
                    item,
                    input_id=item.input_id or identifier("input", session.context.run_id, index),
                    run_item_id=item.run_item_id
                    or identifier("run_item", session.context.run_id, index, item.input_id),
                )
                for index, item in enumerate(self._inputs(values))
            ]
            with self._lock:
                expected = self._dimensions
            self._import_provenance(session, items)
            self._check(session, policy, purpose, "admit", items)
            session.event(
                "embedding_operation_started",
                details={"purpose": purpose, "input_count": len(items)},
            )
            vectors, receipts, pending = [None] * len(items), {}, []
            scope = self._scope(session.context, policy)
            for index, item in enumerate(items):
                entry = None
                if self.cache is not None and scope is not None and expected is not None:
                    self._check(session, policy, purpose, "cache_reuse", (item,))
                    entry = self.cache.get(self._key(item, purpose, expected, scope, policy))
                if entry is None:
                    pending.append((index, item))
                else:
                    validated, _, _, _ = self._validate(
                        {
                            "model": entry.reported_model,
                            "data": [{"index": 0, "embedding": list(entry.vector)}],
                        },
                        1,
                        expected,
                        transform=False,
                    )
                    # Cached vectors already include output transforms; validation normalization is idempotent.
                    vectors[index] = validated[0]
                    receipts[index] = entry
                    session.event(
                        "embedding_cache_reused",
                        details={"input_index": index, "producer_run_id": entry.producer_run_id},
                    )
            return (
                items,
                policy,
                session,
                expected,
                vectors,
                receipts,
                self._batches(pending),
                scope,
            )
        except BaseException as exc:
            session.fail(exc)
            raise

    def _finish(self, prepared, responses, purpose, deadline):
        items, policy, session, expected, vectors, receipts, batches, scope = prepared
        try:
            usage: dict[str, int | float] = {}
            reported_models: set[str] = set()
            for batch, response in zip(batches, responses, strict=True):
                batch_vectors, reported, batch_usage, actual = self._validate(
                    response, len(batch), expected
                )
                if expected is None:
                    expected = actual
                if reported is not None:
                    reported_models.add(reported)
                for key, value in batch_usage.items():
                    usage[key] = usage.get(key, 0) + value
                for (index, _), vector in zip(batch, batch_vectors, strict=True):
                    vectors[index] = vector
            for entry in receipts.values():
                if entry.reported_model is not None:
                    reported_models.add(entry.reported_model)
            if len(reported_models) > 1:
                raise ValidationFailure(
                    "Inconsistent reported models across embedding operation", stage="embedding"
                )
            reported = next(iter(reported_models), None)
            self._remaining(deadline)
            self._check(session, policy, purpose, "accept", items)
            mappings = self._record_outputs(
                session, items, vectors, receipts, purpose, expected, reported
            )
            profile = self._profile(expected, reported, purpose)
            accepted = session.event(
                "embedding_operation_accepted",
                details={"purpose": purpose, "input_count": len(items), "dimensions": expected},
            )
            session.event("embedding_profile", details={"profile_digest": profile.profile_id})
            with self._lock:
                if (
                    expected is not None
                    and self._dimensions is not None
                    and self._dimensions != expected
                ):
                    raise ValidationFailure(
                        "Concurrent embedding dimension conflict", stage="embedding"
                    )
                self._recover_retry_issues(session, responses, accepted)
                session.checkpoint()
                provenance = session.finish(output_ids=[m["embedding_id"] for m in mappings])
                if expected is not None:
                    self._dimensions = expected
            if self.cache is not None and scope is not None and expected is not None:
                for index, item in enumerate(items):
                    if index not in receipts:
                        self.cache.set(
                            self._key(item, purpose, expected, scope, policy),
                            CacheEntry(
                                tuple(vectors[index]),
                                reported,
                                session.context.run_id,
                                mappings[index]["run_item_id"],
                                self.config.model_revision,
                            ),
                        )
            op = current_operation()
            if op:
                tokens = usage.get("prompt_tokens", usage.get("input_tokens"))
                op.attributes["usage_known"] = tokens is not None
                if isinstance(tokens, int):
                    op.record(input_tokens=tokens)
                op.attributes["dimensions"] = expected
            return EmbeddingResult(
                vectors,
                self._model,
                reported,
                expected,
                usage,
                profile,
                provenance,
                mappings,
                resolved_config=self._resolved_config(),
                representation_fingerprint=profile.profile_id,
            )
        except BaseException as exc:
            session.fail(exc)
            raise

    def _recover_retry_issues(self, session, responses, accepted):
        from .provenance import LineageReference

        for response in responses:
            identities = set(response.get("_sdk_retry_issues", ()))
            if identities:
                session.recover_issues(
                    [issue for issue in session.bundle.run_issues if issue.id in identities],
                    occurrence=accepted,
                    resolution_refs=(
                        LineageReference(
                            identity=response["_sdk_success_call_id"], kind="service_call"
                        ),
                    ),
                )

    def _resolved_config(self):
        return {
            name: dict(value) if isinstance(value, Mapping) else value
            for name in self.config.__dataclass_fields__
            if name not in ("api_key", "api_key_env")
            for value in (getattr(self.config, name),)
        }

    def _profile(self, dimensions, reported, purpose):
        return EmbeddingProfile(
            provider=self.config.provider,
            endpoint=self._endpoint,
            model=self._model,
            reported_model=reported,
            requested_revision=self.config.model_revision,
            reported_revision=None,
            dimensions=dimensions,
            purpose=purpose,
            input_type=self.config.input_type_mapping.get(purpose),
            output_transforms=self.config.output_transforms,
            revision_status="unknown"
            if self.config.model_revision is None
            else "requested_unverified",
        )

    def _record_outputs(self, session, items, vectors, receipts, purpose, dimensions, reported):
        from .provenance import RunItem

        mappings = []
        for index, item in enumerate(items):
            run_item_id = item.run_item_id or identifier(
                "run_item", session.context.run_id, index, item.input_id
            )
            embedding_id = identifier(
                "embedding",
                session.context.run_id,
                run_item_id,
                item.input_id,
                index,
                self._profile(dimensions, reported, purpose).profile_id,
                digest(vectors[index]),
            )
            mapping = {
                "input_index": index,
                "input_id": item.input_id,
                "run_item_id": run_item_id,
                "source_object_version_id": item.source_object_version_id,
                "source_version_id": item.source_version_id,
                "document_generation_id": item.document_generation_id,
                "chunk_id": item.chunk_id,
                "spans": item.spans,
                "refs": item.refs,
                "input_sha256": digest(item.text),
                "embedding_id": embedding_id,
                "provenance_status": "provided"
                if any((item.source_object_version_id, item.source_version_id, item.chunk_id))
                else "missing",
                "producer_run_id": receipts[index].producer_run_id
                if index in receipts
                else session.context.run_id,
                "consuming_run_id": session.context.run_id,
                "cache_hit": index in receipts,
            }
            for source in (item.source_object_version_id, item.source_version_id, item.chunk_id):
                if source:
                    session.edge(source, embedding_id, "embedded_from")
            session.edge(run_item_id, embedding_id, "produced")
            mappings.append(mapping)
        # A top-level source run item can produce several chunks. Preserve an
        # imported parent record verbatim, and create at most one new run item
        # with the complete output set when the parent is first observed here.
        existing = {record.id: record for record in session.bundle.records}
        groups: dict[str, list[dict[str, Any]]] = {}
        for mapping in mappings:
            groups.setdefault(mapping["run_item_id"], []).append(mapping)
        for run_item_id, group in groups.items():
            if run_item_id in existing:
                if not isinstance(existing[run_item_id], RunItem):
                    from .errors import ConflictError

                    raise ConflictError(
                        "Run item identity conflicts with upstream record", stage="embedding"
                    )
                continue
            attempts = tuple(
                dict.fromkeys(
                    record.attempt_id
                    for record in session.bundle.records
                    if record.record_type == "external_service_call"
                    and record.status == "intent"
                    and run_item_id in record.run_item_ids
                    and record.attempt_id
                )
            )
            session.record(
                RunItem(
                    id=run_item_id,
                    run_id=session.context.run_id,
                    item_id=group[0]["input_id"] if len(group) == 1 else run_item_id,
                    status="complete",
                    output_ids=tuple(mapping["embedding_id"] for mapping in group),
                    attempt_ids=attempts,
                    ordinal=group[0]["input_index"],
                    annotations={"input_count": len(group)},
                )
            )
        return mappings

    def embed_documents(self, values, *, context=None, policy=None, sink=None):
        return self._embed(values, "document", context, policy, sink)

    def embed_query(self, text, *, context=None, policy=None, sink=None):
        return self._embed([text], "query", context, policy, sink)

    def _embed(self, values, purpose, context, policy, sink):
        if not callable(getattr(self.provider, "aembed", None)):
            raise ConfigurationError(
                "Embedding providers must implement cancellable async I/O", stage="initialization"
            )
        return self._run_sync(self._aembed(values, purpose, context, policy, sink))

    async def aembed_documents(self, values, *, context=None, policy=None, sink=None):
        return await self._aembed(values, "document", context, policy, sink)

    async def aembed_query(self, text, *, context=None, policy=None, sink=None):
        return await self._aembed([text], "query", context, policy, sink)

    @instrument("embedding.execute", component="embedding")
    async def _aembed(self, values, purpose, context, policy, sink):
        deadline = time.monotonic() + self.config.deadline_seconds
        prepared = self._prepare(values, purpose, context, policy, sink)
        items, policy, session, expected, vectors, receipts, batches, scope = prepared
        op = current_operation()
        if op:
            op.record(
                cache_hit=len(receipts), cache_miss=len(items) - len(receipts), count=len(items)
            )
        responses = [None] * len(batches)
        iterator = iter(enumerate(batches))

        async def worker():
            while True:
                entry = next(iterator, None)
                if entry is None:
                    return
                index, batch = entry
                response = await self._acall(
                    session, policy, purpose, [item for _, item in batch], deadline
                )
                self._validate(response, len(batch), expected)
                responses[index] = response

        tasks = []
        try:
            tasks = [
                asyncio.create_task(worker())
                for _ in range(min(self.config.concurrency, len(batches)))
            ]
            if tasks:
                await asyncio.gather(*tasks)
            return self._finish(prepared, responses, purpose, deadline)
        except BaseException as exc:
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            session.fail(exc)
            raise
