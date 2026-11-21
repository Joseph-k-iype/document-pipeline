"""Compatibility-preserving injection of standalone extraction strategies."""

from chunk_embed.provenance import ExecutionContext
from entity_extract import ExtractionClient, ExtractionPolicy
from entity_extract.identity import digest
from entity_extract.intelligence.extraction import Extractor


def extraction_identity(runtime, job=None):
    injected = runtime.adapters.extraction
    config = (
        job.get("extraction_configuration")
        if job is not None
        else runtime.settings.extraction_configuration
    )
    if injected is not None:
        return {
            "config": injected.config.model_dump(),
            "provider": injected.provider.capabilities if injected.provider else None,
        }
    return config


class _SDKExtractor:
    def __init__(self, client, admission=None):
        self.client, self.admission = client, admission

    async def extract(self, document, ontology=None, *, context, scope=None):
        result = await self.extract_result(document, ontology, context=context, scope=scope)
        return result.as_candidate_set()

    def _options(self, context):
        """One current host policy/context for extraction and incremental reads."""

        def authorize(**kwargs):
            if self.admission:
                self.admission()
            check = getattr(self.client.provider, "check", None)
            if check:
                check()
            return True

        policy = ExtractionPolicy(
            remote_processing_consent=context.allow_external_processing,
            allowed_models=tuple(context.allowed_models),
            authorizer=authorize,
            policy_revision=digest(context),
        )
        execution = ExecutionContext(
            tenant_id=context.tenant_id,
            workspace_id=context.workspace_id,
            corpus_id=context.corpus_id,
            actor_id=context.actor_id,
            policy_ref=context.source_policy_ref,
        )
        return {"policy": policy, "context": execution}

    async def extract_result(self, document, ontology=None, *, context, scope=None):
        """Keep the complete SDK outcome for host artifact acceptance."""
        return await self.client.aextract(
            document,
            ontology=ontology,
            class_uris=scope.class_uris if scope else None,
            **self._options(context),
        )

    def plan_incremental(self, previous, document, ontology=None, *, context, scope=None):
        return self.client.plan_incremental(
            previous,
            document,
            ontology=ontology,
            class_uris=scope.class_uris if scope else None,
            **self._options(context),
        )

    async def extract_incremental_result(
        self, previous, document, plan, ontology=None, *, context, scope=None
    ):
        return await self.client.aextract_incremental(
            previous,
            document,
            plan=plan,
            ontology=ontology,
            class_uris=scope.class_uris if scope else None,
            **self._options(context),
        )


def configured_extractor(
    runtime,
    provider,
    ontologies,
    *,
    job=None,
    metadata_store=None,
    checkpoint_store=None,
    **legacy_kwargs,
):
    injected = runtime.adapters.extraction
    config = (
        job.get("extraction_configuration")
        if job is not None
        else runtime.settings.extraction_configuration
    )
    if injected is None and config is None:
        return Extractor(provider, ontologies, **legacy_kwargs)
    if injected is not None:
        from copy import copy

        client = copy(injected)
        client.metadata_store = metadata_store or client.metadata_store
        client.checkpoint_store = checkpoint_store or client.checkpoint_store
        return _SDKExtractor(client, getattr(provider, "check", None))
    return _SDKExtractor(
        ExtractionClient(
            config,
            provider=provider,
            metadata_store=metadata_store,
            checkpoint_store=checkpoint_store,
            ontology_retriever=legacy_kwargs.get("context_retriever"),
            monitor=getattr(runtime, "monitor", None),
        )
    )


def load_accepted_extraction(runtime, payload, admission):
    """Reload linked immutable artifacts under current host permission.

    Legacy accepted candidates have no rich artifact and remain readable. SDK
    outcomes must agree with the persisted compatibility projection exactly.
    """
    from entity_extract.models import ExtractionResult

    from ..errors import EvidenceIntegrityError
    from ..intelligence.extraction import CandidateAssertionSet
    from .artifacts import ArtifactRef

    admission()
    candidate = CandidateAssertionSet.model_validate_json(
        runtime.artifacts.get(ArtifactRef.model_validate(payload["artifact"]))
    )
    rich = None
    if payload.get("sdk_result_artifact"):
        rich = ExtractionResult.model_validate_json(
            runtime.artifacts.get(ArtifactRef.model_validate(payload["sdk_result_artifact"]))
        )
        if rich.as_candidate_set() != candidate or payload.get("metadata_ids") != [
            record.id for record in rich.metadata.records
        ]:
            raise EvidenceIntegrityError("Accepted extraction artifacts disagree")
    admission()
    return candidate, rich


def accept_extraction_output(runtime, key, payload, principal, *, admission, parents):
    """Accept one linked artifact pair using the existing host ledger CAS.

    A competing producer may win. Always return that persisted winner, including
    its SDK metadata association, and keep any losing attempts in their own runs.
    """
    from ..errors import ConflictError, ValidationFailure
    from .artifacts import ArtifactRef

    for name in ("artifact", "sdk_result_artifact"):
        if payload.get(name):
            ref = ArtifactRef.model_validate(payload[name])
            if ref.key.split("/", 1)[0] != principal.tenant_id:
                raise ValidationFailure("Extraction artifact belongs to another tenant")
    proposed, proposed_rich = load_accepted_extraction(runtime, payload, admission)
    try:
        runtime._save(
            "extraction",
            key,
            payload,
            principal,
            expected_revision=0,
            parents=parents,
        )
    except ConflictError:
        if getattr(runtime._execution, "claim", None) is not None:
            runtime._check_execution()
    admission()
    winner = runtime.ledger.get("extraction", key, tenant=principal.tenant_id)
    if winner is None:
        raise ConflictError("No accepted extraction output is available")
    accepted, accepted_rich = load_accepted_extraction(runtime, winner["payload"], admission)
    if (
        accepted.document_generation_id,
        accepted.ontology_version_id,
        accepted.model,
        accepted.extraction_scope,
    ) != (
        proposed.document_generation_id,
        proposed.ontology_version_id,
        proposed.model,
        proposed.extraction_scope,
    ) or (
        proposed_rich is not None
        and (accepted_rich is None or proposed_rich.fingerprint != accepted_rich.fingerprint)
    ):
        raise ValidationFailure("Accepted extraction identity was reused with different inputs")
    return winner["payload"]
