"""Frozen source-assessment admission for explicitly strict semantic releases.

Source support, review approval and legacy publication remain separate claims.
Operational assessment rows only locate authoritative immutable graph records.
"""

from ..contracts import ProcessingResult
from ..errors import ConflictError, ResourceLimitError, ValidationFailure
from ..identity import digest
from ..intelligence.extraction import CandidateAssertionSet
from ..intelligence.verification import validate_span
from ..knowledge import VerificationAssessment
from ..semantic import AssertionRecord
from .artifacts import ArtifactRef

PROFILE = "source-assessment-v1"
MAX_ASSERTIONS = 2_000_000


def validate_release_quality(runtime, release, graph, principal):
    """Validate typed immutable release sources, returning a content-free failure."""
    try:
        return _validate_release_quality(runtime, release, graph, principal)
    except (ValueError, KeyError, TypeError) as exc:
        raise ValidationFailure("Strict semantic source or assessment manifest is invalid") from exc


def _validate_release_quality(runtime, release, graph, principal):
    """Freeze or validate strict evidence; mutate and return the release manifest.

    Call before sealing to freeze assessment identities and again against the
    sealed revision. Observation never upgrades or re-assesses legacy content.
    """
    mode = release.get(
        "verification_mode", getattr(runtime.settings, "verification_mode", "observation")
    )
    if release.get("semantic_profile") == "qualified-v2":
        mode = "strict"
    if mode not in {"strict", "observation"}:
        raise ValidationFailure("Unknown release source-assessment mode")
    release["verification_mode"] = mode
    if mode == "observation":
        release["semantic_profile"] = "legacy-observation"
        return release
    if graph.head()["revision"] != release["graph_revision"]:
        raise ConflictError("Strict semantic validation requires the pinned graph revision")
    documents = {}
    candidates: dict[str, tuple[AssertionRecord, str]] = {}
    source_manifest_digest = digest(
        [(d["id"], d["result"], d.get("graph_link_candidates", [])) for d in release["documents"]]
    )
    for metadata in release["documents"]:
        document_id = metadata["id"]
        runtime.authorization.require_document(principal, document_id)
        result = ProcessingResult.model_validate_json(
            runtime.artifacts.get(ArtifactRef.model_validate(metadata["result"]))
        )
        document = result.document
        if (
            document.document_id != document_id
            or document.generation_id != metadata["generation_id"]
            or document.quality.status != "complete"
        ):
            raise ValidationFailure("Strict quality requires complete frozen source generations")
        documents[document_id] = document
        for reference in metadata.get("graph_link_candidates", []):
            candidate = CandidateAssertionSet.model_validate_json(
                runtime.artifacts.get(ArtifactRef.model_validate(reference["artifact"]))
            )
            if (
                candidate.id != reference["id"]
                or not candidate.complete
                or reference.get("parse_generation_id") != document.generation_id
                or reference.get("processing_generation") != candidate.document_generation_id
            ):
                raise ValidationFailure(
                    "Strict quality requires frozen parse-matched accepted candidates"
                )
            for assertion in candidate.assertions:
                if assertion.id in candidates and candidates[assertion.id][0] != assertion:
                    raise ValidationFailure("Frozen candidate identities have conflicting content")
                grounding = [
                    span
                    for span in candidate.assertion_grounding
                    if span.assertion_id == assertion.id
                ]
                if not grounding:
                    raise ValidationFailure(
                        "Strict quality requires exact frozen candidate grounding"
                    )
                for span in grounding:
                    from ..knowledge import SourceSpan

                    validate_span(
                        document,
                        SourceSpan(
                            document_id=document_id,
                            generation_id=document.generation_id,
                            **span.model_dump(exclude={"assertion_id"}),
                        ),
                    )
                    if not set(span.evidence_refs) <= set(assertion.evidence_refs):
                        raise ValidationFailure(
                            "Candidate grounding differs from assertion support"
                        )
                candidates[assertion.id] = (assertion, candidate.id)
                if len(candidates) > MAX_ASSERTIONS:
                    raise ResourceLimitError(
                        "Strict semantic candidate scan exceeds its corpus budget"
                    )
    existing = release.get("knowledge_manifest")
    if release.get("semantic_profile") == "qualified-v2" and existing is None:
        raise ValidationFailure("Qualified release is missing its frozen assessment manifest")
    frozen = {}
    if existing is not None:
        if (
            not isinstance(existing, dict)
            or existing.get("profile") != PROFILE
            or existing.get("graph_revision") != release["graph_revision"]
            or existing.get("source_manifest_digest") != source_manifest_digest
        ):
            raise ValidationFailure("Frozen strict assessment manifest has changed scope")
        for entry in existing.get("assessments", []):
            if entry["assertion_id"] in frozen:
                raise ValidationFailure("Duplicate frozen assessment identities")
            frozen[entry["assertion_id"]] = entry
    located: dict[str, list[tuple[str, dict]]] = {}
    if existing is None:
        for count, row in enumerate(runtime._iter_records("knowledge_assessment", principal), 1):
            if count > MAX_ASSERTIONS:
                raise ResourceLimitError(
                    "Strict assessment lookup exceeds its explicit corpus budget"
                )
            payload = row["payload"]
            located.setdefault(payload.get("assertion_id"), []).append((row["id"], payload))
    entries = []
    observed = set()
    for batch in runtime._release_assertion_batches(
        graph,
        principal,
        document_ids=release["document_ids"],
        expected_revision=release["graph_revision"],
    ):
        for value in batch:
            assertion = AssertionRecord.model_validate(
                {key: value[key] for key in AssertionRecord.model_fields if key in value}
            )
            if assertion.id in observed:
                raise ValidationFailure("Duplicate published assertion in strict validation")
            observed.add(assertion.id)
            if len(observed) > MAX_ASSERTIONS:
                raise ResourceLimitError("Strict semantic assertions exceed their corpus budget")
            if assertion.state != "human_verified":
                raise ValidationFailure(
                    "Strict semantic release requires explicit human review approval"
                )
            if (
                assertion.schema_version != 2
                or assertion.qualifiers is None
                or not assertion.support_groups
            ):
                raise ValidationFailure(
                    "Strict semantic release requires qualified v2 source claims"
                )
            for group in assertion.support_groups:
                if not set(group.document_ids) <= set(assertion.document_ids) or not set(
                    group.evidence_refs
                ) <= set(assertion.evidence_refs):
                    raise ValidationFailure(
                        "Qualified support groups differ from original source dependencies"
                    )
            accepted = candidates.get(assertion.id)
            if accepted is None or accepted[0].model_dump(
                exclude={"state"}
            ) != assertion.model_dump(exclude={"state"}):
                raise ValidationFailure(
                    "Published assertion differs from its frozen accepted candidate"
                )
            original, candidate_id = accepted
            candidate_digest = digest(original)
            options: list[tuple[str, dict | None]]
            if existing is not None:
                entry = frozen.get(assertion.id)
                if entry is None:
                    raise ValidationFailure(
                        "Published assertion lacks its frozen source assessment"
                    )
                options = [(entry["assessment_id"], None)]
            else:
                options = [
                    (id, payload)
                    for id, payload in located.get(assertion.id, [])
                    if payload.get("candidate_digest") == candidate_digest
                ]
            selected = None
            for assessment_id, _payload in sorted(options):
                raw_assessment = runtime.knowledge.assessment(assessment_id, principal)
                assessment = VerificationAssessment.model_validate(
                    raw_assessment.model_dump()
                    if isinstance(raw_assessment, VerificationAssessment)
                    else raw_assessment
                )
                if (
                    assessment.id != assessment_id
                    or assessment.assertion_id != assertion.id
                    or assessment.candidate_digest != candidate_digest
                    or assessment.status != "supported"
                    or not assessment.complete
                    or assessment.profile_revision != PROFILE
                    or not assessment.evidence
                ):
                    continue
                source_ids = {
                    assessment_span.document_id for assessment_span in assessment.evidence
                }
                if not set(assertion.document_ids) <= source_ids:
                    continue
                valid = True
                for assessment_span in assessment.evidence:
                    source = documents.get(assessment_span.document_id)
                    if (
                        source is None
                        or assessment.document_generation_id != source.generation_id
                        or assessment_span.generation_id != source.generation_id
                        or not assessment_span.evidence_refs
                        or not set(assessment_span.evidence_refs) <= set(assertion.evidence_refs)
                    ):
                        valid = False
                        break
                    validate_span(source, assessment_span)
                if not valid:
                    continue
                selected = dict(
                    assertion_id=assertion.id,
                    assessment_id=assessment.id,
                    assessment_digest=digest(assessment),
                    candidate_digest=candidate_digest,
                    document_generation_id=assessment.document_generation_id,
                    candidate_id=candidate_id,
                )
                record = runtime.ledger.get(
                    "knowledge_assessment", assessment_id, tenant=principal.tenant_id
                )
                if record is None or not record["payload"].get("digest"):
                    raise ValidationFailure(
                        "Source assessment is missing its authoritative record receipt"
                    )
                selected["record_digest"] = record["payload"]["digest"]
                if existing is not None:
                    if any(entry.get(key) != value for key, value in selected.items()):
                        raise ValidationFailure(
                            "Frozen source assessment identity or payload changed"
                        )
                    selected = entry
                break
            if selected is None:
                raise ValidationFailure(
                    "Strict semantic release lacks a supported matching source assessment"
                )
            entries.append(selected)
    if existing is not None and set(frozen) != observed:
        raise ValidationFailure("Frozen assessment manifest differs from published assertions")
    if graph.head()["revision"] != release["graph_revision"]:
        raise ConflictError("Graph changed during strict source-assessment validation")
    release["knowledge_manifest"] = dict(
        profile=PROFILE,
        graph_revision=release["graph_revision"],
        source_manifest_digest=source_manifest_digest,
        assessments=sorted(entries, key=lambda entry: entry["assertion_id"]),
    )
    release["semantic_profile"] = "qualified-v2"
    return release
