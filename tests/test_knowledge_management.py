"""Management records are immutable review artifacts, never identity rewrites."""

import json
from copy import deepcopy

import pytest
from test_knowledge_runtime import runtime

from knowledge_docs import DocumentClient
from knowledge_docs.errors import ConflictError, SecurityPolicyError, ValidationFailure
from knowledge_docs.identity import digest
from knowledge_docs.runtime.security import Principal
from knowledge_docs.semantic import AssertionQualifiers, AssertionRecord


class SourceGraph:
    name = "source-graph"

    def __init__(self, document):
        self.revision = 7
        self.entities = {
            "s": {"id": "s", "label": "Acme"},
            "alias": {"id": "alias", "label": "Acme Inc."},
            "o": {"id": "o", "label": "Beta"},
        }
        self.facts = [
            AssertionRecord(
                id="a" + str(i),
                subject_id="s",
                predicate_uri="urn:owns",
                object_id="o",
                document_ids=[document.document_id],
                evidence_refs=document.blocks[0].evidence_refs,
                schema_version=2,
                qualifiers=AssertionQualifiers(polarity=polarity, modality="asserted"),
            ).model_dump()
            for i, polarity in enumerate(("positive", "negative"))
        ]

    def head(self):
        return {"revision": self.revision, "state": "draft"}

    def entities_by_ids(self, ids):
        return [self.entities[id] for id in ids if id in self.entities]

    def assertions_by_ids(self, ids):
        return [v for v in self.facts if v["id"] in ids]


def fixture(tmp_path):
    service, graphs, actor = runtime(tmp_path)
    result = DocumentClient().process(
        b"Acme Inc. is also called Acme. Acme does not own Beta.", media_type="text/plain"
    )
    document = result.document
    ref = service.artifacts.put(result.model_dump_json().encode(), tenant_id="t", kind="result")
    service.ledger.put(
        "document",
        document.document_id,
        dict(id=document.document_id, result=ref.model_dump()),
        tenant="t",
        actor="alice",
    )
    service.authorization.set_acl(document.document_id, tenant="t", readers=["alice"])
    graph = SourceGraph(document)
    service.graph_for = lambda *args, **kwargs: graph
    return service, actor, document, graph


def manager(service):
    from knowledge_docs.runtime.knowledge_management import KnowledgeManagement

    return KnowledgeManagement(service)


def resolution(document, **updates):
    return dict(
        id="identity",
        entity_ids=["s", "alias"],
        canonical_entity_id="s",
        rationale="Source explicitly names alias",
        document_ids=[document.document_id],
        evidence_refs=document.blocks[0].evidence_refs,
        **updates,
    )


def rule(document):
    return dict(
        proposal=dict(
            id="rule",
            kind="extraction",
            rationale="Negated claims need review",
            conditions={"polarity": "negative"},
            action="require_review",
            regression_case_ids=["negative", "positive"],
        ),
        document_ids=[document.document_id],
        evidence_refs=document.blocks[0].evidence_refs,
    )


def test_resolution_review_versions_preserve_every_original_graph_identity(tmp_path):
    service, actor, document, graph = fixture(tmp_path)
    m = manager(service)
    before = deepcopy((graph.entities, graph.facts, graph.head()))
    proposed = m.propose_resolution(resolution(document), actor)
    assert proposed["version"] == 1 and proposed["record"]["state"] == "proposed"
    accepted = m.review_resolution(
        "identity",
        {
            "state": "accepted",
            "expected_version": 1,
            "rationale": "Reviewed original alias evidence",
        },
        actor,
    )
    assert accepted["version"] == 2 and accepted["record"]["canonical_entity_id"] == "s"
    assert accepted["id"] != proposed["id"]
    history = m.resolution_history("identity", actor)
    assert [v["record"]["state"] for v in history["items"]] == ["proposed", "accepted"]
    superseded = m.review_resolution(
        "identity",
        {
            "state": "superseded",
            "expected_version": 2,
            "rationale": "A new reviewed proposal is required",
        },
        actor,
    )
    assert superseded["record"]["state"] == "superseded"
    assert (graph.entities, graph.facts, graph.head()) == before


def test_resolution_source_and_operator_gates_apply_on_every_read_and_review(tmp_path):
    service, actor, document, _ = fixture(tmp_path)
    m = manager(service)
    m.propose_resolution(resolution(document), actor)
    curator = Principal(tenant_id="t", actor_id="alice", roles=["curator"])
    with pytest.raises(SecurityPolicyError):
        m.review_resolution(
            "identity", {"state": "accepted", "expected_version": 1, "rationale": "Review"}, curator
        )
    with pytest.raises(ConflictError):
        m.review_resolution(
            "identity", {"state": "accepted", "expected_version": 9, "rationale": "Review"}, actor
        )
    service.authorization.set_acl(document.document_id, tenant="t", readers=[])
    with pytest.raises(SecurityPolicyError):
        m.resolution("identity", actor)
    with pytest.raises(SecurityPolicyError):
        m.resolution_history("identity", actor)


