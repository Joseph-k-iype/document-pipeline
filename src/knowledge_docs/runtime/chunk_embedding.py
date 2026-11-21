"""Composition and ledger adapters for independent chunking/embedding provenance."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from chunk_embed.errors import CapabilityUnavailableError
from chunk_embed.provenance import ProvenanceBundle

if TYPE_CHECKING:
    from ..intelligence.openrouter import Embeddings
    from .accepted_outputs import AcceptedOutput


@dataclass(frozen=True)
class EmbeddingOutcome:
    """Operation-local vectors, consumer evidence and accepted producer receipt."""

    result: Embeddings
    provenance: ProvenanceBundle | None = None
    envelope: dict | None = None
    accepted: AcceptedOutput | None = None
    producer_provenance: ProvenanceBundle | None = None
    reused: bool = False


class CompositeModel:
    """Preserve completion ownership while independently injecting embeddings."""

    def __init__(self, completion, embeddings):
        self.completion, self.embeddings = completion, embeddings

    @property
    def capabilities(self):
        complete = self.completion.capabilities if self.completion is not None else {}
        embed = self.embeddings.capabilities if self.embeddings is not None else {}
        return {
            **complete,
            **embed,
            "model": complete.get("model"),
            "embedding_model": embed.get("embedding_model"),
            "dimensions": embed.get("dimensions"),
        }

    def governed_operation(self, *args, **kwargs):
        operation = getattr(self.embeddings, "governed_operation", None)
        return operation(*args, **kwargs) if callable(operation) else None

    async def embed_outcome(
        self, values, *, purpose, context, references=(), authorizer=None, sink=None
    ):
        if self.embeddings is None:
            raise CapabilityUnavailableError("No embedding model is configured")
        execute = getattr(self.embeddings, "embed_outcome", None)
        if callable(execute):
            return await execute(
                values,
                purpose=purpose,
                context=context,
                references=references,
                authorizer=authorizer,
                sink=sink,
            )
        # Legacy combined providers promise vectors, not SDK processing evidence.
        result = await (
            self.embeddings.embed_query(values[0], context=context)
            if purpose == "query"
            else self.embeddings.embed_documents(values, context=context)
        )
        return EmbeddingOutcome(result)

    async def complete_json(self, *args, **kwargs):
        if self.completion is None:
            raise CapabilityUnavailableError("No completion model is configured")
        return await self.completion.complete_json(*args, **kwargs)

    async def embed_documents(self, *args, **kwargs):
        if self.embeddings is None:
            raise CapabilityUnavailableError("No embedding model is configured")
        return await self.embeddings.embed_documents(*args, **kwargs)

    async def embed_query(self, *args, **kwargs):
        if self.embeddings is None:
            raise CapabilityUnavailableError("No embedding model is configured")
        return await self.embeddings.embed_query(*args, **kwargs)


def capture_provenance(principal, source, *, job_id, document_id, media_type, ledger=None):
    """Upload capture is observable; no upstream revision or inspection is invented."""
    from chunk_embed.audit import AuditSession
    from chunk_embed.identity import identifier
    from chunk_embed.provenance import (
        DataSource,
        ExecutionContext,
        IngestEvent,
        RunItem,
        SourceObject,
        StagedObject,
    )

    context = ExecutionContext(
        tenant_id=principal.tenant_id,
        actor_id=principal.actor_id,
        run_id=job_id,
        operation_id=job_id,
        source_refs=(document_id,),
    )
    session = AuditSession(context)
    data_source = DataSource(
        id=identifier("source-system", principal.tenant_id, "upload"),
        kind="upload",
        tenant_id=principal.tenant_id,
        namespace="uploads",
        owner_ref="tenant:" + principal.tenant_id,
        config_revision="runtime-upload-v1",
    )
    if ledger is not None:
        existing = ledger.get("prov_data_source", data_source.id, tenant=principal.tenant_id)
        if existing:
            data_source = DataSource.model_validate(existing["payload"])
    obj = SourceObject(
        id=identifier("source-object", document_id, source.sha256),
        source_id=data_source.id,
        logical_object_id=document_id,
        version=source.sha256,
        content_sha256=source.sha256,
        size_bytes=source.size,
        media_type=media_type,
    )
    event = IngestEvent(
        source_object_id=obj.id, ingestion_id=context.ingestion_id, event_type="uploaded"
    )
    staged = StagedObject(
        source_object_id=obj.id,
        staging_ref=source.key,
        expected_sha256=source.sha256,
        actual_sha256=source.sha256,
        size_bytes=source.size,
        media_type=media_type,
        capture_operation_id=job_id,
    )
    item = RunItem(run_id=job_id, item_id=document_id, source_object_id=obj.id)
    for record in [data_source, obj, event, staged, item]:
        session.record(record)
    for parent, child, relation in [
        (data_source.id, obj.id, "contains"),
        (obj.id, event.id, "observed"),
        (event.id, staged.id, "captured"),
        (staged.id, item.id, "used_by"),
        (job_id, item.id, "contains"),
    ]:
        session.edge(parent, child, relation)
    session.event("ingestion.captured", subject_id=item.id, details={"input_digest": source.sha256})
    return session.bundle.model_dump(mode="json")


def persist_bundle(ledger, conn, value, *, tenant, actor):
    """Stage the entire checkpoint atomically in the host's active transaction."""
    if conn.engine is not ledger.engine or not conn.in_transaction():
        from ..errors import ConflictError

        raise ConflictError("Provenance staging requires the active ledger transaction")
    with conn.begin_nested():
        return _persist_bundle(ledger, conn, value, tenant=tenant, actor=actor)


