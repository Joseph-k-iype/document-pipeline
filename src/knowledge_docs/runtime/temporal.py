"""Optional Temporal orchestration. History contains references, never source text."""

import asyncio
import uuid
from datetime import timedelta

from monitoring_audit.monitor import instrument
from temporalio import activity, workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError

from .claims import WorkClaim


@workflow.defn
class DocumentWorkflow:
    @workflow.run
    async def run(self, request: dict) -> dict:
        queue = request.get("queue_prefix", "kdocs")
        retry = RetryPolicy(
            maximum_attempts=3,
            initial_interval=timedelta(seconds=1),
            maximum_interval=timedelta(seconds=10),
            non_retryable_error_types=[
                "invalid_input",
                "policy_denied",
                "evidence_integrity",
                "unsupported_format",
                "validation_failed",
            ],
        )
        if "operation" in request:
            operation = {**request["operation"], "stage": "route", "resource_class": "native"}
            # One captured operation has a finite stage chain. History stores
            # bounded receipts only; no source text, prompts or model outputs.
            allowed = {"route", "route_assist", "prepare", "extract", "integrate", "activate"}
            for _ in range(7):
                if operation["stage"] not in allowed or operation["resource_class"] not in (
                    "native",
                    "layout",
                    "model",
                    "graph",
                ):
                    raise ValueError("Runtime returned an invalid document stage continuation")
                receipt = await workflow.execute_activity(
                    "kdocs.document_stage",
                    operation,
                    task_queue=queue + "-" + operation["resource_class"],
                    start_to_close_timeout=timedelta(hours=1),
                    heartbeat_timeout=timedelta(seconds=15),
                    retry_policy=retry,
                )
                if receipt.get("next_stage") is None:
                    return receipt
                operation = {
                    **operation,
                    "stage": receipt["next_stage"],
                    "resource_class": receipt["next_resource_class"],
                }
            raise ValueError("Document workflow exceeded its finite stage bound")
        profile = await workflow.execute_activity(
            "kdocs.profile",
            request,
            task_queue=queue + "-native",
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=retry,
        )
        parsed = await workflow.execute_activity(
            "kdocs.parse",
            {**request, "profile": profile},
            task_queue=queue + ("-layout" if profile["resource_class"] == "layout" else "-native"),
            start_to_close_timeout=timedelta(minutes=3),
            heartbeat_timeout=timedelta(seconds=15),
            retry_policy=retry,
        )
        return await workflow.execute_activity(
            "kdocs.chunk",
            {**request, "parse": parsed},
            task_queue=queue + "-native",
            start_to_close_timeout=timedelta(seconds=45),
            retry_policy=retry,
        )


