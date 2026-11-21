"""Live disclosure admission shared by all external model operations.

Admission is checked before each protocol call and each OpenRouter HTTP attempt.
Cancellation cannot recall a transmitted request; stale results are quarantined.
"""

import asyncio
import time
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass

from ..contracts import ProcessingContext
from ..errors import (
    CapabilityUnavailableError,
    ProviderCapacityUnavailableError,
    SecurityPolicyError,
)

attempt_admission: ContextVar[Callable | None] = ContextVar("model_admission", default=None)


@dataclass(frozen=True)
class DisclosurePermit:
    context: ProcessingContext
    epoch: int
    document_ids: tuple[str, ...]
    model: str


class DisclosureAdmission:
    def __init__(self, runtime, *, ownership_check=None):
        self.runtime = runtime
        self.ownership_check = ownership_check

    def authorize(
        self,
        principal,
        *,
        document_ids,
        corpus_id="default",
        model,
        consent_requested=False,
        allowed_models=None,
        authoring=True,
    ):
        if self.ownership_check:
            self.ownership_check()
        runtime = self.runtime
        if runtime.host_policy and hasattr(runtime.host_policy, "resolve_principal"):
            current = runtime.host_policy.resolve_principal(principal)
            if (current.tenant_id, current.actor_id) != (principal.tenant_id, principal.actor_id):
                raise SecurityPolicyError("Host identity refresh changed the processing subject")
            principal = current
        if authoring:
            runtime._require_authoring(principal, corpus_id)
        epoch = runtime.authorization.epoch(principal.tenant_id)
        for document_id in document_ids:
            runtime.authorization.require_document(principal, document_id)
        context = runtime.context(
            principal,
            allow_external=consent_requested,
            corpus=corpus_id,
            document_ids=list(document_ids),
        )
        if (
            not consent_requested
            or not context.allow_external_processing
            or model not in context.allowed_models
            or (allowed_models is not None and model not in allowed_models)
        ):
            raise SecurityPolicyError("Current source/model policy denies external processing")
        runtime.authorization.check_epoch(principal.tenant_id, epoch)
        return DisclosurePermit(context, epoch, tuple(document_ids), model)

    def check_current(self, permit, principal, **options):
        current = self.authorize(
            principal, document_ids=permit.document_ids, model=permit.model, **options
        )
        if (
            current.epoch != permit.epoch
            or current.context.source_policy_ref != permit.context.source_policy_ref
            or current.context.workspace_id != permit.context.workspace_id
        ):
            raise SecurityPolicyError(
                "Disclosure policy changed while processing; result quarantined"
            )