def _persist_bundle(ledger, conn, value, *, tenant, actor):
    from datetime import UTC, datetime
    from uuid import uuid4

    from chunk_embed.provenance import ProvenanceBundle
    from monitoring_audit.integration import legacy_identity, provenance_records
    from monitoring_audit.persistence import accept_immutable
    from monitoring_audit.postgres import PostgresAuditSink

    from ..errors import ConflictError, SecurityPolicyError
    from ..identity import digest, identifier
    from .ledger import events, links, records

    bundle = ProvenanceBundle.model_validate(value)
    if bundle.context.tenant_id != tenant:
        raise SecurityPolicyError("Provenance belongs to a different tenant")
    PostgresAuditSink(
        engine=ledger.engine, tenant_id=legacy_identity(tenant)
    ).append_in_transaction(conn, list(provenance_records(bundle)))
    manifest = bundle.model_dump(mode="json")
    manifest["durability"] = "persisted"
    manifest_id = identifier("provenance-manifest", manifest)
    now = datetime.now(UTC).isoformat()
    record_rows = [
        dict(
            tenant=tenant,
            kind="prov_" + record.record_type,
            id=record.id,
            revision=1,
            payload=record.model_dump(mode="json"),
            updated_at=now,
        )
        for record in bundle.records
    ]
    record_rows.append(
        dict(
            tenant=tenant,
            kind="provenance_manifest",
            id=manifest_id,
            revision=1,
            payload=manifest,
            updated_at=now,
        )
    )
    event_rows = [
        dict(
            event_id=event.id,
            tenant=tenant,
            aggregate_id=bundle.context.run_id,
            event_type=event.event_type,
            actor=actor,
            created_at=event.occurred_at.isoformat(),
            payload=event.model_dump(mode="json"),
        )
        for event in bundle.events
    ]

    def event_conflict():
        return ConflictError("Audit event identity reused with different metadata")

    inserted = accept_immutable(
        conn,
        records,
        record_rows,
        keys=("tenant", "kind", "id"),
        compare=("payload",),
        conflict=lambda: ConflictError("Provenance record identity reused with different metadata"),
    )
    # Preserve _put_record's first-revision update evidence, timestamp, actor,
    # payload digest and manifest parent lineage; retries emit no extra update.
    for row in inserted:
        event_rows.append(
            dict(
                event_id=uuid4().hex,
                tenant=tenant,
                aggregate_id=row["id"],
                event_type=f"{row['kind']}.updated",
                actor=actor,
                created_at=now,
                payload={"revision": 1, "payload_digest": digest(row["payload"])},
            )
        )
    edge_rows = [
        dict(tenant=tenant, parent=edge.parent_id, child=edge.child_id, relation=edge.relation)
        for edge in bundle.edges
    ]
    edge_rows.append(
        dict(
            tenant=tenant, parent=bundle.context.run_id, child=manifest_id, relation="derived_from"
        )
    )
    accept_immutable(
        conn,
        links,
        edge_rows,
        keys=("tenant", "parent", "child", "relation"),
        compare=(),
        conflict=lambda: ConflictError("Provenance lineage conflict"),
    )
    accept_immutable(
        conn,
        events,
        event_rows,
        keys=("event_id",),
        compare=("tenant", "payload"),
        conflict=event_conflict,
    )
    return manifest