@workflow.defn
class ReleaseWorkflow:
    @workflow.run
    async def run(self, request: dict) -> dict:
        queue = request.get("queue_prefix", "kdocs")
        for stage, resource in [
            ("release_seal", "graph"),
            ("release_validate", "validation"),
            ("release_embed", "model"),
            ("release_project", "index"),
            ("release_accept", "native"),
        ]:
            receipt = await workflow.execute_activity(
                "kdocs.release_stage",
                {**request["operation"], "stage": stage, "resource_class": resource},
                task_queue=queue + "-" + resource,
                start_to_close_timeout=timedelta(hours=2),
                heartbeat_timeout=timedelta(seconds=15),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
        return receipt


class DocumentActivities:
    def __init__(
        self,
        ledger,
        artifacts,
        *,
        client=None,
        executor=None,
        runtime=None,
        principal_resolver=None,
        allowed_tenants=None,
    ):
        from ..api import DocumentClient
        from .sandbox import IsolatedDocumentExecutor

        self.ledger, self.artifacts = ledger, artifacts
        self.client = client or getattr(runtime, "client", None) or DocumentClient()
        self.executor = executor or IsolatedDocumentExecutor()
        self.runtime = runtime
        self.monitor = getattr(runtime, "monitor", None)
        self.principal_resolver = principal_resolver
        self.allowed_tenants = frozenset(allowed_tenants) if allowed_tenants is not None else None
        if runtime is not None and runtime.settings.mode == "shared" and principal_resolver is None:
            raise ValueError("Shared Temporal workers require a server-owned principal resolver")

    @activity.defn(name="kdocs.profile")
    @instrument("worker.profile", component="worker", context_arg="request")
    async def profile(self, request: dict) -> dict:
        self._require_legacy_mode()
        return await self._profile(request)

    def _require_legacy_mode(self):
        if self.runtime is not None and self.runtime.settings.mode == "shared":
            raise ApplicationError(
                "Shared workers require an authoritative captured operation",
                type="policy_denied",
                non_retryable=True,
            )

    async def _profile(self, request: dict) -> dict:
        from ..contracts import ParseOptions, ProcessingContext
        from .artifacts import ArtifactRef

        context = ProcessingContext.model_validate(request["context"])
        source = ArtifactRef.model_validate(request["source"])
        if source.key.split("/", 1)[0] != context.tenant_id:
            raise ApplicationError(
                "Source belongs to another tenant", type="policy_denied", non_retryable=True
            )
        payload = await asyncio.to_thread(self.artifacts.get, source)
        result = await asyncio.to_thread(
            self.client.profile,
            payload,
            media_type=source.content_type,
            options=ParseOptions(**request.get("parse_options", {})),
        )
        capability = next(
            (
                item
                for item in self.client.inspect_capabilities()
                if item.engine_id == result.recommended_engine and item.available
            ),
            None,
        )
        if capability is None:
            raise ApplicationError(
                "Recommended parser has no available capability manifest",
                type="capability_unavailable",
                non_retryable=True,
            )
        resource_class = capability.resource_class
        options = ParseOptions(**request.get("parse_options", {}))
        if options.strategy == "auto" and options.max_fallback_attempts:
            # Conservatively admit the full configured fallback set. A native
            # recommendation must not move a heavy fallback onto native workers.
            if any(
                item.available
                and source.content_type in item.formats
                and item.resource_class == "layout"
                for item in self.client.inspect_capabilities()
            ):
                resource_class = "layout"
        return {
            "resource_class": resource_class,
            "engine": result.recommended_engine,
            "tenant_id": context.tenant_id,
            "source_sha256": source.sha256,
        }

    @activity.defn(name="kdocs.parse")
    @instrument("worker.parse", component="worker", context_arg="request")
    async def parse(self, request: dict) -> dict:
        self._require_legacy_mode()
        from ..contracts import ParseOptions, ProcessingContext
        from ..errors import DocumentSDKError
        from ..identity import identifier
        from .artifacts import ArtifactRef

        context = ProcessingContext.model_validate(request["context"])
        source = ArtifactRef.model_validate(request["source"])
        if source.key.split("/", 1)[0] != context.tenant_id:
            raise ApplicationError(
                "Source belongs to another tenant", type="policy_denied", non_retryable=True
            )
        options = ParseOptions(**request.get("parse_options", {}))
        key = identifier(
            "parse_stage",
            request["document_id"],
            source.sha256,
            options,
            [c.model_dump() for c in self.client.inspect_capabilities()],
            context,
        )
        cached = self.ledger.get("stage", key, tenant=context.tenant_id)
        if cached:
            self.artifacts.get(ArtifactRef.model_validate(cached["payload"]["artifact"]))
            return cached["payload"]
        payload = await asyncio.to_thread(self.artifacts.get, source)
        done = asyncio.Event()

        async def heartbeat():
            while not done.is_set():
                activity.heartbeat({"stage": "parse", "source_sha256": source.sha256})
                try:
                    await asyncio.wait_for(done.wait(), timeout=5)
                except TimeoutError:
                    pass

        pulse = asyncio.create_task(heartbeat())
        import threading

        cancellation = threading.Event()
        task = asyncio.create_task(
            asyncio.to_thread(
                self.executor.process,
                payload,
                parse=options,
                context=context,
                media_type=source.content_type,
                document_id=request["document_id"],
                timeout_seconds=120,
                cancel_event=cancellation,
            )
        )
        try:
            result = await asyncio.shield(task)
        except asyncio.CancelledError:
            cancellation.set()
            try:
                await task
            except DocumentSDKError:
                pass
            raise
        except DocumentSDKError as exc:
            raise ApplicationError(
                str(exc), type=exc.code, non_retryable=not exc.retryable
            ) from exc
        finally:
            done.set()
            await pulse
        ref = self.artifacts.put(
            result.document.model_dump_json().encode(),
            tenant_id=context.tenant_id,
            kind="parse",
            content_type="application/json",
        )
        receipt = {
            "stage_id": key,
            "artifact": ref.model_dump(),
            "document_generation_id": result.document.generation_id,
        }
        return self._accept_stage(key, receipt, context, parents=[request["document_id"]])

    @activity.defn(name="kdocs.chunk")
    @instrument("worker.chunk", component="worker", context_arg="request")
    async def chunk(self, request: dict) -> dict:
        self._require_legacy_mode()
        from ..contracts import ChunkOptions, DocumentArtifact, ProcessingContext
        from ..identity import identifier
        from .artifacts import ArtifactRef

        context = ProcessingContext.model_validate(request["context"])
        options = ChunkOptions(**request.get("chunk_options", {}))
        doc = DocumentArtifact.model_validate_json(
            self.artifacts.get(ArtifactRef.model_validate(request["parse"]["artifact"]))
        )
        key = identifier("chunk_stage", doc.generation_id, options)
        cached = self.ledger.get("stage", key, tenant=context.tenant_id)
        if cached:
            self.artifacts.get(ArtifactRef.model_validate(cached["payload"]["artifact"]))
            return cached["payload"]
        chunks = await asyncio.to_thread(self.client.chunk, doc, options)
        ref = self.artifacts.put(
            chunks.model_dump_json().encode(),
            tenant_id=context.tenant_id,
            kind="chunks",
            content_type="application/json",
        )
        receipt = {
            "stage_id": key,
            "artifact": ref.model_dump(),
            "document_generation_id": doc.generation_id,
            "chunk_generation_id": chunks.generation_id,
        }
        return self._accept_stage(key, receipt, context, parents=[request["parse"]["stage_id"]])

    def _accept_stage(self, key, receipt, context, *, parents):
        from ..errors import ConflictError
        from .artifacts import ArtifactRef

        try:
            self.ledger.put(
                "stage",
                key,
                receipt,
                tenant=context.tenant_id,
                parents=parents,
                actor=context.actor_id,
                expected_revision=0,
            )
        except ConflictError:
            pass
        winner = self.ledger.get("stage", key, tenant=context.tenant_id)
        if winner is None:
            raise ApplicationError("No accepted stage result", type="operation_busy")
        self.artifacts.get(ArtifactRef.model_validate(winner["payload"]["artifact"]))
        return winner["payload"]

    def _stage_request(self, request):
        from .stages import StageRequest

        value = StageRequest.model_validate(
            {key: value for key, value in request.items() if key != "_telemetry_trace"}
        )
        if self.runtime is None:
            raise ApplicationError(
                "Runtime stage requires an injected DocumentRuntime",
                type="capability_unavailable",
                non_retryable=True,
            )
        if self.allowed_tenants is not None and value.tenant_id not in self.allowed_tenants:
            raise ApplicationError(
                "Tenant is outside this worker partition", type="policy_denied", non_retryable=True
            )
        return value

    @staticmethod
    def _require_resource_queue(request):
        if not activity.info().task_queue.endswith("-" + request.resource_class):
            raise ApplicationError(
                "Activity resource queue does not match the requested stage class",
                type="invalid_input",
                non_retryable=True,
            )

    async def _principal(self, request):
        from .security import Principal

        if self.principal_resolver:
            principal = await asyncio.to_thread(
                self.principal_resolver, request.tenant_id, request.actor_id
            )
        else:
            job = self.ledger.get("job", request.operation_id, tenant=request.tenant_id)
            if not job:
                raise ApplicationError(
                    "Operation is unavailable", type="invalid_input", non_retryable=True
                )
            principal = job["payload"]["principal"]
        principal = Principal.model_validate(principal)
        if principal.tenant_id != request.tenant_id or (
            request.actor_id and principal.actor_id != request.actor_id
        ):
            raise ApplicationError(
                "Principal does not match the operation partition",
                type="policy_denied",
                non_retryable=True,
            )
        return principal

    @activity.defn(name="kdocs.runtime_route")
    @instrument("worker.runtime_route", component="worker", context_arg="request")
    async def runtime_route(self, request: dict) -> dict:
        value = self._stage_request(request)
        if value.stage != "process":
            raise ApplicationError(
                "Document workflow requires a process operation",
                type="invalid_input",
                non_retryable=True,
            )
        principal = await self._principal(value)
        row = self.ledger.get("job", value.operation_id, tenant=value.tenant_id)
        if not row:
            raise ApplicationError(
                "Operation is unavailable", type="invalid_input", non_retryable=True
            )
        self.runtime.authorization.require_document(principal, row["payload"]["document_id"])
        if row["payload"]["state"] == "complete":
            return {"resource_class": "native"}
        return await self._profile(
            {
                "context": row["payload"]["context"],
                "source": row["payload"]["source"],
                "parse_options": row["payload"].get("parse_options", {}),
            }
        )

    async def _await_operation(self, task, request, cancel):
        done = asyncio.Event()

        async def pulse():
            while not done.is_set():
                activity.heartbeat({"stage": request.stage, "operation_id": request.operation_id})
                try:
                    await asyncio.wait_for(done.wait(), 5)
                except TimeoutError:
                    pass

        heartbeat = asyncio.create_task(pulse())

        async def quarantine():
            await asyncio.to_thread(cancel)
            # Custom providers may ignore cancellation. Bound the wait while
            # retaining the fenced background task until its result is consumed.
            try:
                await asyncio.wait_for(asyncio.shield(task), 5)
            except (Exception, asyncio.CancelledError):
                if not task.done():
                    task.add_done_callback(
                        lambda result: result.exception() if not result.cancelled() else None
                    )

        try:
            completed, _ = await asyncio.wait(
                {task, heartbeat}, return_when=asyncio.FIRST_COMPLETED
            )
            if heartbeat in completed:
                await heartbeat
                raise ApplicationError(
                    "Activity heartbeat ended unexpectedly", type="heartbeat_lost"
                )
            return await task
        except asyncio.CancelledError:
            await quarantine()
            raise
        except Exception:
            await quarantine()
            raise
        finally:
            done.set()
            await asyncio.gather(heartbeat, return_exceptions=True)

    def _cancel_claim(self, claim, request):
        from ..errors import ConflictError

        if request.stage == "release":
            try:
                # Cancel this attempt's acceptance while preserving the fixed
                # release-build identity for an explicit higher-fence resume.
                self.ledger.retry(claim.id, claim.owner, claim.fence, delay=0)
            except ConflictError:
                pass
            return
        for _ in range(3):
            kind = "job" if request.stage == "process" else "release"
            row = self.ledger.get(kind, request.operation_id, tenant=request.tenant_id)
            records = []
            if row and row["payload"].get("state") not in ("complete", "ready", "published"):
                records = [
                    dict(
                        kind=kind,
                        id=request.operation_id,
                        payload={**row["payload"], "state": "cancelled"},
                        expected_revision=row["revision"],
                    )
                ]
            try:
                self.ledger.commit_claim(claim, records=records, terminal_state="cancelled")
                return
            except ConflictError:
                # Revision movement may need a fresh cancellation record; a
                # successor's fence can never be cancelled by this claim.
                continue

    def _job_receipt(self, request, principal):
        from .stages import StageReceipt

        row = self.ledger.get("job", request.operation_id, tenant=request.tenant_id)
        if not row or row["payload"]["state"] != "complete":
            raise ApplicationError(
                "Runtime job has not completed successfully",
                type="processing_failed",
                non_retryable=bool(row and row["payload"]["state"] in ("failed", "cancelled")),
            )
        document_id = row["payload"]["document_id"]
        self.runtime.authorization.require_document(principal, document_id)
        document = self.ledger.get("document", document_id, tenant=request.tenant_id)
        if not document or document["payload"].get("status") != "complete":
            raise ApplicationError(
                "Completed operation has no accepted document",
                type="evidence_integrity",
                non_retryable=True,
            )
        value = document["payload"]
        return StageReceipt(
            tenant_id=request.tenant_id,
            operation_id=request.operation_id,
            stage="process",
            state="complete",
            artifact=value["result"],
            document_id=document_id,
            document_generation_id=value["generation_id"],
        ).model_dump(mode="json")

    @activity.defn(name="kdocs.process")
    @instrument("worker.process", component="worker", context_arg="request")
    async def process(self, request: dict) -> dict:
        value = self._stage_request(request)
        if value.stage != "process":
            raise ApplicationError(
                "Unsupported document operation stage", type="invalid_input", non_retryable=True
            )
        principal = await self._principal(value)
        row = self.ledger.get("job", value.operation_id, tenant=value.tenant_id)
        if not row:
            raise ApplicationError(
                "Operation is unavailable", type="invalid_input", non_retryable=True
            )
        self.runtime.authorization.require_document(principal, row["payload"]["document_id"])
        if row["payload"]["state"] == "complete":
            return self._job_receipt(value, principal)
        owner = uuid.uuid4().hex
        claim = self.ledger.acquire_claim(
            value.operation_id,
            tenant=value.tenant_id,
            kind=self.runtime.queue_kind,
            owner=owner,
            payload={"job_id": value.operation_id},
            lease_seconds=60,
        )
        if claim is None:
            raise ApplicationError(
                "Operation is owned, terminal or exhausted", type="operation_busy"
            )
        claim_row = {
            "id": claim.id,
            "tenant": claim.tenant_id,
            "owner": owner,
            "fence": claim.fence,
            "lease_until": claim.lease_until,
        }
        task = asyncio.create_task(
            asyncio.to_thread(self.runtime._run_job, claim_row, owner, principal=principal)
        )
        await self._await_operation(task, value, lambda: self._cancel_claim(claim, value))
        return self._job_receipt(value, principal)

    @activity.defn(name="kdocs.document_stage")
    @instrument("worker.document_stage", component="worker", context_arg="request")
    async def document_stage(self, request: dict) -> dict:
        """Execute exactly one shared SDK stage under its own renewable claim."""
        import threading

        from ..errors import ConflictError, DocumentSDKError
        from .document_stages import DocumentStageRunner

        value = self._stage_request(request)
        self._require_resource_queue(value)
        if value.stage not in (
            "route",
            "route_assist",
            "prepare",
            "extract",
            "integrate",
            "activate",
        ):
            raise ApplicationError(
                "Unsupported document stage", type="invalid_input", non_retryable=True
            )
        principal = await self._principal(value)
        cancelled = threading.Event()
        captured: list[WorkClaim] = []

        def cancel():
            cancelled.set()
            if not captured:
                return
            claim = captured[0]
            row = self.ledger.get("job", value.operation_id, tenant=value.tenant_id)
            records = []
            if row and row["payload"].get("state") not in ("complete", "failed", "cancelled"):
                records = [
                    dict(
                        kind="job",
                        id=value.operation_id,
                        payload={**row["payload"], "state": "cancelled"},
                        expected_revision=row["revision"],
                    )
                ]
            try:
                self.ledger.commit_claim(claim, records=records, terminal_state="cancelled")
            except ConflictError:
                pass

        def execute():
            previous = getattr(self.runtime._execution, "on_stage_claim", None)

            def on_claim(claim):
                captured.append(claim)
                if cancelled.is_set():
                    cancel()
                    raise ConflictError("Document stage was cancelled before execution")

            self.runtime._execution.on_stage_claim = on_claim
            try:
                return (
                    DocumentStageRunner(self.runtime).run(value, principal).model_dump(mode="json")
                )
            finally:
                self.runtime._execution.on_stage_claim = previous

        task = asyncio.create_task(asyncio.to_thread(execute))
        try:
            return await self._await_operation(task, value, cancel)
        except DocumentSDKError as exc:
            raise ApplicationError(
                str(exc), type=exc.code, non_retryable=not exc.retryable
            ) from exc

    @activity.defn(name="kdocs.release_stage")
    @instrument("worker.release_stage", component="worker", context_arg="request")
    async def release_stage(self, request: dict) -> dict:
        """Execute a single seal/validation/embedding/projection/acceptance phase."""
        import threading

        from ..errors import DocumentSDKError
        from .stages import StageReceipt

        value = self._stage_request(request)
        self._require_resource_queue(value)
        if (
            value.stage
            not in (
                "release_seal",
                "release_validate",
                "release_embed",
                "release_project",
                "release_accept",
            )
            or self.principal_resolver is None
        ):
            raise ApplicationError(
                "Release phase requires live principal resolution",
                type="invalid_input",
                non_retryable=True,
            )
        principal = await self._principal(value)
        release_operation = self.ledger.get(
            "release_operation",
            value.operation_id,
            tenant=value.tenant_id,
        )
        if (
            release_operation is None
            and getattr(self.runtime.settings, "orchestrator", "local") == "temporal"
        ):
            raise ApplicationError(
                "Temporal release phases require an authoritative captured operation",
                type="policy_denied",
                non_retryable=True,
            )
        cancelled = threading.Event()
        captured: list[WorkClaim] = []

        def cancel():
            cancelled.set()
            if release_operation is not None:
                self.runtime.release_operations._cancel_stage(value)
            if captured:
                from ..errors import ConflictError

                claim = captured[0]
                try:
                    self.ledger.retry(claim.id, claim.owner, claim.fence, delay=0)
                except ConflictError:
                    pass

        def execute():
            previous = getattr(self.runtime._execution, "on_claim", None)

            def on_claim(claim):
                captured.append(claim)
                if cancelled.is_set():
                    cancel()
                    from ..errors import ConflictError

                    raise ConflictError("Release phase was cancelled before execution")

            self.runtime._execution.on_claim = on_claim
            try:
                return StageReceipt.model_validate(
                    self.runtime.release_operations.run_stage(value, principal)
                    if release_operation is not None
                    else self.runtime.run_release_stage(value, principal)
                ).model_dump(mode="json")
            finally:
                self.runtime._execution.on_claim = previous

        task = asyncio.create_task(asyncio.to_thread(execute))
        try:
            return await self._await_operation(task, value, cancel)
        except DocumentSDKError as exc:
            raise ApplicationError(
                str(exc), type=exc.code, non_retryable=not exc.retryable
            ) from exc

    @activity.defn(name="kdocs.release")
    @instrument("worker.release", component="worker", context_arg="request")
    async def release(self, request: dict) -> dict:
        import threading

        from .stages import StageReceipt

        value = self._stage_request(request)
        if value.stage != "release" or self.principal_resolver is None:
            raise ApplicationError(
                "Release activity requires a release operation and server principal resolver",
                type="invalid_input",
                non_retryable=True,
            )
        principal = await self._principal(value)
        cancelled = threading.Event()
        captured = []

        def on_claim(claim):
            captured.append(claim)
            if cancelled.is_set():
                self._cancel_claim(claim, value)
                from ..errors import ConflictError

                raise ConflictError("Release activity was cancelled before construction")

        def cancel():
            cancelled.set()
            if captured:
                self._cancel_claim(captured[0], value)

        def resume():
            previous = getattr(self.runtime._execution, "on_claim", None)
            self.runtime._execution.on_claim = on_claim
            try:
                return self.runtime.resume_release(value.operation_id, principal)
            finally:
                self.runtime._execution.on_claim = previous

        task = asyncio.create_task(asyncio.to_thread(resume))
        result = await self._await_operation(task, value, cancel)
        return StageReceipt(
            tenant_id=value.tenant_id,
            operation_id=value.operation_id,
            stage="release",
            state=result["state"],
            artifact=result.get("manifest"),
            graph=result.get("graph"),
            index=result.get("index"),
        ).model_dump(mode="json")


async def serve_workers(
    client,
    activities: DocumentActivities,
    *,
    queue_prefix="kdocs",
    native_concurrency=8,
    layout_concurrency=2,
    index_concurrency=2,
    model_concurrency=4,
    graph_concurrency=2,
    validation_concurrency=2,
):
    """One bounded resource queue per worker; deploy per tenant fairness partition."""
    from temporalio.worker import Worker

    if (
        min(
            native_concurrency,
            layout_concurrency,
            index_concurrency,
            model_concurrency,
            graph_concurrency,
            validation_concurrency,
        )
        < 1
    ):
        raise ValueError("Worker concurrency must be positive")
    async with (
        Worker(client, task_queue=queue_prefix, workflows=[DocumentWorkflow, ReleaseWorkflow]),
        Worker(
            client,
            task_queue=queue_prefix + "-native",
            activities=[
                activities.profile,
                activities.parse,
                activities.chunk,
                activities.runtime_route,
                activities.process,
                activities.document_stage,
                activities.release_stage,
            ],
            max_concurrent_activities=native_concurrency,
        ),
        Worker(
            client,
            task_queue=queue_prefix + "-layout",
            activities=[activities.parse, activities.process, activities.document_stage],
            max_concurrent_activities=layout_concurrency,
        ),
        Worker(
            client,
            task_queue=queue_prefix + "-index",
            activities=[activities.release, activities.release_stage],
            max_concurrent_activities=index_concurrency,
        ),
        Worker(
            client,
            task_queue=queue_prefix + "-model",
            activities=[activities.document_stage, activities.release_stage],
            max_concurrent_activities=model_concurrency,
        ),
        Worker(
            client,
            task_queue=queue_prefix + "-graph",
            activities=[activities.document_stage, activities.release_stage],
            max_concurrent_activities=graph_concurrency,
        ),
        Worker(
            client,
            task_queue=queue_prefix + "-validation",
            activities=[activities.release_stage],
            max_concurrent_activities=validation_concurrency,
        ),
    ):
        await asyncio.Future()
