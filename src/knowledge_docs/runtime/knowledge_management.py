"""Reviewed, immutable management proposals over the authoritative knowledge graph.

Accepted identity decisions are display mappings only. Rules remain inactive data.
Migration artifacts are previews: this module never rewrites source assertions,
clones a graph, edits an ontology, or changes a publication pointer.
"""

import json
import re
from collections import defaultdict
from copy import deepcopy
from typing import Literal

from pydantic import Field, ValidationError, model_validator

from ..contracts import Contract, ProcessingResult
from ..errors import (
    ConflictError,
    InputValidationError,
    ResourceLimitError,
    SecurityPolicyError,
    ValidationFailure,
)
from ..identity import digest, identifier
from ..intelligence.verification import detect_conflicts
from ..knowledge import ConflictSet, ResolutionDecision, RuleProposal
from ..semantic import AssertionRecord
from .artifacts import ArtifactRef, safe_component


class SourceBudget(Contract):
    max_source_codepoints: int = Field(default=200000, ge=1, le=1000000)
    max_source_utf8_bytes: int = Field(default=800000, ge=4, le=4000000)


class ResolutionProposalRequest(ResolutionDecision):
    corpus_id: str = Field(default="default", min_length=1, max_length=128)


class ResolutionReviewRequest(Contract):
    state: Literal["accepted", "rejected", "superseded"]
    expected_version: int = Field(ge=1)
    rationale: str = Field(min_length=1, max_length=2000)


class ConflictDetectionRequest(SourceBudget):
    assertion_ids: list[str] = Field(min_length=2, max_length=200)
    corpus_id: str = Field(default="default", min_length=1, max_length=128)


class RuleProposalRequest(SourceBudget):
    proposal: RuleProposal
    document_ids: list[str] = Field(min_length=1, max_length=200)
    evidence_refs: list[str] = Field(min_length=1, max_length=200)
    corpus_id: str = Field(default="default", min_length=1, max_length=128)


class RuleRegressionRequest(Contract):
    artifact: ArtifactRef
    expected_version: int = Field(ge=1)


class RuleReviewRequest(Contract):
    state: Literal["accepted", "rejected"]
    expected_version: int = Field(ge=1)
    rationale: str = Field(min_length=1, max_length=2000)
    regression_id: str | None = Field(default=None, min_length=1, max_length=256)


class RegressionCaseResult(Contract):
    case_id: str = Field(min_length=1, max_length=256)
    passed: bool = Field(strict=True)


class RuleRegressionReport(Contract):
    schema_version: Literal["rule-regression-v1"]
    rule_version_id: str = Field(min_length=1, max_length=256)
    rule_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    evaluator: dict[str, str] = Field(min_length=2, max_length=10)
    case_results: list[RegressionCaseResult] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def evaluator_contract(self):
        if not self.evaluator.get("name") or not self.evaluator.get("revision"):
            raise ValueError("Regression evaluator requires a pinned name and revision")
        if len({case.case_id for case in self.case_results}) != len(self.case_results):
            raise ValueError("Regression case identities must be unique")
        return self


class MigrationPreviewRequest(Contract):
    release_id: str = Field(min_length=1, max_length=256)
    corpus_id: str = Field(default="default", min_length=1, max_length=128)
    target_ontology_version_id: str | None = Field(default=None, min_length=1, max_length=256)
    resolution_ids: list[str] = Field(default_factory=list, max_length=200)
    rule_ids: list[str] = Field(default_factory=list, max_length=200)
    rationale: str = Field(min_length=1, max_length=2000)


def _parse(model, value):
    try:
        return model.model_validate(value.model_dump() if hasattr(value, "model_dump") else value)
    except (ValidationError, ValueError, TypeError) as exc:
        raise InputValidationError(
            "Knowledge management request violates its bounded contract"
        ) from exc