def test_resolution_rejects_unresolved_entities_and_unrelated_evidence(tmp_path):
    service, actor, document, _ = fixture(tmp_path)
    m = manager(service)
    request = resolution(document)
    request["entity_ids"] = ["s", "missing"]
    with pytest.raises(ValidationFailure):
        m.propose_resolution(request, actor)
    request = resolution(document)
    request["evidence_refs"] = ["not-a-source-region"]
    with pytest.raises(ValidationFailure):
        m.propose_resolution(request, actor)


def test_conflicts_are_bounded_persisted_and_do_not_retract_claims(tmp_path):
    service, actor, document, graph = fixture(tmp_path)
    m = manager(service)
    before = deepcopy(graph.facts)
    result = m.detect_conflicts({"assertion_ids": ["a0", "a1"]}, actor)
    assert len(result["items"]) == 1 and result["complete"]
    conflict = result["items"][0]
    assert conflict["record"]["state"] == "open"
    assert m.conflict(conflict["logical_id"], actor) == conflict
    assert graph.facts == before
    graph.facts[1]["qualifiers"]["attribution"] = "Different speaker"
    assert m.detect_conflicts({"assertion_ids": ["a0", "a1"]}, actor)["items"] == []


def test_rules_require_a_bound_complete_regression_receipt_and_explicit_operator_approval(tmp_path):
    service, actor, document, _ = fixture(tmp_path)
    m = manager(service)
    proposed = m.propose_rule(rule(document), actor)
    with pytest.raises(ValidationFailure):
        m.review_rule(
            "rule", {"state": "accepted", "expected_version": 1, "rationale": "Approve"}, actor
        )
    report = dict(
        schema_version="rule-regression-v1",
        rule_version_id=proposed["id"],
        rule_digest=digest(proposed["record"]),
        evaluator={"name": "fixture", "revision": "v1"},
        case_results=[{"case_id": id, "passed": True} for id in ("negative", "positive")],
    )
    ref = service.artifacts.put(json.dumps(report).encode(), tenant_id="t", kind="rule-regression")
    receipt = m.record_regression(
        "rule", {"artifact": ref.model_dump(), "expected_version": 1}, actor
    )
    accepted = m.review_rule(
        "rule",
        {
            "state": "accepted",
            "expected_version": 1,
            "rationale": "Reviewed receipt",
            "regression_id": receipt["id"],
        },
        actor,
    )
    assert accepted["record"]["state"] == "accepted" and accepted["execution_enabled"] is False
    assert m.rule("rule", actor) == accepted


def test_incomplete_or_wrong_rule_regression_receipts_never_approve(tmp_path):
    service, actor, document, _ = fixture(tmp_path)
    m = manager(service)
    proposed = m.propose_rule(rule(document), actor)
    report = dict(
        schema_version="rule-regression-v1",
        rule_version_id=proposed["id"],
        rule_digest=digest(proposed["record"]),
        evaluator={"name": "fixture", "revision": "v1"},
        case_results=[{"case_id": "negative", "passed": True}],
    )
    ref = service.artifacts.put(json.dumps(report).encode(), tenant_id="t", kind="rule-regression")
    with pytest.raises(ValidationFailure):
        m.record_regression("rule", {"artifact": ref.model_dump(), "expected_version": 1}, actor)
    request = rule(document)
    request["proposal"]["conditions"] = {"python": "raise SystemExit()"}
    with pytest.raises(ValidationFailure):
        m.propose_rule(request, actor)


def test_migration_is_an_immutable_preview_without_old_release_or_graph_changes(tmp_path):
    service, actor, document, graph = fixture(tmp_path)
    m = manager(service)
    release = {
        "id": "old-release",
        "corpus_id": "default",
        "graph": graph.name,
        "graph_revision": 7,
        "document_ids": [document.document_id],
        "documents": [],
    }
    graph.head = lambda: {"revision": 7, "state": "sealed"}
    service.knowledge._pin_release = lambda *args, **kwargs: (deepcopy(release), graph)
    before = deepcopy((release, graph.facts, graph.entities, graph.head()))
    plan = m.preview_migration(
        {"release_id": "old-release", "rationale": "Review future ontology migration"}, actor
    )
    assert plan["preview_only"] is True and plan["applied"] is False
    assert plan["source_release_id"] == "old-release"
    assert (release, graph.facts, graph.entities, graph.head()) == before


