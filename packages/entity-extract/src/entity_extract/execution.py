"""Event-loop-owned global admission and isolated-window execution scheduling."""

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from functools import partial

from .errors import ResourceLimitError


class ExecutionBudget:
    """Reservations include in-flight retry capacity; updates never await."""

    def __init__(self, config):
        self.config = config
        self.started = time.monotonic()
        self.calls = 0
        self.tools = 0
        self.reserved = {}
        self.inflight = {}
        self.slots = asyncio.Semaphore(config.concurrency)
        self.executor = ThreadPoolExecutor(
            max_workers=config.concurrency + 1, thread_name_prefix="entity-extract-storage"
        )

    async def offload(self, function, *args, **kwargs):
        context = copy_context()
        return await asyncio.get_running_loop().run_in_executor(
            self.executor, partial(context.run, function, *args, **kwargs)
        )

    def close(self):
        # In-flight external IO is uncertain, not undone by coroutine cancellation.
        self.executor.shutdown(wait=False, cancel_futures=True)

    def reserve(self, key, stages):
        amount = stages * self.config.max_attempts
        if (
            self.calls + sum(self.reserved.values()) + sum(self.inflight.values()) + amount
            > self.config.max_calls
        ):
            return False
        self.reserved[key] = self.reserved.get(key, 0) + amount
        return True

    def begin(self, key):
        amount = self.config.max_attempts
        if self.reserved.get(key, 0) < amount and not self.reserve(key, 1):
            raise ResourceLimitError("Provider stages exceed unreserved attempt capacity")
        self.reserved[key] -= amount
        token = object()
        self.inflight[token] = amount
        return token

    def attempt(self, token):
        if not self.inflight.get(token) or self.calls >= self.config.max_calls:
            raise ResourceLimitError("Extraction provider attempt budget exhausted")
        self.inflight[token] -= 1
        self.calls += 1
        return self.calls

    def end(self, token):
        self.inflight.pop(token, None)

    def release(self, key):
        self.reserved.pop(key, None)