class GuardedModel:
    """Operation-scoped wrapper; injected adapters pass the same admission gate."""

    def __init__(self, provider, admission, principal, *, document_ids=(), **options):
        self.provider, self.admission, self.principal = provider, admission, principal
        self.document_ids, self.options = tuple(document_ids), options

    @property
    def capabilities(self):
        return self.provider.capabilities

    def check(self, model=None):
        return self.admission.authorize(
            self.principal,
            document_ids=self.document_ids,
            model=model or self.capabilities["model"],
            **self.options,
        )

    async def _call(self, method, *args, context, model, embedding=False, **kwargs):
        fleet = getattr(self.admission.runtime, "provider_admission", None)
        if fleet is None:
            if self.admission.runtime.settings.mode == "shared":
                raise CapabilityUnavailableError(
                    "Shared model calls require fleet provider admission"
                )
            return await self._admitted_call(
                method, *args, model=model, embedding=embedding, **kwargs
            )
        async with fleet.permit(tenant_id=self.principal.tenant_id, model=model) as lease:
            return await self._admitted_call(
                method, *args, model=model, provider_lease=lease, embedding=embedding, **kwargs
            )

    async def _admitted_call(
        self, method, *args, model, provider_lease=None, embedding=False, **kwargs
    ):
        def check_attempt():
            if provider_lease is not None:
                provider_lease.check()
            return self.check(model)

        gate = getattr(self.admission.runtime, "_model_slots", None)
        deadline = time.monotonic() + 30
        if gate:
            while not gate.acquire(blocking=False):
                check_attempt()
                if time.monotonic() >= deadline:
                    raise ProviderCapacityUnavailableError(
                        "Model admission queue exceeded its wait budget"
                    )
                await asyncio.sleep(0.01)
        try:
            permit = check_attempt()
            # Retained for legacy combined providers and completion HTTP retries.
            # SDK embedding operations receive the callback explicitly instead.
            token = attempt_admission.set(check_attempt)
            try:
                if embedding:
                    from .chunk_embedding import LedgerProvenanceSink

                    result = await method(
                        *args,
                        context=permit.context,
                        authorizer=check_attempt,
                        sink=LedgerProvenanceSink(self.admission.runtime.ledger, self.principal),
                        **kwargs,
                    )
                else:
                    result = await method(*args, context=permit.context)
            finally:
                attempt_admission.reset(token)
            self.admission.check_current(permit, self.principal, **self.options)
            if provider_lease is not None:
                provider_lease.check()
            return result
        finally:
            if gate:
                gate.release()

    async def complete_json(self, system, user, schema, *, context):
        return await self._call(
            self.provider.complete_json,
            system,
            user,
            schema,
            context=context,
            model=self.capabilities["model"],
        )

    async def embed_documents(self, texts, *, context):
        return (await self.embed_outcome(texts, context=context)).result

    async def embed_query(self, text, *, context):
        return (await self.embed_outcome([text], context=context, purpose="query")).result

    async def embed_outcome(self, values, *, context, purpose="document", references=()):
        from ..errors import ValidationFailure

        if purpose not in ("document", "query") or purpose == "query" and len(values) != 1:
            raise ValidationFailure("Invalid embedding task or query cardinality")
        outcome = await self._call(
            self.provider.embed_outcome,
            values,
            context=context,
            model=self.capabilities["embedding_model"],
            embedding=True,
            purpose=purpose,
            references=references,
        )
        from .accepted_outputs import validate_embeddings

        validate_embeddings(
            outcome.result,
            count=len(values),
            model=self.capabilities["embedding_model"],
            dimensions=self.capabilities["dimensions"],
        )
        return outcome

    def embedding_operation(self, values, *, purpose="document", references=()):
        from .chunk_embedding import LedgerProvenanceSink

        model = self.capabilities["embedding_model"]
        permit = self.check(model)
        operation = self.provider.governed_operation(
            values,
            context=permit.context,
            purpose=purpose,
            references=references,
            authorizer=lambda: self.check(model),
            sink=LedgerProvenanceSink(self.admission.runtime.ledger, self.principal),
        )
        return permit, operation

    def authorize_embedding(self, values, *, purpose="document", references=()):
        from chunk_embed.errors import SDKError

        from .chunk_embedding import translate_embedding_error

        try:
            permit, operation = self.embedding_operation(
                values, purpose=purpose, references=references
            )
            if operation is not None:
                operation.authorize()
            return permit
        except SDKError as exc:
            raise translate_embedding_error(exc) from exc

    def record_embedding_reuse(self, values, accepted, *, purpose="document", references=()):
        from chunk_embed.audit import AuditSession
        from chunk_embed.errors import SDKError
        from chunk_embed.provenance import ExecutionContext, ProvenanceBundle

        from .chunk_embedding import LedgerProvenanceSink, translate_embedding_error

        try:
            permit, operation = self.embedding_operation(
                values, purpose=purpose, references=references
            )
            original = (
                ProvenanceBundle.model_validate(accepted.provenance)
                if accepted.provenance
                else None
            )
            if operation is not None:
                return operation.record_reuse(accepted.acceptance_id, producer_provenance=original)
            # A legacy provider supplies no SDK producer history. Record only the
            # host-observable consumer activity, never invented provider attempts.
            context = ExecutionContext(
                tenant_id=permit.context.tenant_id,
                actor_id=permit.context.actor_id,
                workspace_id=permit.context.workspace_id,
                corpus_id=permit.context.corpus_id,
                policy_ref=permit.context.source_policy_ref,
            )
            session = AuditSession(
                context, sink=LedgerProvenanceSink(self.admission.runtime.ledger, self.principal)
            )
            session._update(completeness="partial")
            session.event("cache.provenance_unavailable", subject_id=accepted.acceptance_id)
            session.edge(accepted.acceptance_id, context.run_id, "reused_by")
            session.event(
                "cache.reused", subject_id=accepted.acceptance_id, details={"purpose": purpose}
            )
            self.check(self.capabilities["embedding_model"])
            return session.finish(output_ids=[accepted.acceptance_id])
        except SDKError as exc:
            raise translate_embedding_error(exc) from exc