class LedgerProvenanceSink:
    durable = True

    def __init__(self, ledger, principal):
        self.ledger, self.principal = ledger, principal
        self.durable = True

    def append(self, bundle):
        with self.ledger._write_transaction() as conn:
            persist_bundle(
                self.ledger,
                conn,
                bundle,
                tenant=self.principal.tenant_id,
                actor=self.principal.actor_id,
            )


def prepared_provenance(job, result, *, principal, ledger):
    """Attach observed parse/chunk provenance without rewriting canonical DTOs."""
    from chunk_embed.audit import AuditSession
    from chunk_embed.identity import digest, identifier
    from chunk_embed.provenance import (
        DocumentScan,
        ExecutionContext,
        ProvenanceBundle,
        RunItem,
        section_fingerprint,
    )

    if not job.get("provenance"):
        # Historical captures have no attributable intake; keep that gap visible.
        context = ExecutionContext(
            run_id=job["id"],
            operation_id=job["id"],
            source_refs=(job["document_id"],),
            tenant_id=principal.tenant_id,
            actor_id=principal.actor_id,
        )
        bundle = ProvenanceBundle(context=context)
    else:
        bundle = ProvenanceBundle.model_validate(job["provenance"])
    session = AuditSession(bundle=bundle.model_copy(update={"status": "running"}))
    source = next((r for r in bundle.records if r.record_type == "source_object"), None)
    staged = next((r for r in bundle.records if r.record_type == "staged_object"), None)
    if staged:
        staged.require_verified()
    scan = DocumentScan(
        id=identifier("document-scan", job["id"], result.document.generation_id),
        source_object_id=source.id if source else result.document.source.source_version_id,
        staged_object_id=staged.id if staged else None,
        staged_sha256=result.document.source.sha256,
        inspector=result.document.parser_id,
        inspector_version=result.document.parser_version,
        config_digest=result.document.config_digest,
        media_type=result.document.source.media_type,
        page_count=len(result.document.pages),
        status="inspected",
    )
    if job.get("reprocessing") and bundle.document_scans:
        scan = bundle.document_scans[-1]
    prior_scan = ledger.get("prov_document_scan", scan.id, tenant=principal.tenant_id)
    if prior_scan:
        scan = DocumentScan.model_validate(prior_scan["payload"])
    session.record(scan)
    item = RunItem(
        id=identifier("prepared-item", job["id"], result.chunks.generation_id),
        run_id=bundle.context.run_id,
        item_id=job["document_id"],
        ordinal=0,
        source_object_id=source.id if source else None,
        staged_object_id=staged.id if staged else None,
        status="complete",
        output_ids=(result.document.generation_id, result.chunks.generation_id),
    )
    prior_item = ledger.get("prov_run_item", item.id, tenant=principal.tenant_id)
    if prior_item:
        item = RunItem.model_validate(prior_item["payload"])
    session.record(item)
    session.edge(scan.id, item.id, "used_by")
    if staged:
        session.edge(staged.id, scan.id, "inspected_by")
    if source:
        session.edge(source.id, result.document.source.source_version_id, "represented_as")
    lookup = {b.block_id: b for b in result.document.blocks}
    session.edge(
        item.id, result.document.generation_id, "reused" if job.get("reprocessing") else "generated"
    )
    session.edge(result.document.generation_id, result.chunks.generation_id, "derived_from")
    for chunk in result.chunks.chunks:
        fp = section_fingerprint(
            chunk.source_version_id,
            [
                {
                    "block_id": s.block_id,
                    "start": s.start,
                    "end": s.end,
                    "text": lookup[s.block_id].text[s.start : s.end],
                }
                for s in chunk.spans
            ],
        )
        session.record(fp)
        session.edge(result.chunks.generation_id, chunk.chunk_id, "contains")
        session.edge(fp.id, chunk.chunk_id, "fingerprints")
    session.event(
        "document.prepared",
        subject_id=item.id,
        details={
            "generation_id": result.document.generation_id,
            "output_digest": digest(result.chunks),
            "chunk_count": len(result.chunks.chunks),
        },
    )
    return session.finish(output_ids=[result.chunks.generation_id]).model_dump(mode="json")


