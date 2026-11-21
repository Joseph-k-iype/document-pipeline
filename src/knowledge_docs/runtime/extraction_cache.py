"""First accepted immutable model window wins across retries."""

from ..errors import ConflictError
from ..intelligence.extraction import CandidateAssertionSet
from .artifacts import ArtifactRef


class AcceptedExtractionOutputs:
    def __init__(self, ledger, artifacts, principal, *, claim=None, admission=None):
        self.ledger, self.artifacts, self.principal = ledger, artifacts, principal
        self.claim, self.admission = claim, admission

    def get(self, key):
        if self.admission:
            self.admission()
        if self.claim:
            self.ledger.assert_claim(self.claim)
        row = self.ledger.get("extraction_window", key, tenant=self.principal.tenant_id)
        result = (
            CandidateAssertionSet.model_validate_json(
                self.artifacts.get(ArtifactRef.model_validate(row["payload"]["artifact"]))
            )
            if row
            else None
        )
        if self.admission:
            self.admission()
        if self.claim:
            self.ledger.assert_claim(self.claim)
        return result

    def accept(self, key, candidate):
        artifact = self.artifacts.put(
            candidate.model_dump_json().encode(),
            tenant_id=self.principal.tenant_id,
            kind="extraction-windows",
            content_type="application/json",
        )
        if self.admission:
            self.admission()
        try:
            record = dict(
                kind="extraction_window",
                id=key,
                payload={"artifact": artifact.model_dump(), "model": candidate.model},
                tenant=self.principal.tenant_id,
                expected_revision=0,
                parents=[
                    p
                    for p in [candidate.document_generation_id, candidate.ontology_version_id]
                    if p
                ],
            )
            if self.claim:
                self.ledger.commit_claim(
                    self.claim, records=[record], actor=self.principal.actor_id
                )
            else:
                self.ledger.put(**record, actor=self.principal.actor_id)
            return candidate
        except ConflictError:
            accepted = self.get(key)
            if accepted is None:
                raise
            return accepted
