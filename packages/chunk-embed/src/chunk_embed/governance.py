"""Explicit remote processing consent and host-owned live authorization hooks.

A policy is an application decision, never inferred from input tags or a caller's
claimed tenant identifier. Hooks must derive authority from a trusted session.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .errors import GovernanceError
from .identity import digest


@dataclass(frozen=True)
class GovernancePolicy:
    remote_processing_consent: bool = False
    allowed_models: tuple[str, ...] = ()
    allowed_providers: tuple[str, ...] = ()
    allowed_purposes: tuple[str, ...] = ("document", "query", "discovery")
    allowed_classifications: tuple[str, ...] = ()
    classification: str | None = None
    allowed_regions: tuple[str, ...] = ()
    allowed_processors: tuple[str, ...] = ()
    gateway_attestation: dict[str, Any] | None = None
    upstream_routing_enforced: bool = False
    authorizer: Callable[..., bool | None] | None = field(default=None, repr=False, compare=False)
    require_trusted_context: bool = False
    require_durable_audit: bool = False
    cache_scope: str | None = None
    policy_revision: str | None = None

    @property
    def fingerprint(self):
        return digest(
            {
                name: getattr(self, name)
                for name in self.__dataclass_fields__
                if name != "authorizer"
            }
        )

    def check(self, *, context, provider, model, purpose, phase, inputs=()):
        def deny():
            raise GovernanceError(
                "Remote processing denied by governance policy", stage="governance"
            )

        if self.remote_processing_consent is not True:
            deny()
        if self.allowed_models and model not in self.allowed_models:
            deny()
        if self.allowed_providers and provider not in self.allowed_providers:
            deny()
        if self.allowed_purposes and purpose not in self.allowed_purposes:
            deny()
        if self.allowed_classifications and self.classification not in self.allowed_classifications:
            deny()
        if self.require_trusted_context and (context is None or self.authorizer is None):
            deny()
        if self.allowed_regions or self.allowed_processors:
            # Model metadata cannot attest to the actual processor or route.
            attestation = self.gateway_attestation or {}
            if provider != "gateway" or not (attestation or self.upstream_routing_enforced):
                deny()
            if not self.upstream_routing_enforced:
                if self.allowed_regions and attestation.get("region") not in self.allowed_regions:
                    deny()
                processors = attestation.get("processors", ())
                if self.allowed_processors and (
                    not processors or not set(processors).issubset(self.allowed_processors)
                ):
                    deny()
        if self.authorizer is not None:
            try:
                decision = self.authorizer(
                    context=context,
                    provider=provider,
                    model=model,
                    purpose=purpose,
                    phase=phase,
                    inputs=inputs,
                    policy=self,
                )
            except GovernanceError:
                raise
            except Exception:
                raise GovernanceError("Host authorization failed", stage="governance") from None
            if decision is not True:
                deny()
