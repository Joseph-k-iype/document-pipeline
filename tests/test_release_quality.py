"""Strict releases require frozen source support and separate human review."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from postgres_test_support import postgres_test_url

from knowledge_docs import DocumentClient
from knowledge_docs.errors import ValidationFailure
from knowledge_docs.identity import digest
from knowledge_docs.intelligence.extraction import AssertionGrounding, CandidateAssertionSet
from knowledge_docs.knowledge import CHECKS, SourceSpan, VerificationAssessment
from knowledge_docs.runtime.artifacts import LocalArtifactStore
from knowledge_docs.runtime.ledger import Ledger
from knowledge_docs.runtime.security import Principal
from knowledge_docs.semantic import AssertionQualifiers, AssertionRecord, EntityRecord, SupportGroup


def fixture(tmp_path):
    result = DocumentClient().process(b"Acme does not own Beta.", media_type="text/plain")
    doc = result.document
    block = doc.blocks[0]
    assertion = AssertionRecord(
        id="a",
        subject_id="s",
        predicate_uri="urn:owns",
        object_id="o",
        document_ids=[doc.document_id],
        evidence_refs=block.evidence_refs,
        schema_version=2,
        qualifiers=AssertionQualifiers(polarity="negative", modality="asserted"),
        support_groups=[
            SupportGroup(
                id="support", document_ids=[doc.document_id], evidence_refs=block.evidence_refs
            )
        ],
    )
    candidate = CandidateAssertionSet(
        id="c",
        document_generation_id=doc.generation_id,
        entities=[EntityRecord(id="s", label="Acme"), EntityRecord(id="o", label="Beta")],
        mentions=[],
        assertions=[assertion],
        model="fixture",
        usage={},
        assertion_grounding=[
            AssertionGrounding(
                assertion_id="a",
                block_id=block.block_id,
                start=0,
                end=len(block.text),
                quote=block.text,
                evidence_refs=block.evidence_refs,
            )
        ],
    )
    principal = Principal(tenant_id="t", actor_id="operator", roles=["operator"])
    store = LocalArtifactStore(tmp_path / "objects")
    ledger = Ledger(postgres_test_url(f"{tmp_path}/ledger.db"))
    result_ref = store.put(result.model_dump_json().encode(), tenant_id="t", kind="result")
    candidate_ref = store.put(candidate.model_dump_json().encode(), tenant_id="t", kind="candidate")
    release = dict(
        id="release",
        corpus_id="default",
        graph="graph",
        graph_revision=3,
        document_ids=[doc.document_id],
        verification_mode="strict",
        documents=[
            dict(
                id=doc.document_id,
                generation_id=doc.generation_id,
                result=result_ref.model_dump(),
                graph_link_candidates=[
                    dict(
                        id="c",
                        artifact=candidate_ref.model_dump(),
                        processing_generation=doc.generation_id,
                        parse_generation_id=doc.generation_id,
                    )
                ],
            )
        ],
    )
    assessment = VerificationAssessment(
        id="assessment",
        assertion_id="a",
        document_generation_id=doc.generation_id,
        candidate_digest=digest(assertion),
        status="supported",
        checks={key: "supported" for key in CHECKS},
        evidence=[
            SourceSpan(
                document_id=doc.document_id,
                generation_id=doc.generation_id,
                block_id=block.block_id,
                start=0,
                end=len(block.text),
                quote=block.text,
                evidence_refs=block.evidence_refs,
            )
        ],
        model="independent",
        calls=1,
    )
    ledger.put(
        "knowledge_assessment",
        "assessment",
        dict(
            assertion_id="a",
            record_id="assessment",
            digest="record-digest",
            document_ids=[doc.document_id],
            candidate_digest=digest(assertion),
        ),
        tenant="t",
        actor="operator",
    )
    facts = [assertion.model_dump() | {"state": "human_verified"}]
    runtime = SimpleNamespace(
        settings=SimpleNamespace(verification_mode="strict"),
        artifacts=store,
        ledger=ledger,
        authorization=SimpleNamespace(require_document=lambda *args: None),
        knowledge=SimpleNamespace(assessment=lambda id, p: assessment),
        _iter_records=lambda kind, p: iter(ledger.list(kind, tenant="t")),
        _release_assertion_batches=lambda *args, **kwargs: iter([facts]),
    )
    graph = SimpleNamespace(head=lambda: {"revision": 3, "state": "draft"})
    return runtime, release, graph, principal, assessment, facts


def test_observation_mode_preserves_legacy_release_without_assessment_capability():
    from knowledge_docs.runtime.quality import validate_release_quality

    release = {}
    validate_release_quality(
        SimpleNamespace(settings=SimpleNamespace(verification_mode="observation")),
        release,
        None,
        None,
    )
    assert release["semantic_profile"] == "legacy-observation"


def test_strict_release_freezes_assessment_identity_and_reuses_it(tmp_path):
    from knowledge_docs.runtime.quality import validate_release_quality

    runtime, release, graph, principal, assessment, _ = fixture(tmp_path)
    validate_release_quality(runtime, release, graph, principal)
    assert release["semantic_profile"] == "qualified-v2"
    entry = release["knowledge_manifest"]["assessments"][0]
    assert entry["assessment_id"] == assessment.id and entry["assessment_digest"] == digest(
        assessment
    )
    frozen = deepcopy(release["knowledge_manifest"])
    validate_release_quality(runtime, release, graph, principal)
    assert release["knowledge_manifest"] == frozen


@pytest.mark.parametrize(
    "change", ["missing", "insufficient", "digest", "source", "approval", "legacy", "frozen_tamper"]
)
def test_strict_release_blocks_unassessed_mismatched_or_unapproved_claims(tmp_path, change):
    from knowledge_docs.runtime.quality import validate_release_quality

    runtime, release, graph, principal, assessment, facts = fixture(tmp_path)
    if change == "missing":
        runtime._iter_records = lambda *args: iter([])
    elif change == "insufficient":
        runtime.knowledge.assessment = lambda *args: assessment.model_copy(
            update={"status": "insufficient"}
        )
    elif change == "digest":
        runtime.knowledge.assessment = lambda *args: assessment.model_copy(
            update={"candidate_digest": "different"}
        )
    elif change == "source":
        runtime.knowledge.assessment = lambda *args: assessment.model_copy(
            update={"document_generation_id": "different"}
        )
    elif change == "approval":
        facts[0]["state"] = "policy_approved"
    elif change == "legacy":
        facts[0].pop("schema_version")
        facts[0].pop("qualifiers")
        facts[0].pop("support_groups")
    else:
        validate_release_quality(runtime, release, graph, principal)
        runtime.knowledge.assessment = lambda *args: assessment.model_copy(
            update={"model": "changed"}
        )
    with pytest.raises(ValidationFailure):
        validate_release_quality(runtime, release, graph, principal)


def test_strict_assessment_with_incomplete_supported_checks_is_rejected_after_copy(tmp_path):
    from knowledge_docs.runtime.quality import validate_release_quality

    runtime, release, graph, principal, assessment, _ = fixture(tmp_path)
    runtime.knowledge.assessment = lambda *args: assessment.model_copy(
        update={"checks": {"polarity": "supported"}}
    )
    with pytest.raises(ValidationFailure):
        validate_release_quality(runtime, release, graph, principal)


def test_frozen_record_receipt_digest_cannot_change_even_with_same_assessment_payload(tmp_path):
    from knowledge_docs.runtime.quality import validate_release_quality

    runtime, release, graph, principal, _, _ = fixture(tmp_path)
    validate_release_quality(runtime, release, graph, principal)
    row = runtime.ledger.get("knowledge_assessment", "assessment", tenant="t")
    runtime.ledger.put(
        "knowledge_assessment",
        "assessment",
        {**row["payload"], "digest": "changed"},
        tenant="t",
        actor="operator",
        expected_revision=row["revision"],
    )
    with pytest.raises(ValidationFailure):
        validate_release_quality(runtime, release, graph, principal)
