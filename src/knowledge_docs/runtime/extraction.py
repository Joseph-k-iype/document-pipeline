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
        result = await self.client.aextract(
            document,
            ontology=ontology,
            class_uris=scope.class_uris if scope else None,
            policy=policy,
            context=execution,
        )
        return result.as_candidate_set()


def configured_extractor(
    runtime, provider, ontologies, *, job=None, metadata_store=None, **legacy_kwargs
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
        return _SDKExtractor(client, getattr(provider, "check", None))
    return _SDKExtractor(
        ExtractionClient(
            config,
            provider=provider,
            metadata_store=metadata_store,
            ontology_retriever=legacy_kwargs.get("context_retriever"),
            monitor=getattr(runtime, "monitor", None),
        )
    )
