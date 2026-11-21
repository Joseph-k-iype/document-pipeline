"""One accepted immutable result per full input/producer identity.

Duplicate external requests remain possible after uncertainty. CAS decides the
accepted result and every caller reloads that winner instead of its own output.
"""

import json
import math

from ..contracts import Contract
from ..errors import ConflictError, ValidationFailure
from ..identity import digest, identifier
from .artifacts import ArtifactRef


class AcceptedOutput(Contract):
    key: str
    artifact: ArtifactRef
    input_digest: str
    producer: dict
    acceptance_id: str
    provenance: dict | None = None
    envelope_artifact: ArtifactRef | None = None


class AcceptedOutputStore:
    def __init__(
        self, ledger, artifacts, principal, *, claim=None, kind="accepted_output", admission=None
    ):
        self.ledger, self.artifacts, self.principal = ledger, artifacts, principal
        self.claim, self.kind, self.admission = claim, kind, admission

    def get(self, key):
        if self.admission:
            self.admission()
        if self.claim:
            self.ledger.assert_claim(self.claim)
        row = self.ledger.get(self.kind, key, tenant=self.principal.tenant_id)
        if not row:
            return None
        result = AcceptedOutput.model_validate(row["payload"])
        self.artifacts.get(result.artifact)  # checksum and immutable artifact existence
        if self.admission:
            self.admission()
        if self.claim:
            self.ledger.assert_claim(self.claim)
        return result

    def accept(
        self,
        key,
        artifact,
        *,
        input_digest,
        producer,
        claim=None,
        parents=None,
        provenance=None,
        envelope_artifact=None,
    ):
        artifact = ArtifactRef.model_validate(artifact)
        if artifact.key.split("/", 1)[0] != self.principal.tenant_id:
            raise ValidationFailure("Accepted output artifact belongs to another tenant")
        self.artifacts.get(artifact)
        if envelope_artifact is not None:
            envelope_artifact = ArtifactRef.model_validate(envelope_artifact)
            if envelope_artifact.key.split("/", 1)[0] != self.principal.tenant_id:
                raise ValidationFailure("Embedding envelope belongs to another tenant")
            self.artifacts.get(envelope_artifact)
        if self.admission:
            self.admission()
        value = AcceptedOutput(
            key=key,
            artifact=artifact,
            input_digest=input_digest,
            producer=producer,
            acceptance_id=identifier("acceptance", key, artifact.sha256, input_digest, producer),
            provenance=provenance,
            envelope_artifact=envelope_artifact,
        )
        record = dict(
            kind=self.kind,
            id=key,
            payload=value.model_dump(),
            tenant=self.principal.tenant_id,
            expected_revision=0,
            parents=parents or [],
        )
        claim = claim or self.claim
        try:
            if claim:
                self.ledger.commit_claim(claim, records=[record])
            else:
                self.ledger.put(**record, actor=self.principal.actor_id)
        except ConflictError:
            if claim:
                self.ledger.assert_claim(claim)
        winner = self.get(key)
        if winner is None:
            raise ConflictError("No accepted output is available; retry with a current claim")
        if winner.input_digest != input_digest or winner.producer != producer:
            raise ValidationFailure("Accepted output identity was reused with different inputs")
        return winner


def validate_embeddings(result, *, count, model, dimensions):
    """Enforce numeric/provider contracts even for injected model adapters."""
    try:
        if result.model != model or result.dimensions != dimensions or dimensions < 1:
            raise ValueError("Model or dimensions differ from pinned producer")
        if len(result.vectors) != count:
            raise ValueError("Vector cardinality differs from inputs")
        for vector in result.vectors:
            if len(vector) != dimensions or any(
                isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
                for v in vector
            ):
                raise ValueError("Invalid dimensions or vector numeric values")
            norm = math.hypot(*vector)
            if not math.isfinite(norm) or norm == 0:
                raise ValueError("Invalid vector norm")
    except (AttributeError, ValueError, TypeError) as exc:
        raise ValidationFailure("Embedding result violates pinned vector contract") from exc


