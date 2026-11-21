"""Previewed extraction generations over an immutable ontology-neutral parse."""

import uuid
from datetime import UTC, datetime

from pydantic import Field

from ..contracts import Contract, ProcessingResult
from ..errors import ConflictError, InputValidationError, SecurityPolicyError
from ..identity import digest, identifier
from ..ontology import ExtractionScope, OntologyBundle
from .artifacts import ArtifactRef


class ReprocessingRequest(Contract):
    document_id: str
    base_processing_generation: str
    ontology_version_id: str | None = None
    extraction_scope: ExtractionScope = Field(default_factory=ExtractionScope)
    allow_external_processing: bool = False


class ReprocessingService:
    def __init__(self, runtime):
        self.runtime = runtime

    def _scope(self, request, principal):
        if not request.ontology_version_id:
            if request.extraction_scope.class_uris is not None:
                raise InputValidationError("Class selection requires a pinned ontology version")
            return None, request.extraction_scope
        bundle = OntologyBundle.model_validate(
            self.runtime._get("ontology_version", request.ontology_version_id, principal)["payload"]
        )
        return bundle, self.runtime.ontologies.validate_scope(bundle, request.extraction_scope)

    def preview(self, request, principal):
        runtime = self.runtime
        request = ReprocessingRequest.model_validate(request)
        runtime._require_authoring(principal)
        runtime.authorization.require_document(principal, request.document_id)
        row = runtime._get("document", request.document_id, principal)
        metadata = row["payload"]
        if metadata["status"] != "complete":
            raise ConflictError("Only complete documents can be reprocessed")
        base = metadata.get("processing_generation", metadata["generation_id"])
        if base != request.base_processing_generation:
            raise ConflictError("Document processing generation changed; refresh the preview")
        bundle, scope = self._scope(request, principal)
        context = runtime.context(
            principal,
            allow_external=request.allow_external_processing,
            document_ids=[request.document_id],
        )
        if request.allow_external_processing:
            runtime._provider_for(
                principal, document_ids=[request.document_id], allow_external=True
            ).check()
        result = ProcessingResult.model_validate_json(
            runtime.artifacts.get(ArtifactRef.model_validate(metadata["result"]))
        )
        old = metadata.get("extraction_scope", {}).get("class_uris")
        new = scope.class_uris
        classes = {t.uri for t in bundle.terms if t.kind == "class"} if bundle else set()
        previous_version = metadata.get("ontology_version_id")
        previous_bundle = (
            OntologyBundle.model_validate(
                runtime._get("ontology_version", previous_version, principal)["payload"]
            )
            if previous_version
            else None
        )
        previous_classes = (
            {term.uri for term in previous_bundle.terms if term.kind == "class"}
            if previous_bundle
            else set()
        )
        before, after = (
            set(old if old is not None else previous_classes),
            set(new if new is not None else classes),
        )
        conflicts: list[dict] = []
        if runtime.settings.falkordb_url or runtime.adapters.graph_factory:
            graph = runtime.graph_for(principal)
            cursor = None
            while True:
                approved = runtime.graph_view(
                    principal,
                    graph=graph,
                    limit=200,
                    document_ids=[request.document_id],
                    cursor=cursor,
                )
                conflicts.extend(
                    dict(
                        assertion_id=a["id"],
                        state=a["state"],
                        action="preserve",
                        reason="Approved curation cannot be overwritten by extraction",
                    )
                    for a in approved["assertions"]
                )
                if approved["complete"]:
                    break
                cursor = approved.get("next_cursor")
                if not cursor or len(conflicts) > 100000:
                    raise ConflictError(
                        "Complete curation impact exceeds this adapter's bounded paging capability"
                    )
        text = "\n".join(b.text for b in result.document.blocks if not b.synthetic)
        from ..intelligence.extraction import Extractor

        extraction_options = runtime.settings.extraction_options.model_dump()
        windows = len(
            Extractor(runtime.provider, **extraction_options).plan_windows(result.document)
        )
        plan_id = "reprocess_" + uuid.uuid4().hex
        plan = dict(
            id=plan_id,
            document_id=request.document_id,
            state="previewed",
            base_processing_generation=base,
            ontology_version_id=bundle.version_id if bundle else None,
            extraction_mode="ontology_guided" if bundle else "open",
            extraction_scope=scope.model_dump(),
            extraction_options=extraction_options,
            extraction_configuration=runtime.settings.extraction_configuration,
            scope_diff=dict(
                added=sorted(after - before),
                removed=sorted(before - after),
                from_all=old is None,
                to_all=new is None,
                from_mode="ontology_guided" if previous_bundle else "open",
                to_mode="ontology_guided" if bundle else "open",
            ),
            conflicts=conflicts,
            estimates=dict(
                characters=len(text), utf8_bytes=len(text.encode()), max_model_calls=windows
            ),
            expires_at=runtime.ledger.clock() + 300,
            document_revision=row["revision"],
            result=metadata["result"],
            source=metadata["source"],
            parse_generation=result.document.generation_id,
            context=context.model_dump(),
            request=request.model_dump(),
            processing_generation=identifier(
                "processing",
                request.document_id,
                base,
                result.document.generation_id,
                bundle.version_id if bundle else "open",
                scope,
                extraction_options,
                "reprocessing-v1",
            ),
        )
        # Capture a protected SDK dependency plan, using the same ledger authority
        # that later accepts target windows. Legacy extractors keep their profile.
        if metadata.get("sdk_result_artifact") and request.allow_external_processing:
            from chunk_embed.documents import ChunkDocument
            from entity_extract.checkpoints import LedgerCheckpointStore

            from .extraction import configured_extractor, load_accepted_extraction

            guarded = runtime._provider_for(
                principal,
                document_ids=[request.document_id],
                allow_external=context.allow_external_processing,
                corpus=context.corpus_id or "default",
                allowed_models=context.allowed_models,
            )

            def checkpoint_access(action, record):
                guarded.check()
                return True

            extractor = configured_extractor(
                runtime,
                guarded,
                runtime.ontologies,
                checkpoint_store=LedgerCheckpointStore(
                    runtime.ledger,
                    tenant_id=principal.tenant_id,
                    actor=principal.actor_id,
                    authorize=checkpoint_access,
                ),
            )
            if hasattr(extractor, "plan_incremental"):
                _, previous = load_accepted_extraction(
                    runtime,
                    {
                        "artifact": runtime._get("candidates", metadata["candidate_id"], principal)[
                            "payload"
                        ]["artifact"],
                        "sdk_result_artifact": metadata["sdk_result_artifact"],
                        "metadata_ids": metadata["metadata_ids"],
                    },
                    guarded.check,
                )
                target = ChunkDocument.from_document(result.document).model_copy(
                    update={"generation_id": plan["processing_generation"]}
                )
                incremental = extractor.plan_incremental(
                    previous, target, bundle, context=context, scope=scope
                )
                incremental_ref = runtime.artifacts.put(
                    incremental.model_dump_json().encode(),
                    tenant_id=principal.tenant_id,
                    kind="incremental-plans",
                    content_type="application/json",
                )
                guarded.check()
                plan.update(
                    incremental_plan_artifact=incremental_ref.model_dump(),
                    previous_sdk_result_artifact=metadata["sdk_result_artifact"],
                    incremental_summary={
                        "id": incremental.id,
                        "reuse_windows": sum(d.action == "reuse" for d in incremental.windows),
                        "extract_windows": sum(d.action == "extract" for d in incremental.windows),
                    },
                )
        artifact = runtime.artifacts.put(
            __import__("json").dumps(plan, sort_keys=True).encode(),
            tenant_id=principal.tenant_id,
            kind="reprocessing-plans",
            content_type="application/json",
        )
        runtime._save(
            "reprocessing_plan",
            plan_id,
            {**plan, "artifact": artifact.model_dump()},
            principal,
            expected_revision=0,
            parents=[base] + ([bundle.version_id] if bundle else []),
        )
        return self.public(plan)

    @staticmethod
    def public(plan):
        return {
            **{
                k: v
                for k, v in plan.items()
                if k
                not in (
                    "document_revision",
                    "result",
                    "source",
                    "context",
                    "request",
                    "artifact",
                    "expires_at",
                    "incremental_plan_artifact",
                    "previous_sdk_result_artifact",
                )
            },
            "expires_at": datetime.fromtimestamp(plan["expires_at"], UTC).isoformat(),
        }

    def submit(self, plan_id, principal):
        runtime = self.runtime
        runtime._require_authoring(principal)
        row = runtime._get("reprocessing_plan", plan_id, principal)
        plan = row["payload"]
        runtime.authorization.require_document(principal, plan["document_id"])
        if plan["state"] == "submitted":
            return plan["operation"]
        if runtime.ledger.clock() >= plan["expires_at"]:
            raise ConflictError("Reprocessing preview expired; preview current inputs again")
        current = runtime._get("document", plan["document_id"], principal)
        if (
            current["revision"] != plan["document_revision"]
            or current["payload"]["result"] != plan["result"]
        ):
            raise ConflictError("Document changed after reprocessing preview")
        # Revalidate pinned scope and fresh host policy; a preview is no authority.
        request = ReprocessingRequest.model_validate(plan["request"])
        bundle, _scope = self._scope(request, principal)
        if not request.allow_external_processing:
            raise SecurityPolicyError(
                "External processing consent is required to submit extraction"
            )
        context = runtime.context(
            principal,
            allow_external=request.allow_external_processing,
            document_ids=[request.document_id],
        )
        runtime._provider_for(
            principal, document_ids=[request.document_id], allow_external=True
        ).check()
        job_id = identifier("reprocessing-job", plan_id)
        operation = dict(id=job_id, job_id=job_id, document_id=plan["document_id"], state="queued")
        claim = runtime.ledger.acquire_claim(
            "submit:" + plan_id,
            tenant=principal.tenant_id,
            kind="reprocessing.submit",
            owner=uuid.uuid4().hex,
            payload={"plan_id": plan_id},
            lease_seconds=30,
        )
        if claim is None:
            winner = runtime._get("reprocessing_plan", plan_id, principal)["payload"]
            if winner.get("operation"):
                return winner["operation"]
            raise ConflictError("Reprocessing submission is already in progress")
        job = dict(
            **operation,
            name=current["payload"]["name"],
            stage="captured",
            progress=0,
            error=None,
            created_at=datetime.now(UTC).isoformat(),
            source=plan["source"],
            media_type=current["payload"]["media_type"],
            ontology_version_id=bundle.version_id if bundle else None,
            extraction_scope=request.extraction_scope.model_dump(),
            extraction_options=plan["extraction_options"],
            extraction_configuration=plan.get("extraction_configuration"),
            context=context.model_dump(),
            allow_external_requested=request.allow_external_processing,
            chunk_strategy="structural",
            parse_options={},
            agent_assist=False,
            principal=principal.model_dump(),
            queue_kind=runtime.queue_kind,
            reprocessing=plan_id,
            result=plan["result"],
            processing_generation=plan["processing_generation"],
            base_document_revision=current["revision"],
            **{
                key: plan[key]
                for key in ("incremental_plan_artifact", "previous_sdk_result_artifact")
                if key in plan
            },
        )
        from .chunk_embedding import reprocessing_provenance

        job["provenance"] = reprocessing_provenance(
            current["payload"].get("provenance"), job_id=job_id, principal=principal
        )
        runtime.ledger.commit_claim(
            claim,
            records=[
                dict(kind="job", id=job_id, payload=job, expected_revision=0, parents=[plan_id]),
                dict(
                    kind="reprocessing_plan",
                    id=plan_id,
                    payload={**plan, "state": "submitted", "operation": operation},
                    expected_revision=row["revision"],
                ),
            ],
            terminal_state="complete",
            actor=principal.actor_id,
            dispatches=[
                dict(
                    id=job_id,
                    kind=runtime.scheduler.queue_kind,
                    payload=runtime.scheduler.dispatch_payload(
                        job_id, principal.tenant_id, principal.actor_id
                    ),
                )
            ],
        )
        return operation

    def save_profile(self, request, principal):
        runtime = self.runtime
        runtime._require_authoring(principal)
        name = request.get("name", "").strip()
        if not 1 <= len(name) <= 200:
            raise InputValidationError("Profile name must contain 1–200 characters")
        bundle = OntologyBundle.model_validate(
            runtime._get("ontology_version", request["ontology_version_id"], principal)["payload"]
        )
        scope = runtime.ontologies.validate_scope(
            bundle, ExtractionScope.model_validate(request["extraction_scope"])
        )
        value = dict(
            id=identifier("scope-profile", bundle.version_id, scope, name),
            name=name,
            ontology_version_id=bundle.version_id,
            extraction_scope=scope.model_dump(),
            digest=digest(scope),
        )
        existing = runtime.ledger.get("extraction_profile", value["id"], tenant=principal.tenant_id)
        if existing:
            return existing["payload"]
        runtime._save(
            "extraction_profile",
            value["id"],
            value,
            principal,
            expected_revision=0,
            parents=[bundle.version_id],
        )
        return value