class KnowledgeManagement:
    def __init__(self, runtime):
        self.runtime = runtime

    def _author(self, principal, corpus="default", *, operator=False):
        self.runtime._check_execution()
        if operator:
            principal.require_role("operator")
        self.runtime._require_authoring(principal, corpus)

    def _scope(self, document_ids, evidence_refs, principal, *, frozen=None, budget=None):
        """Prove current ACLs and membership in original immutable source evidence."""
        budget = budget or SourceBudget()
        if (
            not 1 <= len(document_ids) <= 200
            or not evidence_refs
            or len(evidence_refs) > 200
            or len(set(document_ids)) != len(document_ids)
            or any(
                not isinstance(value, str) or not value for value in [*document_ids, *evidence_refs]
            )
        ):
            raise ValidationFailure(
                "Management proposals require bounded original source dependencies"
            )
        epoch = self.runtime.authorization.epoch(principal.tenant_id)
        by_id = {item["document_id"]: item for item in frozen or []}
        sources, manifest, points, size = {}, [], 0, 0
        available: set[str] = set()
        for document_id in sorted(document_ids):
            self.runtime._check_execution()
            self.runtime.authorization.require_document(principal, document_id)
            reference = (
                by_id[document_id]["result"]
                if frozen is not None
                else self.runtime._get("document", document_id, principal)["payload"]["result"]
            )
            result = ProcessingResult.model_validate_json(
                self.runtime.artifacts.get(ArtifactRef.model_validate(reference))
            )
            document = result.document
            if document.document_id != document_id or document.quality.status != "complete":
                raise ValidationFailure(
                    "Management evidence requires complete original source artifacts"
                )
            if frozen is not None and document.generation_id != by_id[document_id]["generation_id"]:
                raise ValidationFailure("Frozen management source generation changed")
            points += sum(len(block.text) for block in document.blocks)
            size += sum(len(block.text.encode("utf-8")) for block in document.blocks)
            if points > budget.max_source_codepoints or size > budget.max_source_utf8_bytes:
                raise ResourceLimitError("Management evidence exceeds its native source budget")
            available.update(item.evidence_id for item in document.evidence)
            sources[document_id] = document
            manifest.append(
                dict(
                    document_id=document_id, generation_id=document.generation_id, result=reference
                )
            )
        if not set(evidence_refs) <= available:
            raise ValidationFailure(
                "Management evidence references are outside their original source closure"
            )
        for document_id in document_ids:
            self.runtime.authorization.require_document(principal, document_id)
        self.runtime.authorization.check_epoch(principal.tenant_id, epoch)
        return sources, manifest, epoch

    def _head(self, family, logical_id, principal):
        row = self.runtime.ledger.get("knowledge_" + family, logical_id, tenant=principal.tenant_id)
        if row is None:
            raise InputValidationError("Requested management record is unavailable")
        value = self.runtime.knowledge._read(row["payload"]["ref"], principal)
        if value["logical_id"] != logical_id or value["version"] != row["payload"]["version"]:
            raise ValidationFailure("Management locator differs from its authoritative record")
        self._author(principal, value["corpus_id"])
        model = {"resolution": ResolutionDecision, "rule": RuleProposal, "conflict": ConflictSet}[
            family
        ]
        parsed = _parse(model, value["record"])
        if parsed.id != value["id"]:
            raise ValidationFailure(
                "Management contract identity differs from its immutable version"
            )
        self._scope(
            value["document_ids"],
            value["evidence_refs"],
            principal,
            frozen=value["source_manifest"],
            budget=_parse(SourceBudget, value.get("source_budget", {})),
        )
        return row, value

    def _persist(
        self,
        family,
        logical_id,
        record,
        documents,
        evidence,
        principal,
        *,
        corpus="default",
        previous=None,
        extra=None,
        budget=None,
    ):
        budget = budget or _parse(
            SourceBudget, previous.get("source_budget", {}) if previous else {}
        )
        sources, manifest, epoch = self._scope(
            documents,
            evidence,
            principal,
            frozen=previous["source_manifest"] if previous else None,
            budget=budget,
        )
        version = previous["version"] + 1 if previous else 1
        previous_id = previous["id"] if previous else None
        body = record.model_dump(mode="json") if hasattr(record, "model_dump") else dict(record)
        version_id = identifier(
            family + "-version",
            logical_id,
            version,
            previous_id,
            body,
            principal.actor_id,
            manifest,
            extra or {},
        )
        body["id"] = version_id
        value = dict(
            id=version_id,
            logical_id=logical_id,
            version=version,
            previous_id=previous_id,
            corpus_id=corpus,
            record=body,
            document_ids=documents,
            evidence_refs=evidence,
            source_manifest=manifest,
            source_budget={key: getattr(budget, key) for key in SourceBudget.model_fields},
            actor_id=principal.actor_id,
            **(extra or {}),
        )
        ref = self.runtime.knowledge._put(value, family, principal, corpus=corpus)
        self.runtime.authorization.check_epoch(principal.tenant_id, epoch)
        head = self.runtime.ledger.get(
            "knowledge_" + family, logical_id, tenant=principal.tenant_id
        )
        expected = version - 1
        if head and head["payload"]["ref"]["record_id"] == version_id:
            return value
        if (head["payload"]["version"] if head else 0) != expected:
            raise ConflictError("Management record changed during review")
        locator = dict(
            ref=ref,
            logical_id=logical_id,
            version=version,
            previous_id=previous_id,
            corpus_id=corpus,
        )
        if (
            self.runtime.ledger.get(
                "knowledge_" + family + "_version", version_id, tenant=principal.tenant_id
            )
            is None
        ):
            self.runtime._save(
                "knowledge_" + family + "_version",
                version_id,
                locator,
                principal,
                expected_revision=0,
                parents=[logical_id, *documents],
            )
        self.runtime._save(
            "knowledge_" + family,
            logical_id,
            locator,
            principal,
            expected_revision=head["revision"] if head else 0,
            parents=[version_id, *documents],
        )
        return value

    def propose_resolution(self, request, principal, *, corpus="default"):
        request = _parse(ResolutionProposalRequest, request)
        corpus = request.corpus_id if request.corpus_id != "default" else corpus
        self._author(principal, corpus)
        if request.state != "proposed" or request.actor_id not in (None, principal.actor_id):
            raise ValidationFailure(
                "Resolution proposals cannot approve themselves or impersonate reviewers"
            )
        sources, _, _ = self._scope(request.document_ids, request.evidence_refs, principal)
        graph = self.runtime.graph_for(principal, corpus)
        head = graph.head()
        entities = graph.entities_by_ids(request.entity_ids)
        if len(entities) != len(request.entity_ids) or {v["id"] for v in entities} != set(
            request.entity_ids
        ):
            raise ValidationFailure(
                "Resolution endpoints must remain existing original entity identities"
            )
        if any(
            not any(
                entity["label"] in block.text
                and bool(set(block.evidence_refs) & set(request.evidence_refs))
                for source in sources.values()
                for block in source.blocks
            )
            for entity in entities
        ):
            raise ValidationFailure(
                "Resolution entity labels are absent from the supplied original source evidence"
            )
        decision = ResolutionDecision.model_validate(
            request.model_dump(exclude={"corpus_id"}) | {"actor_id": principal.actor_id}
        )
        resolver = self.runtime.adapters.resolver
        if resolver is not None and request.basis != "manual":
            method = getattr(resolver, "propose", resolver)
            if not callable(method):
                raise ValidationFailure("Identity resolver must implement a pure proposal callable")
            inputs = deepcopy(
                dict(
                    proposal=decision.model_dump(mode="json"),
                    entities=entities,
                    sources=[
                        {
                            "document_id": source.document_id,
                            "generation_id": source.generation_id,
                            "blocks": [
                                {
                                    "block_id": block.block_id,
                                    "text": block.text,
                                    "evidence_refs": block.evidence_refs,
                                }
                                for block in source.blocks
                                if set(block.evidence_refs) & set(request.evidence_refs)
                            ],
                        }
                        for source in sources.values()
                    ],
                )
            )
            proposed = _parse(ResolutionDecision, method(**inputs))
            if (
                proposed.id != decision.id
                or proposed.state != "proposed"
                or proposed.basis != decision.basis
                or set(proposed.entity_ids) != set(decision.entity_ids)
                or set(proposed.document_ids) != set(decision.document_ids)
                or set(proposed.evidence_refs) != set(decision.evidence_refs)
                or proposed.actor_id not in (None, principal.actor_id)
                or proposed.supersedes != decision.supersedes
            ):
                raise ValidationFailure(
                    "Identity resolver changed admitted identities, source closure or approval"
                )
            decision = proposed.model_copy(
                update={
                    "entity_ids": decision.entity_ids,
                    "document_ids": decision.document_ids,
                    "evidence_refs": decision.evidence_refs,
                    "actor_id": principal.actor_id,
                }
            )
        with self.runtime.ledger.corpus_guard(
            principal.tenant_id, identifier("resolution-review", request.id), exclusive=True
        ):
            old = self.runtime.ledger.get(
                "knowledge_resolution", request.id, tenant=principal.tenant_id
            )
            if old:
                _, existing = self._head("resolution", request.id, principal)
                comparable = {**existing["record"], "id": request.id}
                if existing["version"] == 1 and comparable == decision.model_dump(mode="json"):
                    return existing
                raise ConflictError(
                    "Resolution logical identity already has different accepted history"
                )
            if graph.head() != head:
                raise ConflictError("Source graph changed during identity proposal")
            return self._persist(
                "resolution",
                request.id,
                decision,
                request.document_ids,
                request.evidence_refs,
                principal,
                corpus=corpus,
            )

    def resolution(self, id, principal):
        return self._head("resolution", id, principal)[1]

    def review_resolution(self, id, request, principal):
        request = _parse(ResolutionReviewRequest, request)
        self._author(principal, operator=True)
        with self.runtime.ledger.corpus_guard(
            principal.tenant_id, identifier("resolution-review", id), exclusive=True
        ):
            _, old = self._head("resolution", id, principal)
            if old["version"] != request.expected_version:
                raise ConflictError("Resolution review expected a different immutable version")
            state = old["record"]["state"]
            allowed = {"proposed": {"accepted", "rejected"}, "accepted": {"superseded"}}
            if request.state not in allowed.get(state, set()):
                raise ConflictError("Resolution review transition is not allowed")
            decision = ResolutionDecision.model_validate(
                {
                    **old["record"],
                    "state": request.state,
                    "rationale": request.rationale,
                    "actor_id": principal.actor_id,
                    "supersedes": old["id"],
                }
            )
            return self._persist(
                "resolution",
                id,
                decision,
                old["document_ids"],
                old["evidence_refs"],
                principal,
                corpus=old["corpus_id"],
                previous=old,
            )

    def resolution_history(self, id, principal, *, limit=200):
        if not 1 <= limit <= 200:
            raise InputValidationError("Resolution history limit must be 1..200")
        _, current = self._head("resolution", id, principal)
        items: list[dict] = []
        while current is not None and len(items) < limit:
            items.append(current)
            previous = current["previous_id"]
            if previous is None:
                current = None
                break
            row = self.runtime._get("knowledge_resolution_version", previous, principal)
            current = self.runtime.knowledge._read(row["payload"]["ref"], principal)
            self._scope(
                current["document_ids"],
                current["evidence_refs"],
                principal,
                frozen=current["source_manifest"],
                budget=_parse(SourceBudget, current.get("source_budget", {})),
            )
        return dict(items=list(reversed(items)), complete=current is None)

    def detect_conflicts(self, request, principal):
        request = _parse(ConflictDetectionRequest, request)
        self._author(principal, request.corpus_id)
        if len(set(request.assertion_ids)) != len(request.assertion_ids):
            raise ValidationFailure("Conflict assertion identities must be unique")
        graph = self.runtime.graph_for(principal, request.corpus_id)
        head = graph.head()
        values = graph.assertions_by_ids(request.assertion_ids)
        if len(values) != len(request.assertion_ids) or {v["id"] for v in values} != set(
            request.assertion_ids
        ):
            raise ValidationFailure("Conflict detection requires every explicit assertion endpoint")
        assertions = [AssertionRecord.model_validate(v) for v in values]
        documents = sorted({d for value in assertions for d in value.document_ids})
        evidence = sorted({e for value in assertions for e in value.evidence_refs})
        sources, _, _ = self._scope(documents, evidence, principal, budget=request)
        groups = defaultdict(list)
        for assertion in assertions:
            available = {
                region.evidence_id
                for document_id in assertion.document_ids
                for region in sources[document_id].evidence
            }
            if not set(assertion.evidence_refs) <= available:
                raise ValidationFailure(
                    "Conflict assertion evidence crosses its declared source closure"
                )
            if assertion.state in {"rejected", "retracted", "superseded"}:
                continue
            quantities = (
                tuple(sorted((q.value, q.unit or "") for q in assertion.qualifiers.quantities))
                if assertion.qualifiers
                else ()
            )
            groups[(assertion.datatype, assertion.language, quantities)].append(assertion)
        results = []
        detector = self.runtime.adapters.conflict_detector
        method_name = "matching-qualified-polarity-v1"
        if detector is None:
            proposals = [
                proposal for group in groups.values() for proposal in detect_conflicts(group)
            ]
        else:
            method = getattr(detector, "detect", detector)
            if not callable(method):
                raise ValidationFailure("Conflict detector must implement a pure proposal callable")
            proposed = method(
                deepcopy(tuple(value for group in groups.values() for value in group))
            )
            if not isinstance(proposed, (list, tuple)) or len(proposed) > 200:
                raise ResourceLimitError("Conflict adapter exceeded its bounded proposal contract")
            proposals = [_parse(ConflictSet, value) for value in proposed]
            method_name = "host-conflict-proposals; semantic-review-required"
        eligible = {value.id: value for group in groups.values() for value in group}
        seen = set()
        for proposal in proposals:
            selected = set(proposal.assertion_ids)
            if not selected <= set(eligible) or len(selected) != len(proposal.assertion_ids):
                raise ValidationFailure(
                    "Conflict adapter invented or duplicated assertion identities"
                )
            expected_documents = {
                document_id for id in selected for document_id in eligible[id].document_ids
            }
            if (
                proposal.state != "open"
                or proposal.resolution_id is not None
                or set(proposal.document_ids) != expected_documents
            ):
                raise ValidationFailure(
                    "Conflict adapter changed approval or original source closure"
                )
            if tuple(sorted(selected)) in seen:
                raise ValidationFailure("Conflict adapter returned duplicate identity groups")
            seen.add(tuple(sorted(selected)))
            logical = identifier(
                "conflict-proposal", graph.name, head, proposal.id, digest(proposal)
            )
            conflict = ConflictSet.model_validate(proposal.model_dump() | {"id": logical})
            old = self.runtime.ledger.get("knowledge_conflict", logical, tenant=principal.tenant_id)
            if old:
                results.append(self.conflict(logical, principal))
            else:
                results.append(
                    self._persist(
                        "conflict",
                        logical,
                        conflict,
                        documents,
                        evidence,
                        principal,
                        corpus=request.corpus_id,
                        extra={
                            "source_graph": graph.name,
                            "source_graph_revision": head["revision"],
                        },
                        budget=request,
                    )
                )
        if graph.head() != head:
            raise ConflictError("Source graph changed during bounded conflict inspection")
        return dict(
            items=results,
            complete=True,
            scanned=len(assertions),
            method=method_name,
        )

    def conflict(self, id, principal):
        return self._head("conflict", id, principal)[1]

    def propose_rule(self, request, principal):
        request = _parse(RuleProposalRequest, request)
        self._author(principal, request.corpus_id)
        proposal = request.proposal
        allowed = {
            "predicate_uri",
            "class_uri",
            "domain",
            "media_type",
            "polarity",
            "modality",
            "language",
        }
        if (
            proposal.state != "proposed"
            or not proposal.conditions
            or set(proposal.conditions) - allowed
            or any(not value or len(value) > 2000 for value in proposal.conditions.values())
            or len(set(proposal.regression_case_ids)) != len(proposal.regression_case_ids)
        ):
            raise ValidationFailure(
                "Rules must be bounded declarative proposals with unique regression cases"
            )
        self._scope(request.document_ids, request.evidence_refs, principal, budget=request)
        with self.runtime.ledger.corpus_guard(
            principal.tenant_id, identifier("rule-review", proposal.id), exclusive=True
        ):
            if self.runtime.ledger.get("knowledge_rule", proposal.id, tenant=principal.tenant_id):
                raise ConflictError("Rule identity already has immutable review history")
            return self._persist(
                "rule",
                proposal.id,
                proposal,
                request.document_ids,
                request.evidence_refs,
                principal,
                corpus=request.corpus_id,
                extra={"execution_enabled": False},
                budget=request,
            )

    def rule(self, id, principal):
        return self._head("rule", id, principal)[1]

    def record_regression(self, id, request, principal):
        request = _parse(RuleRegressionRequest, request)
        _, rule = self._head("rule", id, principal)
        self._author(principal, rule["corpus_id"], operator=True)
        if rule["version"] != request.expected_version or rule["record"]["state"] != "proposed":
            raise ConflictError("Regression receipt requires the exact proposed rule version")
        parts = request.artifact.key.split("/")
        if (
            len(parts) not in (3, 4)
            or parts[0] != principal.tenant_id
            or request.artifact.size > 1_000_000
            or not re.fullmatch(r"[0-9a-f]{64}", parts[2])
            or parts[2] != request.artifact.sha256
            or (len(parts) == 4 and not re.fullmatch(r"[0-9a-f]{32}", parts[3]))
        ):
            raise SecurityPolicyError(
                "Regression artifact is outside its admitted tenant, namespace or byte budget"
            )
        safe_component(parts[0])
        safe_component(parts[1])
        try:
            raw = json.loads(self.runtime.artifacts.get(request.artifact))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ValidationFailure(
                "Regression artifact is not a valid JSON evaluation receipt"
            ) from exc
        report = _parse(RuleRegressionReport, raw)
        expected = set(rule["record"]["regression_case_ids"])
        if (
            report.rule_version_id != rule["id"]
            or report.rule_digest != digest(rule["record"])
            or {case.case_id for case in report.case_results} != expected
        ):
            raise ValidationFailure(
                "Regression receipt does not cover the exact immutable rule and case set"
            )
        value = dict(
            id=identifier(
                "rule-regression", rule["id"], request.artifact.sha256, principal.actor_id
            ),
            rule_id=id,
            rule_version_id=rule["id"],
            rule_digest=report.rule_digest,
            case_ids=sorted(expected),
            passed=all(case.passed for case in report.case_results),
            complete=True,
            artifact=request.artifact.model_dump(),
            evaluator=report.evaluator,
            actor_id=principal.actor_id,
            document_ids=rule["document_ids"],
            evidence_refs=rule["evidence_refs"],
            source_manifest=rule["source_manifest"],
        )
        ref = self.runtime.knowledge._put(
            value, "rule_regression", principal, corpus=rule["corpus_id"]
        )
        if (
            self.runtime.ledger.get(
                "knowledge_rule_regression", value["id"], tenant=principal.tenant_id
            )
            is None
        ):
            self.runtime._save(
                "knowledge_rule_regression",
                value["id"],
                ref,
                principal,
                expected_revision=0,
                parents=[rule["id"]],
            )
        return value

    def review_rule(self, id, request, principal):
        request = _parse(RuleReviewRequest, request)
        self._author(principal, operator=True)
        with self.runtime.ledger.corpus_guard(
            principal.tenant_id, identifier("rule-review", id), exclusive=True
        ):
            _, old = self._head("rule", id, principal)
            if old["version"] != request.expected_version or old["record"]["state"] != "proposed":
                raise ConflictError("Rule approval requires its exact proposed version")
            if request.state == "accepted":
                if request.regression_id is None:
                    raise ValidationFailure(
                        "Rule approval requires a separately recorded passing regression receipt"
                    )
                ref = self.runtime._get(
                    "knowledge_rule_regression", request.regression_id, principal
                )["payload"]
                receipt = self.runtime.knowledge._read(ref, principal)
                if (
                    receipt["rule_version_id"] != old["id"]
                    or receipt["rule_digest"] != digest(old["record"])
                    or not receipt["passed"]
                    or not receipt["complete"]
                    or set(receipt["case_ids"]) != set(old["record"]["regression_case_ids"])
                ):
                    raise ValidationFailure(
                        "Rule regression receipt is incomplete, failing or bound to another version"
                    )
                self._scope(
                    receipt["document_ids"],
                    receipt["evidence_refs"],
                    principal,
                    frozen=receipt["source_manifest"],
                )
            body = RuleProposal.model_validate(
                old["record"] | {"state": request.state, "rationale": request.rationale}
            )
            return self._persist(
                "rule",
                id,
                body,
                old["document_ids"],
                old["evidence_refs"],
                principal,
                corpus=old["corpus_id"],
                previous=old,
                extra={"execution_enabled": False, "regression_id": request.regression_id},
            )

    def preview_migration(self, request, principal):
        request = _parse(MigrationPreviewRequest, request)
        self._author(principal, request.corpus_id, operator=True)
        release, graph = self.runtime.knowledge._pin_release(
            request.corpus_id, request.release_id, principal, authoring=True
        )
        if len(release["document_ids"]) > 200:
            raise ResourceLimitError(
                "Migration preview exceeds its explicit source authorization budget"
            )
        epoch = self.runtime.authorization.epoch(principal.tenant_id)
        for document_id in release["document_ids"]:
            self.runtime.authorization.require_document(principal, document_id)
        head = graph.head()
        if head != {"revision": release["graph_revision"], "state": "sealed"}:
            raise ConflictError("Migration preview requires the pinned sealed release graph")
        resolutions = [self.resolution(id, principal) for id in request.resolution_ids]
        rules = [self.rule(id, principal) for id in request.rule_ids]
        if any(value["record"]["state"] != "accepted" for value in [*resolutions, *rules]):
            raise ValidationFailure(
                "Migration preview can reference only explicitly accepted management versions"
            )
        if any(value["corpus_id"] != request.corpus_id for value in [*resolutions, *rules]):
            raise ValidationFailure("Migration management versions belong to another corpus")
        dependencies = sorted(
            {
                *release["document_ids"],
                *(
                    document_id
                    for value in [*resolutions, *rules]
                    for document_id in value["document_ids"]
                ),
            }
        )
        if len(dependencies) > 200:
            raise ResourceLimitError(
                "Migration preview dependency closure exceeds its explicit budget"
            )
        for document_id in dependencies:
            self.runtime.authorization.require_document(principal, document_id)
        if request.target_ontology_version_id:
            self.runtime._get("ontology_version", request.target_ontology_version_id, principal)
        value = dict(
            id="",
            preview_only=True,
            applied=False,
            source_release_id=release["id"],
            source_release_digest=digest(release),
            source_graph=release["graph"],
            source_graph_revision=release["graph_revision"],
            target_ontology_version_id=request.target_ontology_version_id,
            rationale=request.rationale,
            resolution_versions=[v["id"] for v in resolutions],
            rule_versions=[v["id"] for v in rules],
            display_mappings=[
                dict(
                    entity_ids=v["record"]["entity_ids"],
                    canonical_entity_id=v["record"]["canonical_entity_id"],
                )
                for v in resolutions
            ],
            execution_enabled=False,
            document_ids=dependencies,
            actor_id=principal.actor_id,
            required_actions=[
                "Construct a separately reviewed draft",
                "Revalidate original evidence and explicit approvals",
                "Publish only through the existing release workflow",
            ],
        )
        value["id"] = identifier("migration-preview", value)
        if graph.head() != head:
            raise ConflictError("Pinned release graph changed during migration preview")
        ref = self.runtime.knowledge._put(
            value, "migration_preview", principal, corpus=request.corpus_id
        )
        self.runtime.authorization.check_epoch(principal.tenant_id, epoch)
        if (
            self.runtime.ledger.get(
                "knowledge_migration_preview", value["id"], tenant=principal.tenant_id
            )
            is None
        ):
            self.runtime._save(
                "knowledge_migration_preview",
                value["id"],
                ref,
                principal,
                expected_revision=0,
                parents=[release["id"]],
            )
        return value
