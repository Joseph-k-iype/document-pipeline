import asyncio

import pytest


class Observer:
    def __init__(self):
        self.events = []

    async def before_attempt(self, info):
        attempt_id = str(sum(event[0] == "before" for event in self.events) + 1)
        self.events.append(("before", attempt_id, info))
        return attempt_id

    async def after_attempt(self, attempt_id, *, response=None, error=None):
        self.events.append(("after", attempt_id, response, error))

    async def capture(self, attempt_id, kind, payload):
        self.events.append((kind, attempt_id, payload))


@pytest.mark.asyncio
async def test_attempt_context_preserves_nested_scope_and_pairs_cancellation():
    from monitoring_audit.attempts import attempt_scope, capture_payload, provider_attempt

    observer = Observer()
    with attempt_scope(observer):
        async with provider_attempt({"stage": "outer"}):
            async with provider_attempt({"stage": "inner"}):
                await capture_payload("request.normalized", {"input": "inner"})
            await capture_payload("response.normalized", {"output": "outer"})
        with pytest.raises(asyncio.CancelledError):
            async with provider_attempt({"stage": "cancelled"}):
                raise asyncio.CancelledError("private cancellation message")
    assert [(event[0], event[1]) for event in observer.events] == [
        ("before", "1"),
        ("before", "2"),
        ("request.normalized", "2"),
        ("after", "2"),
        ("response.normalized", "1"),
        ("after", "1"),
        ("before", "3"),
        ("after", "3"),
    ]
    error = observer.events[-1][-1]
    assert error == {"type": "CancelledError", "outcome": "unknown", "cancelled": True}
    assert "private" not in str(observer.events)
    async with provider_attempt({"stage": "unobserved"}) as attempt_id:
        assert attempt_id is None
        await capture_payload("request.http", b"unobserved")
    assert len(observer.events) == 8


@pytest.mark.asyncio
async def test_observer_failure_is_nonretryable_and_never_becomes_provider_error():
    from monitoring_audit.attempts import AttemptHookError, attempt_scope, provider_attempt

    class Failing(Observer):
        async def before_attempt(self, info):
            error = RuntimeError("secret observer failure")
            error.retryable = True
            raise error

    entered = False
    with attempt_scope(Failing()), pytest.raises(AttemptHookError) as failure:
        async with provider_attempt({"stage": "denied"}):
            entered = True
    assert not entered
    assert not failure.value.retryable
    assert "secret" not in str(failure.value)


@pytest.mark.asyncio
async def test_terminal_hook_failure_is_visible_and_does_not_report_success():
    from monitoring_audit.attempts import AttemptHookError, attempt_scope, provider_attempt

    class Failing(Observer):
        async def after_attempt(self, *args, **kwargs):
            error = RuntimeError("private observer failure")
            error.retryable = True
            raise error

    observer = Failing()
    with attempt_scope(observer), pytest.raises(AttemptHookError) as failure:
        async with provider_attempt({"stage": "test"}):
            pass
    assert not failure.value.retryable
    assert "private" not in str(failure.value)


@pytest.mark.asyncio
async def test_custom_exception_details_cannot_prevent_terminal_observation():
    from monitoring_audit.attempts import attempt_scope, provider_attempt

    class ProviderFailure(Exception):
        details = ["private provider details"]

    observer = Observer()
    with attempt_scope(observer), pytest.raises(ProviderFailure):
        async with provider_attempt({"stage": "test"}):
            raise ProviderFailure("private provider failure")
    assert observer.events[-1][-1] == {"type": "ProviderFailure", "outcome": "failed"}
    assert "private" not in str(observer.events)