class CachedEmbeddings:
    """Accept immutable batches and return operation-local outcomes explicitly."""

    def __init__(self, guarded, store, *, identity=None):
        self.guarded, self.store, self.identity = guarded, store, identity

    @property
    def capabilities(self):
        return self.guarded.capabilities

    def check(self, model=None, *, purpose="document", values=None, references=()):
        if values is None:
            return self.guarded.check(model)
        return self.guarded.authorize_embedding(values, purpose=purpose, references=references)

    async def complete_json(self, *args, **kwargs):
        return await self.guarded.complete_json(*args, **kwargs)

    async def embed_documents(self, texts, *, context):
        return (await self.embed_outcome(texts, context=context)).result

    async def embed_query(self, text, *, context):
        return (await self.embed_outcome([text], context=context, purpose="query")).result

    def record_reuse(self, texts, accepted, *, purpose="document", references=()):
        return self.guarded.record_embedding_reuse(
            texts,
            accepted,
            purpose=purpose,
            references=references,
        )

    async def embed_outcome(self, texts, *, context, purpose="document", references=()):
        from chunk_embed.provenance import ProvenanceBundle

        from ..intelligence.openrouter import Embeddings
        from .chunk_embedding import EmbeddingOutcome

        texts = list(texts)
        references = tuple(dict(reference) for reference in references)
        model, dimensions = self.capabilities["embedding_model"], self.capabilities["dimensions"]
        permit = self.check(model, purpose=purpose, values=texts, references=references)
        producer = {
            "provider": self.capabilities.get("provider", type(self.guarded.provider).__name__),
            "requested_model": model,
            "dimensions": dimensions,
            "model_revision": self.capabilities.get("model_revision"),
            "revision_status": self.capabilities.get("revision_status")
            or ("pinned" if self.capabilities.get("model_revision") else "unavailable"),
            "representation_revision": "embedding-batch-native-v2",
            "purpose": purpose,
        }
        if self.capabilities.get("embedding_profile"):
            producer["embedding_profile"] = self.capabilities["embedding_profile"]
            producer["governance_policy"] = {
                "sdk": self.capabilities.get("embedding_policy_fingerprint"),
                "host_policy_ref": permit.context.source_policy_ref,
                "workspace_id": permit.context.workspace_id,
                "corpus_id": permit.context.corpus_id,
            }
        input_digest = digest(
            {
                "texts": texts,
                "documents": self.guarded.document_ids,
                "tenant": self.store.principal.tenant_id,
                "identity": self.identity,
            }
        )

        def admission():
            if self.store.admission:
                self.store.admission()
            self.check(model, purpose=purpose, values=texts, references=references)

        # Each invocation binds its own admission inputs; concurrent operations do
        # not mutate a shared guard, acceptance callback or result slot.
        store = AcceptedOutputStore(
            self.store.ledger,
            self.store.artifacts,
            self.store.principal,
            claim=self.store.claim,
            kind=self.store.kind,
            admission=admission,
        )
        key = identifier("embedding-batch", input_digest, producer)
        accepted = store.get(key)
        reused = accepted is not None
        if accepted is None:
            outcome = await self.guarded.embed_outcome(
                texts,
                context=context,
                purpose=purpose,
                references=references,
            )
            result = outcome.result
            if dimensions is None:
                dimensions = result.dimensions
                producer["dimensions"] = dimensions
                key = identifier("embedding-batch", input_digest, producer)
            ref = store.artifacts.put(
                result.model_dump_json().encode(),
                tenant_id=store.principal.tenant_id,
                kind="embedding-batches",
                content_type="application/json",
            )
            admission()
            envelope_ref = (
                store.artifacts.put(
                    json.dumps(outcome.envelope).encode(),
                    tenant_id=store.principal.tenant_id,
                    kind="embedding-envelopes",
                    content_type="application/json",
                )
                if outcome.envelope is not None
                else None
            )
            accepted = store.accept(
                key,
                ref,
                input_digest=input_digest,
                producer=producer,
                parents=list(self.guarded.document_ids),
                provenance=outcome.provenance.model_dump(mode="json")
                if outcome.provenance
                else None,
                envelope_artifact=envelope_ref,
            )
            # The ledger can normalize durability in producer provenance. Compare
            # immutable artifact identities to detect a different CAS winner.
            reused = accepted.artifact != ref or accepted.envelope_artifact != envelope_ref
        admission()
        result = Embeddings.model_validate_json(store.artifacts.get(accepted.artifact))
        validate_embeddings(result, count=len(texts), model=model, dimensions=dimensions)
        admission()
        envelope = (
            json.loads(store.artifacts.get(accepted.envelope_artifact))
            if accepted.envelope_artifact is not None
            else None
        )
        producer_provenance = (
            ProvenanceBundle.model_validate(accepted.provenance) if accepted.provenance else None
        )
        provenance = (
            self.record_reuse(texts, accepted, purpose=purpose, references=references)
            if reused
            else producer_provenance
        )
        admission()
        return EmbeddingOutcome(
            result,
            provenance=provenance,
            envelope=envelope,
            accepted=accepted,
            producer_provenance=producer_provenance,
            reused=reused,
        )
