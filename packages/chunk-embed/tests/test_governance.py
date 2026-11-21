from types import SimpleNamespace

import pytest
from chunk_embed.errors import GovernanceError
from chunk_embed.governance import GovernancePolicy


def test_remote_consent_required_before_host_hook():
    calls = []
    policy = GovernancePolicy(authorizer=lambda **kw: calls.append(kw) or True)
    with pytest.raises(GovernanceError):
        policy.check(
            context=None, provider="openrouter", model="m", purpose="query", phase="attempt"
        )
    assert calls == []


def test_host_authorizer_is_checked_for_each_phase():
    calls = []
    policy = GovernancePolicy(
        remote_processing_consent=True,
        authorizer=lambda **kw: calls.append(kw["phase"]) or kw["phase"] != "accept",
    )
    policy.check(
        context=SimpleNamespace(tenant_id="t"),
        provider="openrouter",
        model="m",
        purpose="document",
        phase="attempt",
    )
    with pytest.raises(GovernanceError):
        policy.check(
            context=SimpleNamespace(tenant_id="t"),
            provider="openrouter",
            model="m",
            purpose="document",
            phase="accept",
        )
    assert calls == ["attempt", "accept"]


def test_gateway_residency_requires_attestation():
    policy = GovernancePolicy(remote_processing_consent=True, allowed_regions=("eu",))
    with pytest.raises(GovernanceError):
        policy.check(context=None, provider="gateway", model="m", purpose="query", phase="attempt")


def test_consent_must_be_boolean_true():
    policy = GovernancePolicy(remote_processing_consent="yes")
    with pytest.raises(GovernanceError):
        policy.check(
            context=None, provider="openrouter", model="m", purpose="query", phase="attempt"
        )
