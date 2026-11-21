"""Thin FastAPI boundary; shared deployments must inject trusted identity/policy."""

import asyncio
import json
from contextlib import asynccontextmanager
from typing import Annotated, Any, Protocol
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, File, Form, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import Field, ValidationError
from starlette.exceptions import HTTPException

from ..contracts import ChunkOptions, ChunkSet, Contract, DocumentArtifact
from ..errors import (
    CapabilityUnavailableError,
    ConflictError,
    DocumentSDKError,
    InputValidationError,
    OntologyUploadRequiredError,
    ResourceLimitError,
    SecurityPolicyError,
)
from ..intelligence.extraction import Mention
from ..knowledge import (
    ConflictDetectionResult,
    ContextBundle,
    ContextRequest,
    ManagedKnowledgeHistory,
    ManagedKnowledgeRecord,
    MemoryDeletion,
    MemoryPreview,
    MemoryRecord,
    MemoryResults,
    MemorySaveRequest,
    MemorySearchRequest,
    VerificationBatch,
    VerificationRequest,
    WikiCompileRequest,
    WikiPageVersion,
)
from ..ontology import ExtractionScope
from ..ontology.mentions import OntologyMentionResult
from ..ontology.models import OntologyTerm
from ..runtime.knowledge_management import (
    ConflictDetectionRequest,
    MigrationPreviewRequest,
    ResolutionProposalRequest,
    ResolutionReviewRequest,
    RuleProposalRequest,
    RuleRegressionRequest,
    RuleReviewRequest,
)
from ..runtime.reprocessing import ReprocessingRequest
from ..runtime.security import Principal
from ..semantic import AssertionRecord
from ..structure import StructureInspection
from .service import Settings, WorkbenchService


class IdentityProvider(Protocol):
    async def authenticate(self, request: Request) -> Principal: ...


class RequestByteLimit:
    def __init__(self, app, max_bytes):
        self.app, self.max_bytes = app, max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        total = 0
        exceeded = False
        sent = False

        async def bounded_receive():
            nonlocal total, exceeded
            message = await receive()
            if message["type"] == "http.request":
                total += len(message.get("body", b""))
                if total > self.max_bytes:
                    exceeded = True
                    raise HTTPException(413, "Request exceeds byte budget")
            return message

        async def bounded_send(message):
            nonlocal sent
            if exceeded:
                payload = (
                    b'{"error":{"code":"resource_limit","message":"Request exceeds byte budget"}}'
                )
                if message["type"] == "http.response.start":
                    message = {
                        **message,
                        "status": 413,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"content-length", str(len(payload)).encode()),
                        ],
                    }
                elif message["type"] == "http.response.body":
                    if sent:
                        return
                    message = {"type": "http.response.body", "body": payload, "more_body": False}
                    sent = True
            await send(message)

        await self.app(scope, bounded_receive, bounded_send)


class OntologyInput(Contract):
    name: str = Field(default="Ontology", max_length=500)
    syntax: str = "turtle"
    content: str = Field(max_length=8 * 1024 * 1024)
    dependencies: dict[str, str] | None = None


class ValidationInput(Contract):
    data: str = Field(max_length=8 * 1024 * 1024)
    shapes: str = Field(max_length=8 * 1024 * 1024)
    syntax: str = "turtle"


class MentionPreviewInput(Contract):
    expected_document_generation_id: str = Field(min_length=1, max_length=256)
    ontology_version_id: str = Field(min_length=1, max_length=256)
    scope: ExtractionScope | None = None


class ChangeInput(Contract):
    title: str = Field(min_length=1, max_length=500)
    target_type: str
    ontology_id: str | None = None
    base_version: str | int
    operations: list[dict] = Field(min_length=1, max_length=200)
    rationale: str = Field(min_length=1, max_length=8000)


class ProposalInput(Contract):
    instruction: str = Field(min_length=1, max_length=8000)
    ontology_id: str
    document_id: str | None = None
    allow_external_processing: bool = False


class SearchInput(Contract):
    query: str = Field(min_length=1, max_length=8000)
    mode: str = "hybrid"
    limit: int = Field(default=10, ge=1, le=100)
    release_id: str | None = None
    allow_external_processing: bool = False


