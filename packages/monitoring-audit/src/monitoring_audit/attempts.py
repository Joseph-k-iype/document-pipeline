"""Optional execution hooks at SDK-owned provider attempt boundaries.

Bodies are delivered only to the host's protected capture observer. Hook failures
are never provider failures: retry loops and advisory discovery must propagate
``AttemptHookError``. Context variables propagate through asyncio tasks and the
SDKs' existing copied thread contexts; no process-global observer is installed.
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from typing import Any, Protocol
from uuid import uuid4


class AttemptObserver(Protocol):
    async def before_attempt(self, info: dict) -> str: ...
    async def after_attempt(self, attempt_id: str, *, response=None, error=None): ...
    async def capture(self, attempt_id: str, kind: str, payload): ...


class AttemptHookError(Exception):
    """A host admission/capture hook failed; never retry as a provider error."""

    retryable = False
    code = "attempt_hook_failed"
    reason_code: str = "attempt_hook_failed"


_observer: ContextVar[AttemptObserver | None] = ContextVar(
    "provider_attempt_observer", default=None
)
_current: ContextVar[tuple[AttemptObserver, str] | None] = ContextVar(
    "provider_attempt_current", default=None
)


def has_attempt_observer() -> bool:
    """Whether execution requires the bound host's provider governance hooks."""
    return _observer.get() is not None


@contextmanager
def attempt_scope(observer: AttemptObserver | None) -> Iterator[None]:
    """Bind an optional observer for this execution and its child tasks."""
    token = _observer.set(observer)
    current = _current.set(None)
    try:
        yield
    finally:
        _current.reset(current)
        _observer.reset(token)


async def _hook(function, *args, **kwargs):
    try:
        return await function(*args, **kwargs)
    except AttemptHookError:
        raise
    except Exception as error:
        # Preserve only allowlisted control outcomes, never exception messages.
        failure = AttemptHookError("Provider attempt observer failed")
        reason = getattr(error, "code", None)
        failure.reason_code = (
            "policy_denied"
            if isinstance(error, PermissionError)
            else reason
            if reason in {"budget_exhausted", "capture_failed"}
            else "attempt_hook_failed"
        )
        raise failure from None


def bound_timeout(seconds: float) -> float:
    """Bound a provider wait by the host's remaining shared deadline, if any."""
    observer = _observer.get()
    remaining = getattr(observer, "remaining_seconds", None)
    if remaining is None:
        return seconds
    try:
        value = float(remaining())
        if not math.isfinite(value):
            raise ValueError
    except Exception:
        raise AttemptHookError("Provider attempt deadline hook failed") from None
    if value <= 0:
        raise TimeoutError("Shared provider deadline exhausted")
    return min(seconds, value)


def _error_summary(error: BaseException) -> dict[str, Any]:
    # Do not forward exception instances, messages, args, details or tracebacks.
    # A cancellation or transport failure cannot establish remote rollback.
    summary: dict[str, Any] = {"type": type(error).__name__[:128], "outcome": "failed"}
    if isinstance(error, asyncio.CancelledError):
        summary.update(outcome="unknown", cancelled=True)
    elif isinstance(error, TimeoutError):
        summary.update(outcome="unknown", timeout=True)
    else:
        details = getattr(error, "details", None)
        if isinstance(details, Mapping) and details.get("remote_outcome") == "unknown":
            summary["outcome"] = "unknown"
    return summary


@asynccontextmanager
async def provider_attempt(info: dict) -> AsyncIterator[str | None]:
    """Admit one actual provider invocation, then report its terminal outcome.

    ``info`` must contain only bounded metadata, never source or request bodies.
    Capture bodies separately with ``capture_payload`` while this scope is live.
    Successful outcomes indicate transport completion, not semantic acceptance.
    """
    observer = _observer.get()
    if observer is None:
        yield None
        return
    attempt_id = await _hook(observer.before_attempt, info)
    if not isinstance(attempt_id, str) or not attempt_id:
        raise AttemptHookError("Provider attempt observer returned an invalid identity")
    token = _current.set((observer, attempt_id))
    try:
        try:
            yield attempt_id
        except BaseException as error:
            await _hook(observer.after_attempt, attempt_id, error=_error_summary(error))
            raise
        else:
            await _hook(observer.after_attempt, attempt_id, response={"status": "complete"})
    finally:
        _current.reset(token)


async def capture_observation(
    kind: str, payload: Any, *, observation_id: str | None = None
) -> str | None:
    """Capture a non-provider exchange without admitting a provider attempt.

    Reuse the returned identity for the input, output or error of one tool call.
    The bound observer protects bodies even outside an active provider attempt.
    """
    observer = _observer.get()
    if observer is None:
        return None
    identity = observation_id if observation_id is not None else str(uuid4())
    await _hook(observer.capture, identity, kind, payload)
    return identity


async def capture_payload(kind: str, payload: Any) -> None:
    """Capture a body for the current attempt; absent observers are a no-op."""
    current = _current.get()
    if current is not None:
        observer, attempt_id = current
        await _hook(observer.capture, attempt_id, kind, payload)


async def capture_http_response(response):
    """Read a streamed HTTP response and protect complete or exposed partial bytes.

    Called only by optional HTTP adapters, with an httpx response. Raw transfer
    body bytes are captured before decoding, including unsuccessful HTTP bodies.
    The returned response retains httpx's normal decoded content semantics.
    """
    try:
        if _current.get() is None:
            await response.aread()
            return response
        if response.is_stream_consumed:
            # Mock transports and eagerly buffered adapters may expose content
            # directly, with no remaining raw stream.
            await capture_payload("response.http", response.content)
            return response
        chunks = []
        try:
            async for chunk in response.aiter_raw():
                chunks.append(chunk)
        except BaseException:
            await capture_payload("response.http.partial", b"".join(chunks))
            raise
        body = b"".join(chunks)
        await capture_payload("response.http", body)
        return type(response)(
            response.status_code,
            headers=response.headers,
            content=body,
            request=response.request,
            extensions=response.extensions,
        )
    finally:
        await response.aclose()