class SDKEmbeddingAdapter:
    """Use the public SDK operation while preserving the legacy vector DTO."""

    def __init__(self, config=None, *, provider=None, client=None, monitor=None):
        from chunk_embed.embeddings import EmbeddingClient

        self.client = client or EmbeddingClient(config, provider=provider, monitor=monitor)

    @property
    def capabilities(self):
        config = self.client.config
        return {
            **self.client.capabilities,
            "embedding_policy_fingerprint": self.client.policy.fingerprint,
            "revision_status": "requested_unverified" if config.model_revision else "unavailable",
            "embedding_profile": {
                "schema_version": 1,
                "provider": config.provider,
                "endpoint": config.base_url,
                "model": config.model,
                "model_revision": config.model_revision,
                "input_type_mapping": dict(config.input_type_mapping),
                "output_transforms": list(config.output_transforms),
            },
        }

    def pin_dimensions(self, dimensions):
        from chunk_embed.errors import ValidationFailure

        from ..errors import ConflictError

        try:
            return self.client.pin_dimensions(dimensions)
        except ValidationFailure as exc:
            raise ConflictError("Embedding dimensions differ from pinned release") from exc

    def governed_operation(
        self, values, *, context, purpose, references=(), authorizer=None, sink=None
    ):
        from chunk_embed import EmbeddingInput, ExecutionContext, GovernancePolicy

        from ..errors import ValidationFailure

        if references and len(references) != len(values):
            raise ValidationFailure("Embedding references must match the ordered inputs")
        inputs = [
            EmbeddingInput(text=text, **references[index])
            if references
            else EmbeddingInput(text=text)
            for index, text in enumerate(values)
        ]
        upstream = next((item.provenance for item in inputs if item.provenance is not None), None)
        identity = dict(
            tenant_id=context.tenant_id,
            actor_id=context.actor_id,
            workspace_id=context.workspace_id,
            corpus_id=context.corpus_id,
            policy_ref=context.source_policy_ref,
        )
        if upstream:
            identity.update(
                ingestion_id=upstream.context.ingestion_id, parent_run_id=upstream.context.run_id
            )

        def authorize(**kwargs):
            if authorizer is not None:
                authorizer()
            return True

        host_policy = GovernancePolicy(
            remote_processing_consent=context.allow_external_processing
            and self.client.config.model in context.allowed_models,
            allowed_models=tuple(context.allowed_models),
            classification=context.classification,
            authorizer=authorize,
            require_trusted_context=True,
            cache_scope=context.tenant_id,
            policy_revision=context.source_policy_ref,
        )
        return self.client.operation(
            inputs,
            purpose=purpose,
            context=ExecutionContext(**identity),
            host_policy=host_policy,
            sink=sink,
        )

    async def embed_outcome(
        self, values, *, context, purpose="document", references=(), authorizer=None, sink=None
    ):
        from chunk_embed.errors import SDKError

        from ..intelligence.openrouter import Embeddings

        try:
            operation = self.governed_operation(
                values,
                context=context,
                purpose=purpose,
                references=references,
                authorizer=authorizer,
                sink=sink,
            )
            result = await operation.aexecute()
            return EmbeddingOutcome(
                Embeddings(
                    vectors=result.vectors,
                    model=result.model,
                    reported_model=result.reported_model,
                    dimensions=result.dimensions,
                    usage=result.usage,
                ),
                provenance=result.provenance,
                envelope=result.as_envelope(),
                producer_provenance=result.provenance,
            )
        except SDKError as exc:
            raise translate_embedding_error(exc) from exc

    async def embed_documents(self, texts, *, context):
        return (await self.embed_outcome(texts, context=context)).result

    async def embed_query(self, text, *, context):
        return (await self.embed_outcome([text], context=context, purpose="query")).result