class ReleaseInput(Contract):
    name: str = Field(default="", max_length=500)
    corpus_id: str = Field(default="default", max_length=128)
    document_ids: list[str] = Field(min_length=1, max_length=10000)
    ontology_id: str | None = None
    shape_version_id: str | None = None
    domain: str | None = Field(default=None, min_length=1, max_length=128)


class PublishInput(Contract):
    expected_revision: int | None = Field(default=None, ge=0)


class ChunkPreviewInput(Contract):
    options: ChunkOptions
    allow_external_processing: bool = False


class DocumentDetailOutput(Contract):
    document: DocumentArtifact
    chunks: ChunkSet
    metadata: dict[str, Any]


class ChunkPreviewOutput(Contract):
    id: str
    chunks: ChunkSet
    stats: dict[str, int | float]
    base_chunk_generation_id: str


class OntologyClassesOutput(Contract):
    ontology_version_id: str
    items: list[OntologyTerm]
    total: int
    total_classes: int
    offset: int
    limit: int


class RecommendationInput(Contract):
    agent_assist: bool = False
    allow_external_processing: bool = False


class ReprocessingInput(Contract):
    base_processing_generation: str
    ontology_version_id: str | None = None
    extraction_scope: ExtractionScope = Field(default_factory=ExtractionScope)
    allow_external_processing: bool = False


class ExtractionProfileInput(Contract):
    name: str = Field(min_length=1, max_length=200)
    ontology_version_id: str
    extraction_scope: ExtractionScope = Field(default_factory=ExtractionScope)


class OperationOutput(Contract):
    id: str
    job_id: str | None = None
    document_id: str | None = None
    release_id: str | None = None
    state: str


class NativeEstimates(Contract):
    characters: int
    utf8_bytes: int
    max_model_calls: int


class ReprocessingPlanOutput(Contract):
    id: str
    document_id: str
    state: str
    base_processing_generation: str
    ontology_version_id: str | None
    extraction_mode: str
    extraction_scope: ExtractionScope
    scope_diff: dict[str, Any]
    conflicts: list[dict[str, Any]]
    estimates: NativeEstimates
    expires_at: str
    parse_generation: str
    processing_generation: str


class ReleaseOperationOutput(Contract):
    id: str
    release_id: str
    state: str
    revision: int
    attempt: int
    parent_operation_id: str | None = None
    cancel_requested: bool = False
    resumed_by: str | None = None
    release_state: str | None = None
    error: dict[str, Any] | None = None


class InventoryOutput(Contract):
    items: list[dict[str, Any]]
    next_cursor: str | None = None
    complete: bool
    snapshot_id: str | None = None
    consistency: str = "snapshot"


class ExtractionProfileOutput(Contract):
    id: str
    name: str
    ontology_version_id: str
    extraction_scope: ExtractionScope
    digest: str


class ExtractionProfilesOutput(Contract):
    items: list[ExtractionProfileOutput]


class GraphNodeOutput(Contract):
    node_type: str = "entity"
    id: str
    label: str
    kind: str
    state: str


class GraphEdgeOutput(Contract):
    document_ids: list[str] = Field(default_factory=list)
    id: str
    source: str
    target: str
    label: str
    evidence_refs: list[str]
    state: str


class GraphDocumentContextOutput(Contract):
    id: str
    name: str
    ontology_version_id: str | None = None
    extraction_state: str
    extraction_mode: str = "open"
    integration_state: str | None = None
    external_processing_allowed: bool = False


class GraphViewOutput(Contract):
    document_context: GraphDocumentContextOutput | None = None
    graph_scope: str = "draft"
    release_id: str | None = None
    review: bool = False
    empty_reason: str | None = None
    nodes: list[GraphNodeOutput]
    edges: list[GraphEdgeOutput]
    assertions: list[AssertionRecord]
    next_cursor: str | None = None
    complete: bool
    snapshot_id: str | None = None
    consistency: str = "revision"
    truncation_reason: str | None = None
    revision: int
    state: str


class PromotionOutput(Contract):
    document_id: str
    state: str
    revision: int
    approval: str


