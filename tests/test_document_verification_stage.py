"""Automatic observation requires opt-in, captured consent and accepted extraction."""

from types import SimpleNamespace

import pytest

from knowledge_docs.contracts import ProcessingContext
from knowledge_docs.errors import ValidationFailure
from knowledge_docs.runtime.artifacts import LocalArtifactStore
from knowledge_docs.runtime.document_stages import DocumentStageRunner
from knowledge_docs.runtime.security import Principal


def fixture(tmp_path, *, enabled=True, consent=True, accepted=True):
    ref = LocalArtifactStore(tmp_path).put(b"{}", tenant_id="t", kind="candidate")
    calls = []

    async def assess(request, principal):
        calls.append(request)
        return {
            "items": [SimpleNamespace(id="assessment", status="insufficient", calls=1)],
            "complete": True,
            "remaining": [],
            "mode": "observation",
        }

    runtime = SimpleNamespace(
        settings=SimpleNamespace(verification_enabled=enabled),
        knowledge=SimpleNamespace(assess=assess),
        ledger=SimpleNamespace(
            get=lambda *args, **kwargs: (
                {"payload": {"artifact": ref.model_dump()}} if accepted else None
            )
        ),
    )
    runner = DocumentStageRunner(runtime)
    context = ProcessingContext(
        tenant_id="t", workspace_id="w", source_policy_ref="p", allow_external_processing=consent
    )
    principal = Principal(tenant_id="t", actor_id="operator", roles=["operator"])
    return (
        runner,
        SimpleNamespace(id="candidate", complete=True, assertions=["a"]),
        ref,
        {},
        context,
        principal,
        calls,
    )


@pytest.mark.parametrize("enabled,consent", [(False, False), (False, True), (True, False)])
def test_automatic_assessment_never_runs_without_both_opt_in_and_source_consent(
    tmp_path, enabled, consent
):
    runner, candidate, ref, metadata, context, principal, calls = fixture(
        tmp_path, enabled=enabled, consent=consent
    )
    runner._assess_candidate(candidate, ref, metadata, context, principal)
    assert calls == []


def test_enabled_observation_uses_accepted_candidate_and_records_receipt_without_approval(tmp_path):
    runner, candidate, ref, metadata, context, principal, calls = fixture(tmp_path)
    runner._assess_candidate(candidate, ref, metadata, context, principal)
    assert calls[0].candidate_id == "candidate" and calls[0].allow_external_processing
    assert metadata["verification"]["assessment_ids"] == ["assessment"]
    assert metadata["verification"]["verdict_counts"] == {"insufficient": 1}
    assert metadata["verification"]["mode"] == "observation"
    assert "state" not in candidate.__dict__


def test_unaccepted_candidate_cannot_start_verification_disclosure(tmp_path):
    runner, candidate, ref, metadata, context, principal, calls = fixture(tmp_path, accepted=False)
    with pytest.raises(ValidationFailure):
        runner._assess_candidate(candidate, ref, metadata, context, principal)
    assert calls == []
