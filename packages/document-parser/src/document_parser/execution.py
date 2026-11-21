"""Receipts for actual supervised process boundaries, excluding preflight rejection."""

from datetime import UTC, datetime
from time import monotonic
from uuid import uuid4

from chunk_embed.identity import digest, identifier
from chunk_embed.provenance import ExternalServiceCall


def invoke_audited(
    plugin,
    payload,
    source,
    config,
    remaining,
    cancel,
    session,
    *,
    action,
    input_artifact_id=None,
    attempt_id=None,
):
    from .workers import invoke

    attempt_id = attempt_id or str(uuid4())
    engine = getattr(getattr(plugin, "capabilities", None), "engine_id", action)
    call_id = identifier("parser-worker-call", session.context.run_id, attempt_id)
    input_id = input_artifact_id or identifier(
        "captured-artifact", source.document_id, source.sha256, source.media_type
    )
    session.event(
        "parser.worker.intent", subject_id=call_id, details={"engine": engine, "action": action}
    )
    session.checkpoint()
    started_at, started_clock = None, None

    def started():
        nonlocal started_at, started_clock
        started_at, started_clock = datetime.now(UTC), monotonic()

    def receipt(status, result=None, error=None):
        if started_at is None or started_clock is None:
            return
        outputs = (result.generation_id,) if hasattr(result, "generation_id") else ()
        session.record(
            ExternalServiceCall(
                id=call_id,
                run_id=session.context.run_id,
                operation_id=session.context.operation_id,
                attempt_id=attempt_id,
                service="local_worker:" + engine,
                action=action,
                status=status,
                input_ids=(input_id,),
                output_ids=outputs,
                input_digest=source.sha256,
                output_digest=digest(result) if result is not None else None,
                request_bytes=len(payload),
                started_at=started_at,
                completed_at=datetime.now(UTC),
                duration_ms=(monotonic() - started_clock) * 1000,
                error_code=getattr(error, "code", "parser_error") if error else None,
            )
        )
        session.edge(input_id, call_id, "input_to")
        for identity in outputs:
            session.edge(call_id, identity, "produced")

    try:
        result = invoke(plugin, payload, source, config, remaining, cancel, on_start=started)
    except BaseException as error:
        receipt(
            "unknown"
            if getattr(error, "code", "") in {"deadline_exceeded", "cancelled"}
            else "failed",
            error=error,
        )
        raise
    receipt("complete", result=result)
    return result
