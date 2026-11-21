import multiprocessing

import pytest

from knowledge_docs.errors import DeadlineExceededError
from knowledge_docs.runtime.sandbox import IsolatedDocumentExecutor


def test_isolated_parse_returns_contract_and_leaves_no_child():
    before = {c.pid for c in multiprocessing.active_children()}
    result = IsolatedDocumentExecutor().process(
        b"Offline isolated evidence.", media_type="text/plain", timeout_seconds=10
    )
    assert result.chunks.chunks
    assert {c.pid for c in multiprocessing.active_children()} == before


def test_expired_isolation_deadline_is_killable():
    before = {c.pid for c in multiprocessing.active_children()}
    with pytest.raises(DeadlineExceededError):
        IsolatedDocumentExecutor().process(
            b"Test", media_type="text/plain", timeout_seconds=0.00001
        )
    assert {c.pid for c in multiprocessing.active_children()} == before
