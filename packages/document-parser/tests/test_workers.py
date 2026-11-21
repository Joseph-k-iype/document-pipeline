import sys
import time

import pytest
from document_parser import ParserClient, ParserRegistry
from document_parser.contracts import ParserCapabilities
from document_parser.errors import DeadlineExceededError


class SlowParser:
    capabilities = ParserCapabilities(
        engine_id="slow", version="1", formats=["text/plain"], qualification="passed"
    )

    def parse(self, *args):
        time.sleep(10)


class CatchingTokenizerParser:
    capabilities = ParserCapabilities(
        engine_id="catching", version="1", formats=["text/plain"], qualification="passed"
    )

    def parse(self, payload, source, options):
        from document_parser.native import NativeTextParser

        try:
            __import__("tiktoken")
        except Exception:
            pass
        return NativeTextParser().parse(payload, source, options)


def test_catching_a_tokenizer_guard_failure_cannot_qualify_a_profile():
    from document_parser.errors import EvidenceIntegrityError

    registry = ParserRegistry(builtins=False)
    registry.register(CatchingTokenizerParser())
    with pytest.raises(EvidenceIntegrityError) as error:
        ParserClient({"engine": "catching"}, registry=registry).parse(
            b"private", media_type="text/plain"
        )
    assert error.value.details["blocked_tokenizer_modules"] == ["tiktoken"]


def test_worker_hard_timeout_returns_before_native_work_finishes():
    registry = ParserRegistry(builtins=False)
    registry.register(SlowParser())
    started = time.monotonic()
    with pytest.raises(DeadlineExceededError) as error:
        ParserClient({"engine": "slow", "deadline_seconds": 0.4}, registry=registry).parse(
            b"private", media_type="text/plain"
        )
    assert time.monotonic() - started < 4
    assert error.value.provenance.status == "failed"


@pytest.mark.skipif(sys.platform != "darwin", reason="Seatbelt is the macOS enforcement profile")
def test_native_network_denial_is_enforced_in_subprocess():
    import subprocess

    code = """from document_parser.workers import enforce_offline
import socket
import errno
enforce_offline()
s=socket.socket()
try:
 s.connect(('1.1.1.1',443))
except OSError as e:
 assert e.errno in (errno.EPERM, errno.EACCES), e
else:
 raise AssertionError('Native egress was permitted')
"""
    subprocess.run([sys.executable, "-c", code], check=True, timeout=10)


@pytest.mark.asyncio
async def test_async_cancellation_terminates_work_before_returning():
    import asyncio

    from chunk_embed.audit import MemoryAuditSink

    sink = MemoryAuditSink()
    registry = ParserRegistry(builtins=False)
    registry.register(SlowParser())
    client = ParserClient({"engine": "slow"}, registry=registry, sink=sink)
    task = asyncio.create_task(client.aparse(b"private", media_type="text/plain"))
    await asyncio.sleep(0.15)
    started = time.monotonic()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert time.monotonic() - started < 4
    assert sink.bundles[-1].status == "cancelled"