class CandidateInspectionOutput(Contract):
    id: str
    state: str
    complete: bool
    extraction_mode: str
    discovered_vocabulary: list[dict[str, Any]] = Field(default_factory=list)
    extraction_scope: ExtractionScope
    mentions: list[Mention]
    total_mentions: int
    offset: int
    next_offset: int | None
    accepted_windows: int
    failed_windows: int


def create_app(
    settings: Settings | None = None,
    *,
    identity_provider: IdentityProvider | None = None,
    service: WorkbenchService | None = None,
):
    settings = settings or Settings.from_env()
    if settings.mode not in ["local", "shared"]:
        raise InputValidationError("Mode must be local or shared")
    if settings.mode == "shared" and identity_provider is None:
        raise SecurityPolicyError("Shared mode requires an injected trusted identity provider")
    service = service or WorkbenchService(settings)

    @asynccontextmanager
    async def lifespan(app):
        stop = asyncio.Event()

        async def worker(pump):
            while not stop.is_set():
                await asyncio.to_thread(pump)
                try:
                    await asyncio.wait_for(stop.wait(), timeout=0.5)
                except TimeoutError:
                    pass

        tasks = (
            [
                asyncio.create_task(worker(pump))
                for pump in (service.run_pending, service.run_release_pending)
            ]
            if settings.orchestrator == "local"
            else []
        )
        tasks.append(asyncio.create_task(worker(service.run_memory_purge_pending)))
        if settings.orchestrator == "temporal":

            async def dispatch():
                while not stop.is_set():
                    try:
                        await service.run_dispatch_pending()
                    except DocumentSDKError:
                        # Durable dispatch remains pending; API acceptance is not execution.
                        pass
                    try:
                        await asyncio.wait_for(stop.wait(), timeout=1)
                    except TimeoutError:
                        pass

            tasks.append(asyncio.create_task(dispatch()))
        yield
        stop.set()
        await asyncio.gather(*tasks)

    app = FastAPI(
        title="Knowledge Docs SDK Workbench",
        version="0.1.0",
        lifespan=lifespan,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
    )
    app.state.service = service

    @app.exception_handler(DocumentSDKError)
    async def sdk_error(request, exc):
        status = (
            403
            if isinstance(exc, SecurityPolicyError)
            else 409
            if isinstance(exc, ConflictError)
            else 503
            if isinstance(exc, CapabilityUnavailableError)
            else 422
        )
        return JSONResponse(status_code=status, content={"error": exc.as_dict()})

    @app.middleware("http")
    async def boundary(request: Request, call_next):
        if settings.mode == "local":
            local = {"localhost", "127.0.0.1", "::1"}
            origin = request.headers.get("origin")
            if (
                request.url.hostname not in local
                or not request.client
                or request.client.host not in local
                or (origin and urlsplit(origin).hostname not in local)
            ):
                return JSONResponse(
                    status_code=403,
                    content={
                        "error": {
                            "code": "policy_denied",
                            "message": "Local mode accepts only trusted loopback requests and origins",
                        }
                    },
                )
        length = request.headers.get("content-length")
        if length and (not length.isdigit() or int(length) > settings.max_request_bytes):
            return JSONResponse(
                status_code=413,
                content={
                    "error": {"code": "resource_limit", "message": "Request exceeds byte budget"}
                },
            )
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    app.add_middleware(RequestByteLimit, max_bytes=settings.max_request_bytes)

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "code": "resource_limit" if exc.status_code == 413 else "http_error",
                    "message": str(exc.detail),
                }
            },
        )

    @app.exception_handler(RequestValidationError)
    async def request_error(request, exc):
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "invalid_input",
                    "message": "Request does not match the typed API contract",
                    "fields": [".".join(map(str, e["loc"])) for e in exc.errors()],
                }
            },
        )

    async def principal(request: Request):
        if identity_provider:
            return await identity_provider.authenticate(request)
        return Principal(
            tenant_id="local", actor_id="local-operator", roles=["viewer", "curator", "operator"]
        )

    Identity = Annotated[Principal, Depends(principal)]

    @app.get("/api/status")
    def status(actor: Identity):
        return service.status(actor)

    @app.get("/api/capabilities")
    def capabilities(actor: Identity):
        return service.capabilities(actor)

    @app.post("/api/context/assemble", response_model=ContextBundle)
    async def assemble_context(body: ContextRequest, actor: Identity):
        return await service.assemble_context(body, actor)

    @app.post("/api/assertions/assess", response_model=VerificationBatch)
    async def assess_assertions(body: VerificationRequest, actor: Identity):
        return await service.assess_assertions(body, actor)

    @app.post("/api/resolutions", response_model=ManagedKnowledgeRecord)
    def propose_resolution(body: ResolutionProposalRequest, actor: Identity):
        return service.propose_resolution(body, actor)

    @app.get("/api/resolutions/{id}", response_model=ManagedKnowledgeRecord)
    def inspect_resolution(id: str, actor: Identity):
        return service.resolution(id, actor)

    @app.post("/api/resolutions/{id}/review", response_model=ManagedKnowledgeRecord)
    def review_resolution(id: str, body: ResolutionReviewRequest, actor: Identity):
        return service.review_resolution(id, body, actor)

    @app.get("/api/resolutions/{id}/history", response_model=ManagedKnowledgeHistory)
    def resolution_history(id: str, actor: Identity, limit: int = Query(default=200, ge=1, le=200)):
        return service.resolution_history(id, actor, limit=limit)

    @app.post("/api/conflicts/detect", response_model=ConflictDetectionResult)
    def detect_conflicts(body: ConflictDetectionRequest, actor: Identity):
        return service.detect_conflicts(body, actor)

    @app.get("/api/conflicts/{id}", response_model=ManagedKnowledgeRecord)
    def inspect_conflict(id: str, actor: Identity):
        return service.inspect_conflict(id, actor)

    @app.post("/api/knowledge/rules", response_model=ManagedKnowledgeRecord)
    def propose_rule(body: RuleProposalRequest, actor: Identity):
        return service.propose_rule(body, actor)

    @app.get("/api/knowledge/rules/{id}", response_model=ManagedKnowledgeRecord)
    def inspect_rule(id: str, actor: Identity):
        return service.inspect_rule(id, actor)

    @app.post("/api/knowledge/rules/{id}/regressions")
    def record_rule_regression(id: str, body: RuleRegressionRequest, actor: Identity):
        return service.record_rule_regression(id, body, actor)

    @app.post("/api/knowledge/rules/{id}/review", response_model=ManagedKnowledgeRecord)
    def review_rule(id: str, body: RuleReviewRequest, actor: Identity):
        return service.review_rule(id, body, actor)

    @app.post("/api/knowledge/migrations/preview")
    def preview_knowledge_migration(body: MigrationPreviewRequest, actor: Identity):
        return service.preview_knowledge_migration(body, actor)

    @app.post("/api/wiki/compile", response_model=WikiPageVersion)
    def compile_wiki(body: WikiCompileRequest, actor: Identity):
        return service.compile_wiki(body, actor)

    @app.get("/api/wiki/{id}", response_model=WikiPageVersion)
    def wiki_page(id: str, actor: Identity):
        return service.wiki_page(id, actor)

    @app.post("/api/wiki/{id}/publish", response_model=WikiPageVersion)
    def publish_wiki(id: str, actor: Identity):
        return service.publish_wiki(id, actor)

    @app.get("/api/wiki/{id}/diff")
    def compare_wiki(id: str, base_id: str, actor: Identity):
        return service.compare_wiki(id, base_id, actor)

    @app.post("/api/memory/preview", response_model=MemoryPreview)
    def preview_memory(body: MemorySaveRequest, actor: Identity):
        return service.preview_memory(body, actor)

    @app.post("/api/memory", response_model=MemoryRecord)
    def save_memory(body: MemorySaveRequest, actor: Identity):
        return service.save_memory(body, actor)

    @app.post("/api/memory/search", response_model=MemoryResults)
    def search_memory(body: MemorySearchRequest, actor: Identity):
        return service.search_memory(body, actor)

    @app.put("/api/memory/{id}", response_model=MemoryRecord)
    def update_memory(id: str, body: MemorySaveRequest, actor: Identity):
        return service.update_memory(id, body, actor)

    @app.get("/api/memory/{id}/history", response_model=MemoryResults)
    def memory_history(id: str, actor: Identity):
        return service.memory_history(id, actor)

    @app.delete("/api/memory/{id}", response_model=MemoryDeletion)
    def delete_memory(id: str, actor: Identity):
        return service.delete_memory(id, actor)

    @app.get("/api/memory/{id}/purge", response_model=MemoryDeletion)
    def memory_purge_status(id: str, actor: Identity):
        return service.memory_purge_status(id, actor)

    @app.get("/api/documents", response_model=InventoryOutput)
    def documents(
        actor: Identity, cursor: str | None = None, limit: Annotated[int, Query(ge=1, le=200)] = 100
    ):
        return service.documents_page(actor, cursor=cursor, limit=limit)

    @app.post("/api/documents", status_code=202)
    async def upload(
        actor: Identity,
        files: Annotated[list[UploadFile], File()],
        ontology_version_id: Annotated[str | None, Form()] = None,
        class_uris: Annotated[list[str] | None, Form(max_length=2000)] = None,
        allow_external_processing: Annotated[bool, Form()] = False,
        strategy: Annotated[str, Form()] = "hybrid",
        parser: Annotated[str, Form()] = "auto",
        agent_assist: Annotated[bool, Form()] = False,
        parse_options: Annotated[str | None, Form(max_length=4000)] = None,
    ):
        payloads = []
        requirements = None
        if parse_options:
            from ..contracts import ParseOptions

            try:
                requirements = ParseOptions.model_validate_json(parse_options).model_dump()
            except ValidationError as exc:
                raise InputValidationError(
                    "Parse options violate the public processing contract"
                ) from exc
        try:
            for file in files:
                content = await file.read(settings.max_upload_bytes + 1)
                media = file.content_type or "application/octet-stream"
                if file.filename and file.filename.endswith(".md"):
                    media = "text/markdown"
                payloads.append((file.filename or "source", media, content))
            jobs = await asyncio.to_thread(
                service.submit_files,
                payloads,
                actor,
                ontology_version_id=ontology_version_id,
                extraction_scope={"class_uris": class_uris},
                allow_external_processing=allow_external_processing,
                strategy=strategy,
                parser=parser,
                agent_assist=agent_assist,
                parse_requirements=requirements,
            )
            return {"jobs": jobs}
        finally:
            for file in files:
                await file.close()

    def job_view(row, actor):
        payload = row["payload"]
        if payload["principal"]["actor_id"] != actor.actor_id:
            actor.require_role("operator")
        return {
            k: v
            for k, v in payload.items()
            if k
            in [
                "id",
                "state",
                "stage",
                "name",
                "document_id",
                "progress",
                "error",
                "created_at",
                "ontology_version_id",
                "extraction_scope",
            ]
        }

    @app.get("/api/jobs")
    def jobs(actor: Identity):
        actor.require_role("curator", "operator")
        return {
            "items": [
                job_view(r, actor) for r in service.ledger.list("job", tenant=actor.tenant_id)
            ]
        }

    @app.get("/api/jobs/{id}")
    def job(id: str, actor: Identity):
        return job_view(service._get("job", id, actor), actor)

    @app.post("/api/jobs/{id}/retry", status_code=202)
    def retry_job(id: str, actor: Identity):
        return service.retry_job(id, actor)

    @app.get("/api/documents/{id}", response_model=DocumentDetailOutput)
    def document(id: str, actor: Identity):
        return service.document(id, actor)

    @app.get("/api/documents/{id}/structure", response_model=StructureInspection)
    def document_structure(id: str, actor: Identity):
        return service.inspect_structure(id, actor)

    @app.post("/api/documents/{id}/mentions/preview", response_model=OntologyMentionResult)
    def document_mentions(id: str, body: MentionPreviewInput, actor: Identity):
        return service.preview_ontology_mentions(id, body.model_dump(), actor)

    @app.post("/api/documents/{id}/reprocessing/preview", response_model=ReprocessingPlanOutput)
    def preview_reprocessing(id: str, body: ReprocessingInput, actor: Identity):
        request = ReprocessingRequest(document_id=id, **body.model_dump())
        return service.preview_reprocessing(request, actor)

    @app.post(
        "/api/documents/{id}/reprocessing/{plan_id}/submit",
        status_code=202,
        response_model=OperationOutput,
    )
    def submit_reprocessing(id: str, plan_id: str, actor: Identity):
        plan = service._get("reprocessing_plan", plan_id, actor)["payload"]
        if plan["document_id"] != id:
            raise InputValidationError("Reprocessing plan belongs to another document")
        return service.submit_reprocessing(plan_id, actor)

    @app.get("/api/documents/{id}/candidates", response_model=CandidateInspectionOutput)
    def candidate_inspection(
        id: str,
        actor: Identity,
        offset: int = Query(default=0, ge=0),
        limit: int = Query(default=50, ge=1, le=100),
    ):
        candidate = service.candidate_details(id, actor)
        end = min(offset + limit, len(candidate.mentions))
        return dict(
            id=candidate.id,
            state=candidate.state,
            complete=candidate.complete,
            extraction_mode=candidate.extraction_mode,
            discovered_vocabulary=[term.model_dump() for term in candidate.discovered_vocabulary],
            extraction_scope=candidate.extraction_scope,
            mentions=candidate.mentions[offset:end],
            total_mentions=len(candidate.mentions),
            offset=offset,
            next_offset=end if end < len(candidate.mentions) else None,
            accepted_windows=sum(w.state == "accepted" for w in candidate.window_manifest),
            failed_windows=sum(w.state == "failed" for w in candidate.window_manifest),
        )

    @app.get("/api/documents/{id}/reprocessing/graph", response_model=GraphViewOutput)
    def reprocessing_graph(id: str, actor: Identity, cursor: str | None = None):
        service._require_authoring(actor)
        service.authorization.require_document(actor, id)
        metadata = service._get("document", id, actor)["payload"]
        if not metadata.get("integration_draft_graph"):
            raise InputValidationError("Document has no isolated reprocessing graph")
        return service.graph_view(
            actor,
            review=True,
            graph=service._graph(metadata["integration_draft_graph"]),
            document_ids=[id],
            cursor=cursor,
        )

    @app.post("/api/documents/{id}/reprocessing/promote", response_model=PromotionOutput)
    def promote_reprocessing(id: str, body: PublishInput, actor: Identity):
        if body.expected_revision is None:
            raise InputValidationError("Promotion requires the inspected document revision")
        return service.promote_reprocessing(id, actor, expected_revision=body.expected_revision)

    @app.get("/api/extraction-profiles", response_model=ExtractionProfilesOutput)
    def extraction_profiles(ontology_version_id: str, actor: Identity):
        return {"items": service.extraction_profiles(ontology_version_id, actor)}

    @app.post("/api/extraction-profiles", response_model=ExtractionProfileOutput)
    def save_extraction_profile(body: ExtractionProfileInput, actor: Identity):
        return service.save_extraction_profile(body.model_dump(), actor)

    @app.post("/api/documents/{id}/chunks/preview", response_model=ChunkPreviewOutput)
    async def chunk_preview(id: str, body: ChunkPreviewInput, actor: Identity):
        return await service.preview_chunks(
            id, body.options, actor, allow_external_processing=body.allow_external_processing
        )

    @app.post("/api/documents/{id}/chunks/{preview_id}/activate")
    def activate_chunks(id: str, preview_id: str, actor: Identity):
        return service.activate_chunks(id, preview_id, actor)

    @app.post("/api/documents/{id}/recommend")
    async def recommend(id: str, body: RecommendationInput, actor: Identity):
        return await service.recommend_chunks(id, actor, **body.model_dump())

    @app.get("/api/documents/{id}/source")
    def source(id: str, actor: Identity):
        payload = service.source(id, actor)
        media = service._get("document", id, actor)["payload"]["media_type"]
        return Response(
            payload,
            media_type=media if media in ["application/pdf", "text/plain"] else "text/plain",
            headers={
                "Content-Security-Policy": "sandbox; default-src 'none'",
                "Content-Disposition": "inline",
            },
        )

    @app.get("/api/ontologies")
    def ontologies(actor: Identity):
        actor.require_role("curator", "operator")
        return {
            "items": [
                {**r["payload"], "id": r["id"], "term_count": len(r["payload"]["terms"])}
                for r in service.ledger.list("ontology", tenant=actor.tenant_id)
            ]
        }

    @app.post("/api/ontologies")
    def ontology(body: OntologyInput, actor: Identity):
        service._require_authoring(actor)
        raise OntologyUploadRequiredError(
            "Upload an ontology file using /api/ontologies/upload; inline editing is disabled.",
            stage="ontology",
        )

    @app.post(
        "/api/ontologies/upload",
        form_limits={"max_part_size": 8 * 1024 * 1024, "max_files": 1, "max_fields": 6},
    )
    async def upload_ontology(
        actor: Identity,
        file: Annotated[UploadFile, File()],
        name: Annotated[str | None, Form(max_length=500)] = None,
        syntax: Annotated[str | None, Form(max_length=40)] = None,
        ontology_id: Annotated[str | None, Form(max_length=2000)] = None,
        base_version: Annotated[str | None, Form(max_length=2000)] = None,
        dependencies: Annotated[str | None, Form(max_length=8 * 1024 * 1024)] = None,
    ):
        service._require_authoring(actor)
        limit = min(settings.max_upload_bytes, 8 * 1024 * 1024)
        payload = await file.read(limit + 1)
        if len(payload) > limit:
            raise ResourceLimitError("Ontology file exceeds byte budget", stage="ontology")
        supplied = None
        if dependencies:
            try:
                supplied = json.loads(dependencies)
            except (ValueError, RecursionError) as exc:
                raise InputValidationError(
                    "Dependencies must be a JSON object", stage="ontology"
                ) from exc
            if not isinstance(supplied, dict):
                raise InputValidationError(
                    "Dependencies must map IRIs to local Turtle text", stage="ontology"
                )
        return await asyncio.to_thread(
            service.upload_ontology,
            file.filename,
            payload,
            actor,
            name=name,
            syntax=syntax,
            ontology_id=ontology_id,
            base_version=base_version,
            dependencies=supplied,
        )

    @app.post("/api/ontologies/validate")
    def validate(body: ValidationInput, actor: Identity):
        actor.require_role("curator", "operator")
        return service.validate_rdf(**body.model_dump(), principal=actor).model_dump()

    @app.post("/api/shapes")
    def register_shapes(body: OntologyInput, actor: Identity):
        return service.register_shapes(body.model_dump(), actor)

    @app.get("/api/shapes")
    def shapes(actor: Identity):
        actor.require_role("curator", "operator")
        return {
            "items": [
                r["payload"]
                for r in service.ledger.list("validation_shapes", tenant=actor.tenant_id)
            ]
        }

    @app.get("/api/ontologies/{id:path}/versions")
    def ontology_versions(id: str, actor: Identity):
        return service.ontology_versions(id, actor)

    @app.get("/api/ontologies/{id:path}")
    def get_ontology(id: str, actor: Identity):
        actor.require_role("curator", "operator")
        return service._get("ontology", id, actor)["payload"]

    @app.get("/api/ontology-versions/{id}")
    def ontology_version(id: str, actor: Identity):
        return service.ontology_version(id, actor)

    @app.get("/api/ontology-versions/{id}/source")
    def ontology_source(id: str, actor: Identity):
        return Response(
            service.ontology_source(id, actor),
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": 'attachment; filename="ontology-source"',
                "Content-Security-Policy": "sandbox; default-src 'none'",
            },
        )

    @app.get("/api/ontology-versions/{id}/compare")
    def compare_ontology_versions(id: str, base_version: str, actor: Identity):
        return service.compare_ontology_versions(id, base_version, actor)

    @app.get("/api/ontology-versions/{id}/classes", response_model=OntologyClassesOutput)
    def ontology_classes(
        id: str,
        actor: Identity,
        query: Annotated[str, Query(max_length=2000)] = "",
        offset: Annotated[int, Query(ge=0, le=1000000)] = 0,
        limit: Annotated[int, Query(ge=1, le=200)] = 100,
    ):
        return service.ontology_classes(id, actor, query=query, offset=offset, limit=limit)

    @app.get("/api/changesets")
    def changesets(actor: Identity):
        actor.require_role("curator", "operator")
        return {
            "items": [
                r["payload"] for r in service.ledger.list("changeset", tenant=actor.tenant_id)
            ]
        }

    @app.post("/api/changesets")
    def create_change(body: ChangeInput, actor: Identity):
        return service.create_changeset(body.model_dump(exclude_none=True), actor)

    @app.post("/api/changesets/propose")
    async def propose(body: ProposalInput, actor: Identity):
        return await service.propose(body.model_dump(), actor)

    @app.post("/api/changesets/{id}/preview")
    def preview(id: str, actor: Identity):
        return service.preview_changeset(id, actor)

    @app.post("/api/changesets/{id}/validate")
    def validate_change(id: str, actor: Identity):
        return service.validate_changeset(id, actor)

    @app.post("/api/changesets/{id}/apply")
    def apply(id: str, actor: Identity):
        return service.apply_changeset(id, actor)

    @app.get("/api/graph", response_model=GraphViewOutput)
    def graph(
        actor: Identity,
        limit: int = 100,
        review: bool = False,
        document_id: Annotated[str | None, Query(max_length=256)] = None,
        cursor: Annotated[str | None, Query(max_length=8000)] = None,
    ):
        return service.graph_view(
            actor,
            limit=min(max(limit, 1), 200),
            review=review,
            document_id=document_id,
            cursor=cursor,
        )

    @app.post("/api/search")
    async def search(body: SearchInput, actor: Identity):
        return await service.search(body.model_dump(), actor)

    @app.get("/api/lineage")
    def lineage(id: str, actor: Identity):
        actor.require_role("operator")
        return service.ledger.trace(id, tenant=actor.tenant_id)

    @app.get("/api/releases", response_model=InventoryOutput)
    def releases(
        actor: Identity, cursor: str | None = None, limit: Annotated[int, Query(ge=1, le=200)] = 100
    ):
        actor.require_role("curator", "operator")
        page = service.ledger.scan_records(
            "release", tenant=actor.tenant_id, cursor=cursor, limit=limit
        )
        return {
            "items": [
                {k: v for k, v in r["payload"].items() if k not in ["documents", "graph_backup"]}
                for r in page.items
            ],
            "next_cursor": page.next_cursor,
            "complete": page.complete,
            "snapshot_id": page.snapshot_id,
            "consistency": page.consistency,
        }

    @app.post("/api/release-operations", status_code=202, response_model=ReleaseOperationOutput)
    def submit_release_operation(body: ReleaseInput, actor: Identity):
        return service.release_operations.submit_release(body.model_dump(), actor)

    @app.get("/api/release-operations/{id}", response_model=ReleaseOperationOutput)
    def release_operation(id: str, actor: Identity):
        return service.release_operations.status(id, actor)

    @app.post(
        "/api/release-operations/{id}/resume",
        status_code=202,
        response_model=ReleaseOperationOutput,
    )
    def resume_operation(id: str, actor: Identity, body: PublishInput | None = None):
        return service.release_operations.resume(
            id, actor, expected_revision=body.expected_revision if body else None
        )

    @app.post("/api/release-operations/{id}/cancel", response_model=ReleaseOperationOutput)
    def cancel_operation(id: str, actor: Identity, body: PublishInput | None = None):
        return service.release_operations.cancel(
            id, actor, expected_revision=body.expected_revision if body else None
        )

    @app.post("/api/releases")
    def release(body: ReleaseInput, actor: Identity):
        return service.create_release(body.model_dump(), actor)

    @app.post("/api/releases/{id}/resume")
    def resume(id: str, actor: Identity):
        return service.resume_release(id, actor)

    @app.post("/api/releases/{id}/publish")
    def publish(id: str, actor: Identity, body: PublishInput | None = None):
        return service.publish_release(
            id, actor, expected_revision=body.expected_revision if body else None
        )

    @app.post("/api/releases/{id}/rollback")
    def rollback(id: str, actor: Identity, body: PublishInput | None = None):
        return service.publish_release(
            id, actor, rollback=True, expected_revision=body.expected_revision if body else None
        )

    return app
