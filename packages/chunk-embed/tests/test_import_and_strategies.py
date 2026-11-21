import os
import subprocess
import sys
from pathlib import Path

import pytest


def test_standalone_import_and_chunk_execution_do_not_load_integrations_or_tokenizers():
    root = Path(__file__).parents[1] / "src"
    code = r"""
import importlib.abc, sys
class Guard(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, *args):
        if fullname.split('.')[0] in {'knowledge_docs','tiktoken','tokenizers','transformers',
            'tokie','litellm','langchain','langchain_core','chonkie','sqlalchemy','httpx','yaml'}:
            raise AssertionError('forbidden import ' + fullname)
sys.meta_path.insert(0, Guard())
def audit(event, args):
    if event in {'socket.connect', 'socket.getaddrinfo', 'socket.gethostbyname'}:
        raise AssertionError('unexpected network')
sys.addaudithook(audit)
from chunk_embed import ChunkingClient
assert ChunkingClient().chunk('Original text.').chunk_set.chunks
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        env={**os.environ, "PYTHONPATH": str(root)},
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "strategy",
    [
        "hybrid",
        "structural",
        "by_title",
        "sentence",
        "recursive",
        "clause",
        "parent_child",
        "table",
        "sliding_window",
        "fixed_character",
        "sentence_window",
    ],
)
def test_native_strategies_preserve_unicode_and_full_coverage(strategy):
    from chunk_embed import ChunkingClient

    text = "😀 汉字 e\u0301. Repeated! Repeated!\n\nTail.\n"
    result = ChunkingClient(
        {
            "strategy": strategy,
            "target_chars": 10,
            "max_chars": 18,
            "max_bytes": 35,
            "contextual_prefix": False,
            "overlap_chars": 2 if strategy == "sliding_window" else 0,
        }
    ).chunk(text)
    spans = sorted((s.start, s.end) for c in result.chunk_set.chunks for s in c.spans)
    end = 0
    for start, stop in spans:
        assert start <= end
        end = max(end, stop)
    assert end == len(text)
    assert all(
        len(c.embedding_text) <= 18 and len(c.embedding_text.encode()) <= 35
        for c in result.chunk_set.chunks
    )
