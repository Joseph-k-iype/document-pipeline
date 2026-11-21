"""Actual reusable document stages with immutable outputs and independent claims.

The coordinator and Temporal carry only operation identities and artifact refs.
Each entry resolves the captured operation again and admits the current actor.
"""

import asyncio
import json
import uuid

from monitoring_audit.monitor import instrument

from ..contracts import (
    ChunkOptions,
    ExtractionOptions,
    ParseOptions,
    ProcessingContext,
    ProcessingResult,
)
from ..errors import (
    CapabilityUnavailableError,
    ConflictError,
    DocumentSDKError,
    SecurityPolicyError,
    ValidationFailure,
)
from ..identity import identifier
from ..ontology import ExtractionScope, OntologyBundle
from .artifacts import ArtifactRef
from .claims import ClaimHeartbeat
from .security import Principal
from .stages import ResourceClass, StageReceipt, StageRequest


class StageBusyError(ConflictError):
    code = "operation_busy"
    retryable = True


class DocumentStageRunner:
    VERSION = "document-stages-v1"
    RESOURCES: dict[str, ResourceClass] = {
        "route": "native",
        "route_assist": "model",
        "extract": "model",
        "integrate": "graph",
        "activate": "native",
    }

    def __init__(self, runtime):
        self.runtime = runtime
        self.monitor = getattr(runtime, "monitor", None)

    def _id(self, operation_id, stage):
        return identifier("document-stage", operation_id, stage, self.VERSION)

    def _identity(self, request, principal):
        runtime = self.runtime
        row = runtime.ledger.get("job", request.operation_id, tenant=request.tenant_id)
        if not row:
            raise SecurityPolicyError("Captured operation is unavailable")
        job = row["payload"]
        captured = Principal.model_validate(job["principal"])
        principal = Principal.model_validate(principal)
        if runtime.host_policy and hasattr(runtime.host_policy, "resolve_principal"):
            principal = runtime.host_policy.resolve_principal(principal)
        if (
            (principal.tenant_id, principal.actor_id) != (captured.tenant_id, captured.actor_id)
            or principal.tenant_id != request.tenant_id
            or request.actor_id not in (None, principal.actor_id)
        ):
            raise SecurityPolicyError("Current actor does not match the captured operation")
        return job, principal

    @instrument("runtime.admission", component="runtime")
    def _admit(self, request, principal):
        job, principal = self._identity(request, principal)
        self.runtime._require_authoring(principal)
        self.runtime.authorization.require_document(principal, job["document_id"])
        if job["state"] == "cancelled":
            raise ConflictError("Captured operation was cancelled")
        return job, principal

    def _read(self, job, stage):
        row = self.runtime.ledger.get(
            "document_stage", self._id(job["id"], stage), tenant=job["principal"]["tenant_id"]
        )
        if not row:
            raise ConflictError(f"Required {stage} stage has no accepted output")
        receipt = StageReceipt.model_validate(row["payload"])
        return json.loads(self.runtime.artifacts.get(receipt.artifact))

    def _result(self, envelope):
        return ProcessingResult.model_validate_json(
            self.runtime.artifacts.get(ArtifactRef.model_validate(envelope["result"]))
        )

    @instrument("runtime.authorize", component="runtime")
    def _guard(self, job, principal, model=None):
        context = ProcessingContext.model_validate(job["context"])
        guarded = self.runtime._provider_for(
            principal,
            document_ids=[job["document_id"]],
            allow_external=context.allow_external_processing,
            corpus=context.corpus_id or "default",
            allowed_models=context.allowed_models,
        )
        guarded.check(model)
        return guarded

    def _output_policy(self, envelope, job, principal, stage):
        models = set(envelope.get("model_dependencies", []))
        metadata = envelope.get("metadata", {})
        models.update(metadata.get("model_dependencies", []))
        if metadata.get("candidate_id"):
            models.add(
                metadata.get("extraction_model") or self.runtime.provider.capabilities["model"]
            )
        if stage == "route_assist":
            models.add(
                job.get("agent_decision", {}).get("model")
                or self.runtime.provider.capabilities["model"]
            )
        for model in models:
            self._guard(job, principal, model)

    def _current_complete(self, job):
        row = self.runtime.ledger.get(
            "document", job["document_id"], tenant=job["principal"]["tenant_id"]
        )
        return (
            row
            if row
            and row["payload"].get("status") == "complete"
            and (
                not job.get("reprocessing")
                or row["payload"].get("processing_generation") == job.get("processing_generation")
            )
            else None
        )

    @instrument("runtime.document", component="runtime")
    def run(self, request, principal):
        request = StageRequest.model_validate(request)
        if request.stage not in (*self.RESOURCES, "prepare"):
            raise ValueError("Unsupported document stage")
        job, principal = self._identity(request, principal)
        runtime = self.runtime
        key = self._id(job["id"], request.stage)
        accepted = runtime.ledger.get("document_stage", key, tenant=principal.tenant_id)
        if accepted:
            self._admit(request, principal)
            receipt = StageReceipt.model_validate(accepted["payload"])
            if request.resource_class != receipt.resource_class:
                raise ValidationFailure(
                    "Accepted document stage belongs to a different resource class"
                )
            envelope = json.loads(runtime.artifacts.get(receipt.artifact))
            self._output_policy(envelope, job, principal, request.stage)
            # Verify all immutable result/candidate dependencies before reuse.
            for dependency in [
                "result",
                "candidate_artifact",
                "sdk_result_artifact",
                "incremental_result_artifact",
                "incremental_plan_artifact",
            ]:
                if envelope.get(dependency):
                    runtime.artifacts.get(ArtifactRef.model_validate(envelope[dependency]))
            self._admit(request, principal)
            self._output_policy(envelope, job, principal, request.stage)
            return receipt
        resource = self.RESOURCES.get(request.stage)
        if request.stage == "prepare":
            routed = self._read(
                job,
                "route_assist"
                if job.get("agent_assist")
                and job.get("parse_options", {}).get("strategy", "auto") == "auto"
                else "route",
            )
            resource = routed["prepare_resource"]
        if request.resource_class != resource:
            raise ValidationFailure("Document stage was dispatched to the wrong resource class")
        claim = runtime.ledger.acquire_claim(
            key,
            tenant=principal.tenant_id,
            kind="document.stage." + request.stage,
            owner=uuid.uuid4().hex,
            payload={"operation_id": job["id"], "stage": request.stage},
            lease_seconds=60,
            max_attempts=20,
        )
        if claim is None:
            # A losing owner can reuse only an already accepted immutable receipt.
            winner = runtime.ledger.get("document_stage", key, tenant=principal.tenant_id)
            if winner:
                return self.run(request, principal)
            raise StageBusyError("Document stage is owned or exhausted")
        callback = getattr(runtime._execution, "on_stage_claim", None)
        if callback:
            callback(claim)
        previous = {
            name: getattr(runtime._execution, name, None)
            for name in ["claim", "heartbeat", "policy_guard"]
        }
        try:
            with ClaimHeartbeat(runtime.ledger, claim, lease_seconds=60) as pulse:
                (
                    runtime._execution.claim,
                    runtime._execution.heartbeat,
                    runtime._execution.policy_guard,
                ) = claim, pulse, None
                job, principal = self._admit(request, principal)
                pulse.check()
                outcome, records, next_stage, next_resource = getattr(self, "_" + request.stage)(
                    job, principal
                )
                self._admit(request, principal)
                self._output_policy(outcome, job, principal, request.stage)
                pulse.check()
                artifact = runtime.artifacts.put(
                    json.dumps(outcome, ensure_ascii=False).encode(),
                    tenant_id=principal.tenant_id,
                    kind="stage-outputs",
                    content_type="application/json",
                )
                receipt = StageReceipt(
                    tenant_id=principal.tenant_id,
                    operation_id=job["id"],
                    stage=request.stage,
                    stage_id=key,
                    state="partial"
                    if request.stage == "activate"
                    and outcome.get("metadata", {}).get("extraction_complete") is False
                    and outcome.get("metadata", {}).get("extraction_state") != "pending_consent"
                    else "complete",
                    artifact=artifact,
                    document_id=job["document_id"],
                    document_generation_id=outcome.get("metadata", {}).get("generation_id"),
                    resource_class=resource,
                    next_stage=next_stage,
                    next_resource_class=next_resource,
                )
                records.append(
                    dict(
                        kind="document_stage",
                        id=key,
                        payload=receipt.model_dump(mode="json"),
                        expected_revision=0,
                        parents=[job["id"]],
                    )
                )
                # Artifact acknowledgement is an external boundary. Live
                # source/role/model policy may change during that write.
                self._admit(request, principal)
                self._output_policy(outcome, job, principal, request.stage)
                pulse.check()
                runtime.ledger.commit_claim(
                    claim, records=records, terminal_state="complete", actor=principal.actor_id
                )
                return receipt
        except Exception as error:
            try:
                runtime.ledger.assert_claim(claim)
                if (
                    isinstance(error, DocumentSDKError)
                    and not error.retryable
                    and not isinstance(error, ConflictError)
                ):
                    current = runtime.ledger.get("job", job["id"], tenant=principal.tenant_id)
                    records = []
                    if current and current["payload"].get("state") not in ("complete", "cancelled"):
                        records = [
                            dict(
                                kind="job",
                                id=job["id"],
                                expected_revision=current["revision"],
                                payload={
                                    **current["payload"],
                                    "state": "failed",
                                    "stage": request.stage,
                                    "error": error.as_dict(),
                                },
                            )
                        ]
                    runtime.ledger.commit_claim(
                        claim, records=records, terminal_state="failed", actor=principal.actor_id
                    )
                else:
                    runtime.ledger.retry(claim.id, claim.owner, claim.fence, delay=0)
            except ConflictError:
                raise StageBusyError("Document stage lost its acceptance fence") from error
            raise
        finally:
            for name, value in previous.items():
                setattr(runtime._execution, name, value)

    @instrument("runtime.route", component="runtime")
    def _route(self, job, principal):
        runtime = self.runtime
        if self._current_complete(job):
            return {"prepare_resource": "native"}, [], "activate", "native"
        options = ParseOptions(**job.get("parse_options", {}))
        resource = "native"
        if not job.get("reprocessing"):
            payload = runtime.artifacts.get(ArtifactRef.model_validate(job["source"]))
            profile = runtime.client.profile(payload, media_type=job["media_type"], options=options)
            capabilities = [
                cap
                for cap in runtime.client.inspect_capabilities()
                if cap.available and job["media_type"] in cap.formats
            ]
            engine = options.strategy if options.strategy != "auto" else profile.recommended_engine
            chosen = next((cap for cap in capabilities if cap.engine_id == engine), None)
            if chosen is None:
                raise CapabilityUnavailableError(
                    "Selected parser has no available resource manifest"
                )
            resource = chosen.resource_class
            if (
                options.strategy == "auto"
                and options.max_fallback_attempts
                and any(cap.resource_class == "layout" for cap in capabilities)
            ):
                resource = "layout"
        assisted = job.get("agent_assist") and options.strategy == "auto"
        return (
            {"prepare_resource": resource},
            [],
            "route_assist" if assisted else "prepare",
            "model" if assisted else resource,
        )

    @instrument("runtime.route_assist", component="runtime")
    def _route_assist(self, job, principal):
        runtime = self.runtime
        self._read(job, "route")
        claim = {"id": job["id"], "tenant": principal.tenant_id}
        payload = runtime.artifacts.get(ArtifactRef.model_validate(job["source"]))
        context = ProcessingContext.model_validate(job["context"])
        parse_options = ParseOptions(**job.get("parse_options", {}))
        if job.get("agent_assist") and parse_options.strategy == "auto":
            if job.get("agent_decision"):
                decision = job["agent_decision"]
            else:
                profile = runtime.client.profile(payload, media_type=job["media_type"])
                candidates = [
                    c.model_dump()
                    for c in runtime.client.inspect_capabilities()
                    if c.available and job["media_type"] in c.formats
                ]
                schema = {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "engine_id": {
                            "type": "string",
                            "enum": [c["engine_id"] for c in candidates],
                        },
                        "rationale": {"type": "string"},
                    },
                    "required": ["engine_id", "rationale"],
                }
                completion = asyncio.run(
                    runtime._provider_for(
                        principal,
                        document_ids=[job["document_id"]],
                        allow_external=context.allow_external_processing,
                        corpus=context.corpus_id or "default",
                        allowed_models=context.allowed_models,
                    ).complete_json(
                        "Choose a parser from the allowed capabilities using only the measured preflight. Prefer faithful evidence and layout, respect OCR needs and cost. Return a bounded routing recommendation; never invent an unavailable capability.",
                        json.dumps({"profile": profile.model_dump(), "candidates": candidates}),
                        schema,
                        context=context,
                    )
                )
                decision = completion.content
                if decision.get("engine_id") not in [c["engine_id"] for c in candidates]:
                    raise ValidationFailure("Routing assistant selected an unavailable engine")
                job["agent_decision"] = {
                    **decision,
                    "model": completion.model,
                    "usage": completion.usage,
                }
                runtime._save("job", claim["id"], job, principal)
            parse_options = parse_options.model_copy(update={"strategy": decision["engine_id"]})

        capability = next(
            cap
            for cap in runtime.client.inspect_capabilities()
            if cap.engine_id == parse_options.strategy and cap.available
        )
        return (
            {"prepare_resource": capability.resource_class},
            [],
            "prepare",
            capability.resource_class,
        )

    @instrument("runtime.prepare", component="runtime")
    def _prepare(self, job, principal):
        runtime = self.runtime
        claim = {"id": job["id"], "tenant": principal.tenant_id}
        payload = runtime.artifacts.get(ArtifactRef.model_validate(job["source"]))
        context = ProcessingContext.model_validate(job["context"])
        existing = runtime.ledger.get("document", job["document_id"], tenant=principal.tenant_id)
        parse_options = ParseOptions(**job.get("parse_options", {}))
        if job.get("agent_decision"):
            parse_options = parse_options.model_copy(
                update={"strategy": job["agent_decision"]["engine_id"]}
            )
        job.update(state="running", stage="parse", progress=10)
        runtime._save("job", job["id"], job, principal)

        def process():
            return runtime.executor.process(
                payload,
                parse=parse_options,
                media_type=job["media_type"],
                document_id=job["document_id"],
                context=context,
                chunk=ChunkOptions(
                    strategy="hybrid"
                    if job["chunk_strategy"] == "semantic"
                    else job["chunk_strategy"]
                ),
                timeout_seconds=120,
                deadline_seconds=120,
            )

        if job.get("reprocessing"):
            if not existing or existing["revision"] != job["base_document_revision"]:
                raise ConflictError("Document changed before reprocessing execution")
            result = ProcessingResult.model_validate_json(
                runtime.artifacts.get(ArtifactRef.model_validate(job["result"]))
            )
        elif (
            job.get("prepared_result")
            and job.get("prepared_context") == context.model_dump()
            and job.get("prepared_parse_options") == parse_options.model_dump()
        ):
            result = ProcessingResult.model_validate_json(
                runtime.artifacts.get(ArtifactRef.model_validate(job["prepared_result"]))
            )
        elif job["media_type"] == "application/pdf":
            with runtime._layout:
                result = process()
        else:
            result = process()
        from ..conformance import validate_chunk_set, validate_document_artifact
        from ..parsing import load_source

        if not job.get("reprocessing"):
            _, expected_source = load_source(
                payload, parse_options, job["media_type"], context, job["document_id"]
            )
            producer = next(
                (
                    c
                    for c in runtime.client.inspect_capabilities()
                    if c.engine_id == result.document.parser_id and c.available
                ),
                None,
            )
            if producer is None:
                raise ValidationFailure("Execution adapter returned an unregistered parser")
            validate_document_artifact(
                result.document,
                source=expected_source,
                requirements=parse_options,
                producer=producer,
            ).raise_for_errors()
        validate_chunk_set(
            result.document, result.chunks, options=result.chunks.options
        ).raise_for_errors()
        if job.get("agent_decision"):
            routing = [
                {
                    **r,
                    "requested": job.get("parse_options", {}).get("strategy", "auto"),
                    "assistant": job["agent_decision"],
                }
                for r in result.document.routing
            ]
            result = result.model_copy(
                update={"document": result.document.model_copy(update={"routing": routing})}
            )
        parse_ref = runtime.artifacts.put(
            result.document.model_dump_json().encode(),
            tenant_id=claim["tenant"],
            kind="parse",
            content_type="application/json",
        )
        chunk_ref = runtime.artifacts.put(
            result.chunks.model_dump_json().encode(),
            tenant_id=claim["tenant"],
            kind="chunks",
            content_type="application/json",
        )
        result_ref = runtime.artifacts.put(
            result.model_dump_json().encode(),
            tenant_id=claim["tenant"],
            kind="results",
            content_type="application/json",
        )
        if not job.get("reprocessing"):
            job.update(
                prepared_result=result_ref.model_dump(),
                prepared_context=context.model_dump(),
                prepared_parse_options=parse_options.model_dump(),
                stage="prepared",
                progress=40,
            )
            runtime._save("job", claim["id"], job, principal)
        runtime._save(
            "artifact",
            result.document.generation_id,
            {
                "stage": "parse",
                "artifact": parse_ref.model_dump(),
                "source": job["source"],
                "parser_id": result.document.parser_id,
                "parser_version": result.document.parser_version,
                "config_digest": result.document.config_digest,
            },
            principal,
            parents=[job["document_id"], claim["id"]],
        )
        runtime._save(
            "artifact",
            result.chunks.generation_id,
            {
                "stage": "chunks",
                "artifact": chunk_ref.model_dump(),
                "options": result.chunks.options.model_dump(),
            },
            principal,
            parents=[result.document.generation_id],
        )
        from .chunk_embedding import chunk_envelope, prepared_provenance

        provenance = prepared_provenance(job, result, principal=principal, ledger=runtime.ledger)
        provenance_ref = runtime.artifacts.put(
            json.dumps(provenance).encode(),
            tenant_id=principal.tenant_id,
            kind="provenance",
            content_type="application/json",
        )
        metadata = {
            "provenance": provenance,
            "provenance_artifact": provenance_ref.model_dump(),
            "chunk_envelope_artifact": chunk_envelope(
                runtime, result, provenance, principal
            ).model_dump(),
            "id": job["document_id"],
            "name": job["name"],
            "media_type": job["media_type"],
            "status": "complete",
            "created_at": job["created_at"],
            "block_count": len(result.document.blocks),
            "chunk_count": len(result.chunks.chunks),
            "quality": result.document.quality.model_dump(),
            "source": job["source"],
            "result": result_ref.model_dump(),
            "generation_id": result.document.generation_id,
            "processing_generation": job.get(
                "processing_generation", result.document.generation_id
            ),
            "ontology_version_id": job["ontology_version_id"],
            "extraction_scope": job.get("extraction_scope", {"class_uris": None}),
            "context": job["context"],
            "extraction_state": ("pending" if runtime.provider else "pending_provider")
            if job.get("allow_external_requested", context.allow_external_processing)
            else "pending_consent",
            "extraction_mode": "ontology_guided" if job["ontology_version_id"] else "open",
            "extraction_complete": False,
            "requested_chunk_strategy": job["chunk_strategy"],
            "executed_chunk_strategy": result.chunks.options.strategy,
        }
        if not job.get("reprocessing"):
            runtime._save(
                "document",
                job["document_id"],
                {**metadata, "status": "prepared"},
                principal,
                parents=[result.document.generation_id, result.chunks.generation_id],
            )

        dependencies = sorted(
            {
                chunk.annotations["semantic_model"]
                for chunk in result.chunks.chunks
                if chunk.annotations.get("semantic_model")
            }
        )
        metadata["model_dependencies"] = dependencies
        return (
            {
                "result": result_ref.model_dump(),
                "metadata": metadata,
                "model_dependencies": dependencies,
            },
            [],
            "extract",
            "model",
        )

    def _semantic_chunks(self, envelope, job, principal):
        from ..conformance import validate_chunk_set
        from ..intelligence.semantic_chunking import SemanticChunker

        runtime = self.runtime
        result = self._result(envelope)
        if result.chunks.options.strategy == "semantic":
            self._output_policy(envelope, job, principal, "extract")
            return envelope
        if runtime.embedding_provider is None or not runtime.embedding_provider.capabilities.get(
            "embedding_model"
        ):
            raise CapabilityUnavailableError(
                "Semantic chunking requires a configured embedding provider"
            )
        context = ProcessingContext.model_validate(job["context"])
        provider = runtime._provider_for(
            principal,
            document_ids=[job["document_id"]],
            allow_external=context.allow_external_processing,
            corpus=context.corpus_id or "default",
            allowed_models=context.allowed_models,
            cache_identity=result.document.generation_id,
        )
        provider.check(runtime.embedding_provider.capabilities["embedding_model"])
        options = ChunkOptions(strategy="semantic")
        chunks = asyncio.run(
            SemanticChunker(provider).chunk(result.document, options, context=context)
        )
        validate_chunk_set(result.document, chunks, options=options).raise_for_errors()
        result = result.model_copy(update={"chunks": chunks})
        chunk_ref = runtime.artifacts.put(
            chunks.model_dump_json().encode(),
            tenant_id=principal.tenant_id,
            kind="chunks",
            content_type="application/json",
        )
        result_ref = runtime.artifacts.put(
            result.model_dump_json().encode(),
            tenant_id=principal.tenant_id,
            kind="results",
            content_type="application/json",
        )
        runtime._save(
            "artifact",
            chunks.generation_id,
            {
                "stage": "chunks",
                "artifact": chunk_ref.model_dump(),
                "options": chunks.options.model_dump(),
            },
            principal,
            parents=[result.document.generation_id],
        )
        job.update(prepared_result=result_ref.model_dump())
        runtime._save("job", job["id"], job, principal)
        metadata = {
            **envelope["metadata"],
            "result": result_ref.model_dump(),
            "chunk_count": len(chunks.chunks),
            "executed_chunk_strategy": "semantic",
        }
        from .chunk_embedding import chunk_envelope, prepared_provenance

        provenance = prepared_provenance(job, result, principal=principal, ledger=runtime.ledger)
        metadata["provenance"] = provenance
        metadata["provenance_artifact"] = runtime.artifacts.put(
            json.dumps(provenance).encode(),
            tenant_id=principal.tenant_id,
            kind="provenance",
            content_type="application/json",
        ).model_dump()
        metadata["chunk_envelope_artifact"] = chunk_envelope(
            runtime, result, provenance, principal
        ).model_dump()
        metadata["model_dependencies"] = sorted(
            {
                chunk.annotations["semantic_model"]
                for chunk in chunks.chunks
                if chunk.annotations.get("semantic_model")
            }
        )
        return {
            **envelope,
            "result": result_ref.model_dump(),
            "metadata": metadata,
            "model_dependencies": sorted(
                {
                    chunk.annotations["semantic_model"]
                    for chunk in chunks.chunks
                    if chunk.annotations.get("semantic_model")
                }
            ),
        }

    @instrument("runtime.validate", component="runtime")
    def _assess_candidate(self, candidate, accepted, metadata, context, principal):
        """Explicitly enabled observation runs only after extraction acceptance."""
        runtime = self.runtime
        if not getattr(runtime.settings, "verification_enabled", False):
            return
        if not context.allow_external_processing:
            metadata["verification"] = {"state": "pending_consent"}
            return
        if not candidate.complete or not candidate.assertions:
            metadata["verification"] = {
                "state": "not_applicable" if candidate.complete else "incomplete_candidate"
            }
            return
        captured = runtime.ledger.get("candidates", candidate.id, tenant=principal.tenant_id)
        if captured is None or captured["payload"].get("artifact") != accepted.model_dump():
            raise ValidationFailure(
                "Verification requires the accepted immutable candidate artifact"
            )
        from collections import Counter

        from ..knowledge import VerificationRequest

        try:
            receipt = asyncio.run(
                runtime.knowledge.assess(
                    VerificationRequest(candidate_id=candidate.id, allow_external_processing=True),
                    principal,
                )
            )
        except (SecurityPolicyError, ConflictError):
            raise
        except DocumentSDKError as exc:
            metadata["verification"] = {
                "state": "error",
                "error_code": exc.code,
                "mode": getattr(runtime.settings, "verification_mode", "observation"),
            }
            return
        metadata["verification"] = {
            "state": "complete" if receipt["complete"] else "needs_review",
            "mode": receipt["mode"],
            "complete": receipt["complete"],
            "assessment_ids": [item.id for item in receipt["items"]],
            "verdict_counts": dict(Counter(item.status for item in receipt["items"])),
            "calls": sum(item.calls for item in receipt["items"]),
            "remaining": receipt["remaining"],
        }

    @instrument("runtime.extract", component="runtime")
    def _extract(self, job, principal):
        runtime = self.runtime
        claim = {"id": job["id"], "tenant": principal.tenant_id}
        envelope = self._read(job, "prepare")
        self._output_policy(envelope, job, principal, "extract")
        if job["chunk_strategy"] == "semantic":
            envelope = self._semantic_chunks(envelope, job, principal)
        result = self._result(envelope)
        metadata = envelope["metadata"]
        context = ProcessingContext.model_validate(job["context"])
        accepted = None
        rich_links = {}
        if job.get("allow_external_requested", context.allow_external_processing):
            if runtime.provider is None:
                raise CapabilityUnavailableError(
                    "OpenRouter must be configured for requested knowledge-product extraction"
                )
            from ..intelligence.extraction import (
                EXTRACTION_CACHE_VERSION,
            )
            from .extraction_cache import AcceptedExtractionOutputs

            bundle = (
                OntologyBundle.model_validate(
                    runtime._get("ontology_version", job["ontology_version_id"], principal)[
                        "payload"
                    ]
                )
                if job["ontology_version_id"]
                else None
            )
            scope = ExtractionScope.model_validate(job.get("extraction_scope", {}))
            extraction_options = ExtractionOptions.model_validate(
                job.get(
                    "extraction_options",
                    {
                        "window_chars": 10000,
                        "max_windows": 64,
                        "overlap_chars": 256,
                        "concurrency": 2,
                    },
                )
            )
            if bundle:
                scope = runtime.ontologies.validate_scope(bundle, scope)
            ontology_version = bundle.version_id if bundle else ""
            extraction_document = result.document.model_copy(
                update={"generation_id": metadata["processing_generation"]}
            )
            from .extraction import (
                accept_extraction_output,
                configured_extractor,
                extraction_identity,
                load_accepted_extraction,
            )

            profile_identity = extraction_identity(runtime, job)
            cache_id = identifier(
                "extraction",
                extraction_document.generation_id,
                ontology_version,
                runtime.provider.capabilities["model"],
                EXTRACTION_CACHE_VERSION,
                scope,
                extraction_options,
                *([profile_identity] if profile_identity is not None else []),
            )
            guarded = runtime._provider_for(
                principal,
                document_ids=[job["document_id"]],
                allow_external=context.allow_external_processing,
                corpus=context.corpus_id or "default",
                allowed_models=context.allowed_models,
            )
            guarded.check()
            cached = runtime.ledger.get("extraction", cache_id, tenant=claim["tenant"])
            if cached:
                accepted = ArtifactRef.model_validate(cached["payload"]["artifact"])
                candidate, _ = load_accepted_extraction(runtime, cached["payload"], guarded.check)
                rich_links = {
                    key: cached["payload"][key]
                    for key in (
                        "sdk_result_artifact",
                        "metadata_ids",
                        "incremental_result_artifact",
                        "incremental_plan_artifact",
                    )
                    if key in cached["payload"]
                }
            else:
                from entity_extract.checkpoints import LedgerCheckpointStore
                from entity_extract.ledger import LedgerMetadataStore

                def metadata_access(action, record):
                    guarded.check()
                    return True

                extraction_metadata = LedgerMetadataStore(
                    runtime.ledger,
                    tenant_id=principal.tenant_id,
                    actor=principal.actor_id,
                    authorize=metadata_access,
                    claim=getattr(runtime._execution, "claim", None),
                )
                extractor = configured_extractor(
                    runtime,
                    guarded,
                    runtime.ontologies,
                    job=job,
                    metadata_store=extraction_metadata,
                    checkpoint_store=LedgerCheckpointStore(
                        runtime.ledger,
                        tenant_id=principal.tenant_id,
                        actor=principal.actor_id,
                        authorize=metadata_access,
                        claim=getattr(runtime._execution, "claim", None),
                    ),
                    **extraction_options.model_dump(),
                    allow_partial_results=True,
                    accepted_outputs=AcceptedExtractionOutputs(
                        runtime.ledger,
                        runtime.artifacts,
                        principal,
                        claim=getattr(runtime._execution, "claim", None),
                        admission=guarded.check,
                    ),
                    context_retriever=(
                        runtime.ontology_service.retriever(bundle, principal) if bundle else None
                    ),
                )
                if hasattr(extractor, "extract_result"):
                    from chunk_embed.documents import ChunkDocument
                    from chunk_embed.provenance import ProvenanceBundle

                    extraction_document = ChunkDocument.from_document(extraction_document)
                    if metadata.get("provenance"):
                        extraction_document = extraction_document.model_copy(
                            update={
                                "provenance": ProvenanceBundle.model_validate(
                                    metadata["provenance"]
                                )
                            }
                        )
                    incremental_links = {}
                    if job.get("incremental_plan_artifact"):
                        from entity_extract.incremental import IncrementalPlan
                        from entity_extract.models import ExtractionResult

                        guarded.check()
                        previous = ExtractionResult.model_validate_json(
                            runtime.artifacts.get(
                                ArtifactRef.model_validate(job["previous_sdk_result_artifact"])
                            )
                        )
                        incremental_plan = IncrementalPlan.model_validate_json(
                            runtime.artifacts.get(
                                ArtifactRef.model_validate(job["incremental_plan_artifact"])
                            )
                        )
                        guarded.check()
                        incremental = asyncio.run(
                            extractor.extract_incremental_result(
                                previous,
                                extraction_document,
                                incremental_plan,
                                bundle,
                                context=context,
                                scope=scope,
                            )
                        )
                        rich = incremental.result
                        incremental_ref = runtime.artifacts.put(
                            incremental.model_dump_json().encode(),
                            tenant_id=claim["tenant"],
                            kind="incremental-results",
                            content_type="application/json",
                        )
                        guarded.check()
                        incremental_links = {
                            "incremental_result_artifact": incremental_ref.model_dump(),
                            "incremental_plan_artifact": job["incremental_plan_artifact"],
                        }
                    else:
                        rich = asyncio.run(
                            extractor.extract_result(
                                extraction_document, bundle, context=context, scope=scope
                            )
                        )
                    rich_ref = runtime.artifacts.put(
                        rich.model_dump_json().encode(),
                        tenant_id=claim["tenant"],
                        kind="extraction-results",
                        content_type="application/json",
                    )
                    guarded.check()
                    rich_links = {
                        "sdk_result_artifact": rich_ref.model_dump(),
                        "metadata_ids": [record.id for record in rich.metadata.records],
                        **incremental_links,
                    }
                    candidate = rich.as_candidate_set()
                else:
                    candidate = asyncio.run(
                        extractor.extract(extraction_document, bundle, context=context, scope=scope)
                    )
                accepted = runtime.artifacts.put(
                    candidate.model_dump_json().encode(),
                    tenant_id=claim["tenant"],
                    kind="candidates",
                    content_type="application/json",
                )
                guarded.check()
                if candidate.complete:
                    winner = accept_extraction_output(
                        runtime,
                        cache_id,
                        {
                            "artifact": accepted.model_dump(),
                            "model": candidate.model,
                            "ontology_version": ontology_version,
                            **rich_links,
                        },
                        principal,
                        admission=guarded.check,
                        parents=[p for p in [result.document.generation_id, ontology_version] if p],
                    )
                    candidate, _ = load_accepted_extraction(runtime, winner, guarded.check)
                    accepted = ArtifactRef.model_validate(winner["artifact"])
                    rich_links = {
                        key: winner[key]
                        for key in (
                            "sdk_result_artifact",
                            "metadata_ids",
                            "incremental_result_artifact",
                            "incremental_plan_artifact",
                        )
                        if key in winner
                    }
            guarded.check()
            runtime._save(
                "candidates",
                candidate.id,
                {
                    "artifact": accepted.model_dump(),
                    "document_id": job["document_id"],
                    "ontology_version": ontology_version,
                    "parse_generation_id": result.document.generation_id,
                    "processing_generation": extraction_document.generation_id,
                    "model": candidate.model,
                    "usage": candidate.usage,
                    **rich_links,
                },
                principal,
                parents=[p for p in [result.chunks.generation_id, ontology_version] if p],
            )
            guarded.check()
            runtime._execution.policy_guard = guarded.check
            metadata.update(
                extraction_state="candidate" if candidate.complete else candidate.state,
                candidate_id=candidate.id,
                extraction_model=candidate.model,
                window_manifest=[w.model_dump() for w in candidate.window_manifest],
                extraction_complete=candidate.complete,
                extraction_mode=candidate.extraction_mode,
                **rich_links,
            )
            if not candidate.complete:
                metadata["status"] = "partial"
            self._assess_candidate(candidate, accepted, metadata, context, principal)
            guarded.check()

        return (
            {
                **envelope,
                "metadata": metadata,
                "candidate_artifact": accepted.model_dump() if accepted else None,
                **rich_links,
            },
            [],
            "integrate",
            "graph",
        )

    @instrument("runtime.integrate", component="runtime")
    def _integrate(self, job, principal):
        runtime = self.runtime
        envelope = self._read(job, "extract")
        self._output_policy(envelope, job, principal, "integrate")
        metadata = envelope["metadata"]
        if envelope.get("candidate_artifact"):
            from ..intelligence.extraction import CandidateAssertionSet

            candidate = CandidateAssertionSet.model_validate_json(
                runtime.artifacts.get(ArtifactRef.model_validate(envelope["candidate_artifact"]))
            )
            guarded = self._guard(job, principal)
            runtime._execution.policy_guard = guarded.check
            if (
                candidate.complete
                and (runtime.settings.falkordb_url or runtime.adapters.graph_factory)
                and (candidate.entities or candidate.assertions)
            ):
                if job.get("reprocessing"):
                    staging = runtime._graph(
                        identifier(
                            "reprocess-draft",
                            principal.tenant_id,
                            metadata["processing_generation"],
                        )
                    ).initialize()
                    runtime.integrate_candidates(candidate, principal, graph=staging)
                    metadata.update(
                        integration_draft_graph=staging.name,
                        integration_draft_revision=staging.head()["revision"],
                        integration_state="isolated_needs_review",
                    )
                else:
                    runtime.integrate_candidates(candidate, principal)
                    metadata["integration_state"] = "needs_review"
            elif candidate.complete:
                metadata["integration_state"] = (
                    "empty"
                    if not (candidate.entities or candidate.assertions)
                    else "pending_graph_adapter"
                )

        return {**envelope, "metadata": metadata}, [], "activate", "native"

    @instrument("runtime.accept", component="runtime")
    def _activate(self, job, principal):
        runtime = self.runtime
        existing = self._current_complete(job)
        if existing:
            metadata = existing["payload"]
            runtime.artifacts.get(ArtifactRef.model_validate(metadata["result"]))
            job.update(state="complete", stage="complete", progress=100, error=None)
            return (
                {"result": metadata["result"], "metadata": metadata},
                [dict(kind="job", id=job["id"], payload=job)],
                None,
                None,
            )
        envelope = self._read(job, "integrate")
        self._output_policy(envelope, job, principal, "activate")
        metadata = envelope["metadata"]
        result = self._result(envelope)
        incomplete = (
            metadata.get("extraction_complete") is False
            and metadata.get("extraction_state") != "pending_consent"
        )
        if incomplete:
            job.update(
                state="failed",
                stage="extraction",
                progress=90,
                error={
                    "code": "partial_extraction",
                    "message": "One or more extraction windows need retry",
                    "retryable": True,
                    "stage": "extraction",
                    "candidate_id": metadata["candidate_id"],
                },
            )
        else:
            job.update(state="complete", stage="complete", progress=100, error=None)
        records = [
            dict(
                kind="document",
                id=job["document_id"],
                payload=metadata,
                expected_revision=job.get("base_document_revision"),
                parents=[result.document.generation_id, result.chunks.generation_id],
            ),
            dict(
                kind="processing_generation",
                id=metadata["processing_generation"],
                payload={
                    **metadata,
                    "job_id": job["id"],
                    "reprocessing_plan": job.get("reprocessing"),
                },
                parents=[result.document.generation_id, job["id"]],
            ),
            dict(kind="job", id=job["id"], payload=job),
        ]
        return envelope, records, None, None