def test_failing_complete_regression_is_recorded_but_never_approved(tmp_path):
    service, actor, document, _ = fixture(tmp_path)
    m = manager(service)
    proposed = m.propose_rule(rule(document), actor)
    report = dict(
        schema_version="rule-regression-v1",
        rule_version_id=proposed["id"],
        rule_digest=digest(proposed["record"]),
        evaluator={"name": "fixture", "revision": "v1"},
        case_results=[
            {"case_id": "negative", "passed": False},
            {"case_id": "positive", "passed": True},
        ],
    )
    ref = service.artifacts.put(json.dumps(report).encode(), tenant_id="t", kind="rule-regression")
    receipt = m.record_regression(
        "rule", {"artifact": ref.model_dump(), "expected_version": 1}, actor
    )
    assert not receipt["passed"]
    with pytest.raises(ValidationFailure):
        m.review_rule(
            "rule",
            {
                "state": "accepted",
                "expected_version": 1,
                "rationale": "Attempt",
                "regression_id": receipt["id"],
            },
            actor,
        )
    assert m.rule("rule", actor)["record"]["state"] == "proposed"


def test_regression_receipt_cannot_read_another_tenants_artifact(tmp_path):
    service, actor, document, _ = fixture(tmp_path)
    m = manager(service)
    m.propose_rule(rule(document), actor)
    ref = service.artifacts.put(b"{}", tenant_id="other", kind="rule-regression")
    with pytest.raises(SecurityPolicyError):
        m.record_regression("rule", {"artifact": ref.model_dump(), "expected_version": 1}, actor)


def test_quantity_mismatch_is_not_a_conservative_polarity_conflict(tmp_path):
    service, actor, _, graph = fixture(tmp_path)
    m = manager(service)
    graph.facts[0]["qualifiers"]["quantities"] = [{"value": "25", "unit": "INR"}]
    graph.facts[1]["qualifiers"]["quantities"] = [{"value": "30", "unit": "INR"}]
    assert m.detect_conflicts({"assertion_ids": ["a0", "a1"]}, actor)["items"] == []


def test_migration_requires_the_actual_pinned_sealed_release_revision(tmp_path):
    service, actor, document, graph = fixture(tmp_path)
    m = manager(service)
    release = {
        "id": "old",
        "corpus_id": "default",
        "graph": graph.name,
        "graph_revision": 7,
        "document_ids": [document.document_id],
    }
    service.knowledge._pin_release = lambda *args, **kwargs: (release, graph)
    with pytest.raises(ConflictError):
        m.preview_migration({"release_id": "old", "rationale": "Preview"}, actor)


def test_optional_resolver_is_isolated_and_cannot_expand_identity_or_approve(tmp_path):
    from dataclasses import replace

    service, actor, document, graph = fixture(tmp_path)
    m = manager(service)
    seen = []

    def resolver(**inputs):
        seen.append(inputs)
        inputs["entities"][0]["label"] = "MUTATED ADAPTER COPY"
        return {**inputs["proposal"], "canonical_entity_id": "alias"}

    service.adapters = replace(service.adapters, resolver=resolver)
    request = resolution(document)
    request["basis"] = "evidence_similarity"
    result = m.propose_resolution(request, actor)
    assert (
        result["record"]["canonical_entity_id"] == "alias"
        and result["record"]["state"] == "proposed"
    )
    assert graph.entities["s"]["label"] == "Acme" and len(seen) == 1
    request["id"] = "another"
    service.adapters = replace(
        service.adapters, resolver=lambda **inputs: {**inputs["proposal"], "state": "accepted"}
    )
    with pytest.raises(ValidationFailure):
        m.propose_resolution(request, actor)


def test_conflict_adapter_proposals_are_bounded_and_cannot_invent_endpoints(tmp_path):
    from dataclasses import replace

    from knowledge_docs.knowledge import ConflictSet

    service, actor, document, graph = fixture(tmp_path)
    m = manager(service)
    seen = []

    def detector(assertions):
        seen.append(assertions)
        assertions[0].qualifiers.conditions.append("mutated copy")
        return [
            ConflictSet(
                id="plugin",
                assertion_ids=["a0", "a1"],
                reason="Review opposing source claims",
                document_ids=[document.document_id],
            )
        ]

    service.adapters = replace(service.adapters, conflict_detector=detector)
    result = m.detect_conflicts({"assertion_ids": ["a0", "a1"]}, actor)
    assert len(result["items"]) == 1 and len(seen) == 1
    assert graph.facts[0]["qualifiers"]["conditions"] == []
    service.adapters = replace(
        service.adapters,
        conflict_detector=lambda assertions: [
            ConflictSet(
                id="invented",
                assertion_ids=["a0", "absent"],
                reason="No",
                document_ids=[document.document_id],
            )
        ],
    )
    with pytest.raises(ValidationFailure):
        m.detect_conflicts({"assertion_ids": ["a0", "a1"]}, actor)


def test_regression_artifact_namespace_cannot_be_bypassed_with_parent_segments(tmp_path):
    service, actor, document, _ = fixture(tmp_path)
    m = manager(service)
    m.propose_rule(rule(document), actor)
    ref = service.artifacts.put(b"{}", tenant_id="other", kind="rule-regression")
    forged = ref.model_copy(update={"key": "t/../" + ref.key})
    with pytest.raises(SecurityPolicyError):
        m.record_regression("rule", {"artifact": forged.model_dump(), "expected_version": 1}, actor)