def translate_embedding_error(exc):
    from ..errors import AdapterError, SecurityPolicyError, ValidationFailure

    types = {"policy_denied": SecurityPolicyError, "validation_failed": ValidationFailure}
    error = types.get(exc.code, AdapterError)(str(exc), stage=exc.stage, details=exc.details)
    error.provenance = exc.provenance
    return error


def reprocessing_provenance(prior, *, job_id, principal):
    from uuid import uuid4

    from chunk_embed.audit import AuditSession
    from chunk_embed.provenance import ExecutionContext, ProvenanceBundle

    if prior:
        original = ProvenanceBundle.model_validate(prior)
        context = original.context.model_copy(
            update={
                "run_id": job_id,
                "operation_id": job_id,
                "attempt_id": str(uuid4()),
                "parent_run_id": original.context.run_id,
                "reprocess_of_run_id": original.context.run_id,
                "tenant_id": principal.tenant_id,
                "actor_id": principal.actor_id,
            }
        )
        bundle = original.model_copy(
            update={
                "context": context,
                "status": "running",
                "manifest_id": str(uuid4()),
                "parent_manifest_id": original.manifest_id,
            }
        )
    else:
        bundle = ProvenanceBundle(
            context=ExecutionContext(
                run_id=job_id,
                operation_id=job_id,
                tenant_id=principal.tenant_id,
                actor_id=principal.actor_id,
            )
        )
    session = AuditSession(bundle=bundle)
    session.event("run.reprocessing_started", subject_id=job_id)
    return session.bundle.model_dump(mode="json")


def chunk_envelope(runtime, result, provenance, principal):
    """Persist the new envelope beside immutable legacy chunk/result projections."""
    from chunk_embed import ChunkConfig, ChunkingResult
    from chunk_embed.identity import digest

    strategy = result.chunks.options.strategy
    identity = (
        runtime.client.chunk_registry.strategy_identity(strategy)
        if strategy != "semantic"
        else {
            "strategy": "semantic",
            "revision": "native-semantic-v1",
            "model": runtime.embedding_provider.capabilities
            if runtime.embedding_provider
            else None,
        }
    )
    config = ChunkConfig.model_validate(result.chunks.options.model_dump())
    envelope = ChunkingResult.model_validate(
        dict(
            chunk_set=result.chunks.model_dump(),
            resolved_config=config,
            strategy_identity=identity,
            provenance=provenance,
            fingerprint=digest(
                {"config": config, "strategy": identity, "generation": result.chunks.generation_id}
            ),
        )
    )
    return runtime.artifacts.put(
        envelope.model_dump_json().encode(),
        tenant_id=principal.tenant_id,
        kind="chunk-envelopes",
        content_type="application/json",
    )
