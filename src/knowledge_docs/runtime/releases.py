"""Renewable, monotonic release phases shared by local and Temporal execution."""

import json
import uuid

from ..errors import ConflictError, SecurityPolicyError, ValidationFailure
from ..identity import identifier
from .artifacts import ArtifactRef
from .claims import ClaimHeartbeat
from .stages import ResourceClass, StageName

PHASES: tuple[StageName, ...] = (
    "release_seal",
    "release_validate",
    "release_embed",
    "release_project",
    "release_accept",
)
RESOURCES: dict[StageName, ResourceClass] = dict(
    zip(PHASES, ("graph", "validation", "model", "index", "native"), strict=True)
)


class ReleaseBusyError(ConflictError):
    code = "operation_busy"
    retryable = True


class ReleaseBuilder:
    def __init__(self, runtime):
        self.runtime = runtime

    def checkpoint(self, base, changes, principal):
        value = {**base["payload"], **changes}
        if base["payload"]["state"] in ("ready", "published", "aborted"):
            raise ConflictError("Immutable or terminal release cannot be rebuilt")
        return self.runtime._save(
            "release", base["id"], value, principal, expected_revision=base["revision"]
        )

    def _authorize(self, principal, release):
        runtime = self.runtime
        if runtime.host_policy and hasattr(runtime.host_policy, "resolve_principal"):
            current = runtime.host_policy.resolve_principal(principal)
            if (current.tenant_id, current.actor_id) != (principal.tenant_id, principal.actor_id):
                raise SecurityPolicyError("Host identity refresh changed the release subject")
            principal = current
        principal.require_role("operator")
        runtime._require_authoring(principal, release["corpus_id"])
        for doc in release.get("document_ids", []):
            runtime.authorization.require_document(principal, doc)
        return principal

    def _cached(self, release, principal, stage):
        receipt = release.get("stage_receipts", {}).get(stage)
        if receipt:
            self.runtime.artifacts.get(ArtifactRef.model_validate(receipt["artifact"]))
            self._authorize(principal, release)
            self.runtime._check_execution()
            return receipt
        if release["state"] in ("ready", "published"):
            from .stages import StageReceipt

            return StageReceipt(
                tenant_id=principal.tenant_id,
                operation_id=release["id"],
                stage=stage,
                state=release["state"],
                artifact=release.get("manifest"),
                resource_class=RESOURCES[stage],
                graph=release.get("graph"),
                index=release.get("index"),
            ).model_dump(mode="json")
        return None

    def resume(self, release_id, principal):
        # Finite five-phase history. A caller can also schedule each phase on its
        # actual resource queue; no phase calls this whole coordinator.
        for stage in PHASES:
            self.run_stage(release_id, principal, stage)
        return self.runtime._get("release", release_id, principal)["payload"]

    def run_stage(self, release_id, principal, stage):
        from .stages import StageReceipt

        if stage not in PHASES:
            raise ValidationFailure("Unsupported release phase")
        runtime = self.runtime
        row = runtime._get("release", release_id, principal)
        principal = self._authorize(principal, row["payload"])
        cached = self._cached(row["payload"], principal, stage)
        if cached:
            return cached
        if row["payload"]["state"] == "aborted":
            raise ConflictError("Unsealed release was aborted; prepare a new manifest")
        expected = next(
            (item for item in PHASES if item not in row["payload"].get("stage_receipts", {})), None
        )
        if stage != expected:
            raise ConflictError("Release phases must execute in order")
        runtime._check_execution()
        claim = runtime.ledger.acquire_claim(
            "release-build:" + release_id,
            tenant=principal.tenant_id,
            kind="release.build",
            owner=uuid.uuid4().hex,
            payload={"release_id": release_id},
            lease_seconds=60,
            max_attempts=20,
        )
        if claim is None:
            raise ReleaseBusyError(
                "Release construction is already claimed or its retry budget is exhausted"
            )
        on_claim = getattr(runtime._execution, "on_claim", None)
        if on_claim:
            on_claim(claim)
        previous = getattr(runtime._execution, "claim", None)
        previous_pulse = getattr(runtime._execution, "heartbeat", None)
        previous_phase = getattr(runtime._execution, "release_phase", None)
        with ClaimHeartbeat(runtime.ledger, claim, lease_seconds=60, max_duration=7200) as pulse:
            runtime._execution.claim, runtime._execution.heartbeat = claim, pulse
            runtime._execution.release_phase = stage
            try:
                row = runtime._get("release", release_id, principal)
                release = row["payload"]
                principal = self._authorize(principal, release)
                cached = self._cached(release, principal, stage)
                if cached:
                    runtime.ledger.commit_claim(claim, records=[], release_pending=True)
                    return cached
                if stage != next(
                    item for item in PHASES if item not in release.get("stage_receipts", {})
                ):
                    raise ConflictError("Release phase order changed after admission")
                if stage == "release_seal":
                    with runtime.ledger.corpus_guard(
                        principal.tenant_id, release["corpus_id"], exclusive=True
                    ):
                        pulse.check()
                        runtime._seal_release(release, principal)
                elif stage == "release_validate":
                    runtime._validate_release(release, runtime._graph(release["graph"]), principal)
                elif stage == "release_embed":
                    runtime._embed_release(release, runtime._graph(release["graph"]), principal)
                elif stage == "release_project":
                    # An abandoned owner never shares an incomplete concrete
                    # projection index with a successor. Complete proofs replay.
                    if not release.get("projection_receipt"):
                        release = self.checkpoint(
                            row,
                            {
                                "state": "building",
                                "build_fence": claim.fence,
                                "index": identifier(
                                    "projection", principal.tenant_id, release_id, claim.fence
                                ),
                            },
                            principal,
                        )["payload"]
                    runtime._project_release(release, runtime._graph(release["graph"]), principal)
                else:
                    release = runtime._accept_release(
                        release, runtime._graph(release["graph"]), principal
                    )
                pulse.check()
                current = runtime._get("release", release_id, principal)
                if stage != "release_accept":
                    release = current["payload"]
                principal = self._authorize(principal, release)
                snapshot = {
                    key: release.get(key)
                    for key in (
                        "id",
                        "graph",
                        "graph_revision",
                        "index",
                        "next_graph",
                        "graph_backup",
                        "validation_receipt",
                        "embedding_batches",
                        "projection",
                        "manifest",
                        "projection_receipt",
                    )
                }
                artifact = runtime.artifacts.put(
                    json.dumps({"stage": stage, "outputs": snapshot}, sort_keys=True).encode(),
                    tenant_id=principal.tenant_id,
                    kind="release-stages",
                    content_type="application/json",
                )
                pulse.check()
                self._authorize(principal, release)
                following = PHASES[PHASES.index(stage) + 1] if stage != PHASES[-1] else None
                receipt = StageReceipt(
                    tenant_id=principal.tenant_id,
                    operation_id=release_id,
                    stage=stage,
                    stage_id=identifier("release-stage", principal.tenant_id, release_id, stage),
                    resource_class=RESOURCES[stage],
                    next_stage=following,
                    next_resource_class=RESOURCES[following] if following else None,
                    state="ready" if stage == "release_accept" else "complete",
                    artifact=artifact,
                    graph=release["graph"],
                    index=release["index"],
                ).model_dump(mode="json")
                updated = {
                    **release,
                    "stage_receipts": {**release.get("stage_receipts", {}), stage: receipt},
                }
                runtime.ledger.commit_claim(
                    claim,
                    records=[
                        dict(
                            kind="release",
                            id=release_id,
                            payload=updated,
                            expected_revision=current["revision"],
                        ),
                        dict(
                            kind="release_stage",
                            id=receipt["stage_id"],
                            payload=receipt,
                            expected_revision=0,
                            parents=[release_id, artifact.sha256],
                        ),
                    ],
                    terminal_state="complete" if stage == "release_accept" else None,
                    release_pending=stage != "release_accept",
                    actor=principal.actor_id,
                )
                return receipt
            except Exception as exc:
                try:
                    pulse.check()
                    current = runtime._get("release", release_id, principal)
                    if current["payload"]["state"] not in ("ready", "published", "aborted"):
                        error = (
                            exc.as_dict()
                            if hasattr(exc, "as_dict")
                            else {
                                "code": "release_failed",
                                "message": "Release phase interrupted; resume from checkpoints",
                            }
                        )
                        self.checkpoint(current, {"state": "failed", "error": error}, principal)
                    runtime.ledger.retry(claim.id, claim.owner, claim.fence, delay=0)
                except ConflictError:
                    pass
                raise
            finally:
                runtime._execution.claim, runtime._execution.heartbeat = previous, previous_pulse
                runtime._execution.release_phase = previous_phase
