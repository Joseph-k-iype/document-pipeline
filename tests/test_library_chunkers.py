"""Optional real library planners retain SDK source and native budget contracts."""

import importlib.abc
import importlib.metadata
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from knowledge_docs import ChunkOptions, DocumentClient
from knowledge_docs.chunking import NATIVE_CHUNKER_REVISION, chunk_document
from knowledge_docs.conformance import validate_chunk_set
from knowledge_docs.errors import CapabilityUnavailableError, EvidenceIntegrityError
from knowledge_docs.identity import identifier
from knowledge_docs.strategies import ChunkerRegistry

IDENTITY = {"provider": "fixture", "version": "1", "configuration": {"native": True}}


def source(text="😀Alpha.  Beta!\n\nRepeated repeated.  "):
    return DocumentClient().parse(text.encode(), media_type="text/plain")


def test_optional_seam_keeps_default_native_generation_and_coverage():
    document, options = source(), ChunkOptions(target_chars=12, max_chars=20, max_bytes=32)
    baseline = chunk_document(document, options)
    assert baseline.generation_id == identifier(
        "chunks", document.generation_id, options, NATIVE_CHUNKER_REVISION
    )
    calls = []

    def planner(text, chars, byte_budget):
        calls.append((text, chars, byte_budget))
        return [(0, len(text))]

    result = chunk_document(document, options, range_planner=planner, planner_identity=IDENTITY)
    assert calls
    assert result.generation_id != baseline.generation_id
    validate_chunk_set(document, result, options=options).raise_for_errors()
    assert all(c.annotations["range_planner"] == IDENTITY for c in result.chunks)
    assert all(c.annotations["native_safety_cut_count"] > 0 for c in result.chunks)
    assert all(len(c.embedding_text.encode()) <= 32 for c in result.chunks)


@pytest.mark.parametrize(
    "ranges",
    [[], [(1, 5)], [(0, 1)], [(0, 5), (4, 10)], [(0, 99)], [(False, 5)], [(0, 0)], "invalid"],
)
def test_provider_ranges_require_exact_native_contiguous_complete_partition(ranges):
    document, options = source("abcdefghij"), ChunkOptions(target_chars=4, max_chars=8)
    with pytest.raises(EvidenceIntegrityError):
        chunk_document(
            document,
            options,
            range_planner=lambda *args: ranges,
            planner_identity=IDENTITY,
        )


def test_provider_error_is_not_replaced_with_a_native_strategy():
    def broken(*args):
        raise RuntimeError("provider failure")

    with pytest.raises(RuntimeError, match="provider failure"):
        chunk_document(source(), ChunkOptions(), range_planner=broken, planner_identity=IDENTITY)


def test_registration_is_per_client_explicit_and_does_not_import_optional_libraries(monkeypatch):
    from knowledge_docs.adapters.chunkers import register_library_chunkers

    imports = []
    monkeypatch.setattr(
        "knowledge_docs.adapters.chunkers.importlib.import_module",
        lambda name: imports.append(name),
    )
    selected, ordinary = ChunkerRegistry(), ChunkerRegistry()
    register_library_chunkers(selected, ["langchain_recursive", "chonkie_fast"])
    assert imports == []
    assert {item.id for item in selected.descriptors()} - {
        item.id for item in ordinary.descriptors()
    } == {"langchain_recursive", "chonkie_fast"}
    with pytest.raises(CapabilityUnavailableError):
        register_library_chunkers(selected, ["chonkie_sentence"])


def test_missing_optional_distribution_fails_with_a_typed_capability_error(monkeypatch):
    from knowledge_docs.adapters.chunkers import register_library_chunkers

    def absent(name):
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr("knowledge_docs.adapters.chunkers.metadata.version", absent)
    registry = ChunkerRegistry()
    register_library_chunkers(registry, ["langchain_recursive"])
    with pytest.raises(CapabilityUnavailableError, match="langchain"):
        registry.chunk(source(), ChunkOptions(strategy="langchain_recursive"))


def test_unqualified_new_library_version_fails_before_optional_import(monkeypatch):
    from knowledge_docs.adapters.chunkers import register_library_chunkers

    monkeypatch.setattr("knowledge_docs.adapters.chunkers.metadata.version", lambda name: "999.0")
    registry = ChunkerRegistry()
    register_library_chunkers(registry, ["chonkie_fast"])
    with pytest.raises(CapabilityUnavailableError, match="qualified"):
        registry.chunk(source(), ChunkOptions(strategy="chonkie_fast"))


@pytest.mark.parametrize("strategy", ["langchain_recursive", "chonkie_fast"])
def test_real_adapter_contract_rejects_changed_source_text_from_provider(monkeypatch, strategy):
    from knowledge_docs.adapters.chunkers import register_library_chunkers

    versions = {
        "langchain-text-splitters": "1.1.3",
        "langchain-core": "1.8.4",
        "chonkie": "1.7.0",
        "chonkie-core": "0.10.2",
    }
    monkeypatch.setattr("knowledge_docs.adapters.chunkers.metadata.version", versions.__getitem__)

    class Bad:
        def __init__(self, **options):
            pass

        def create_documents(self, texts):
            return [SimpleNamespace(page_content="changed", metadata={"start_index": 0})]

        def chunk(self, text):
            return [SimpleNamespace(text="changed", start_index=0, end_index=len(text))]

    monkeypatch.setattr(
        "knowledge_docs.adapters.chunkers.importlib.import_module",
        lambda name: SimpleNamespace(RecursiveCharacterTextSplitter=Bad, FastChunker=Bad),
    )
    registry = ChunkerRegistry()
    register_library_chunkers(registry, [strategy])
    with pytest.raises(EvidenceIntegrityError):
        registry.chunk(source(), ChunkOptions(strategy=strategy))


@pytest.mark.integration
@pytest.mark.parametrize(
    "strategy,distribution",
    [("langchain_recursive", "langchain-text-splitters"), ("chonkie_fast", "chonkie")],
)
def test_real_selected_library_executes_without_tokenizer_or_network(
    tmp_path, strategy, distribution
):
    try:
        importlib.metadata.version(distribution)
    except importlib.metadata.PackageNotFoundError:
        pytest.skip("Requires explicitly installed optional chunker libraries")
    # A fresh subprocess makes import auditing meaningful even when test discovery
    # has imported another library earlier in the parent pytest process.
    code = r"""
import importlib.abc, importlib.metadata, json, sys
attempts = []
class Guard(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'tiktoken','tokenizers','transformers','tokie','nltk','spacy','sentence_transformers'}:
            attempts.append(fullname)
            raise RuntimeError('Prohibited tokenizer import: ' + fullname)
sys.meta_path.insert(0, Guard())
def network_guard(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo'):
        raise RuntimeError('Unexpected network event: ' + event)
sys.addaudithook(network_guard)
from knowledge_docs import DocumentClient, ChunkOptions
from knowledge_docs.adapters.chunkers import register_library_chunkers
from knowledge_docs.strategies import ChunkerRegistry
from knowledge_docs.conformance import validate_chunk_set
try:
    importlib.metadata.version('tiktoken')
except importlib.metadata.PackageNotFoundError:
    pass
else:
    raise RuntimeError('Qualification environment must not install tiktoken')
strategy = sys.argv[1]
registry = ChunkerRegistry()
register_library_chunkers(registry, [strategy])
client = DocumentClient(chunkers=registry)
samples = ['😀'*60, '汉字'*80, 'é'*70, '😀Alpha.  Beta!\n\nRepeated repeated.  ', 'leading\n trailing  ', 'same same same same']
import random
rng = random.Random(419)
samples += [''.join(rng.choice('😀汉字éabc.? \n') for _ in range(120)) for _ in range(50)]
for text in samples:
    document = client.parse(text.encode(), media_type='text/plain')
    options = ChunkOptions(strategy=strategy,target_chars=7,max_chars=13,max_bytes=17)
    result = client.chunk(document, options)
    validate_chunk_set(document, result, options=options).raise_for_errors()
    for block in document.blocks:
        spans = [s for c in result.chunks for s in c.spans if s.block_id == block.block_id]
        assert ''.join(block.text[s.start:s.end] for s in spans) == block.text
    assert all(c.annotations['range_planner']['provider'] for c in result.chunks)
    assert all(len(c.embedding_text) <= 13 and len(c.embedding_text.encode()) <= 17 for c in result.chunks)
assert attempts == [], attempts
print(json.dumps({'strategy':strategy,'samples':len(samples),'tokenizer_attempts':attempts}))
"""
    completed = subprocess.run(
        [sys.executable, "-c", code, strategy],
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert json.loads(completed.stdout)["tokenizer_attempts"] == []


def test_library_cache_identity_is_versioned_without_loading_framework_and_is_not_mutable_configuration(
    monkeypatch,
):
    from knowledge_docs.adapters.chunkers import register_library_chunkers

    versions = {
        "langchain-text-splitters": "1.1.3",
        "langchain-core": "1.8.4",
        "chonkie": "1.7.0",
        "chonkie-core": "0.10.2",
    }
    monkeypatch.setattr("knowledge_docs.adapters.chunkers.metadata.version", versions.__getitem__)
    registry = ChunkerRegistry()
    register_library_chunkers(registry, ["chonkie_fast"])
    identity = registry.strategy_identity("chonkie_fast")
    assert identity["implementation"]["versions"] == {"chonkie": "1.7.0", "chonkie-core": "0.10.2"}
    identity["implementation"]["configuration"]["forward_fallback"] = False
    assert (
        registry.strategy_identity("chonkie_fast")["implementation"]["configuration"][
            "forward_fallback"
        ]
        is True
    )


def test_planner_respects_policy_page_table_and_exception_protections():
    from knowledge_docs import TableArtifact, TableCell

    client = DocumentClient()
    document = client.parse(
        b"# Reporting\n\nProviders retain records.\n\nExcept where a legal hold applies.\n\nName\tValue\nAcme\t20\nBeta\t30",
        media_type="text/markdown",
    )
    table_block = document.blocks[-1].model_copy(
        update={"type": "table", "policy_refs": ["table-policy"], "page_number": 2}
    )
    document = document.model_copy(
        update={
            "blocks": [b.model_copy(update={"page_number": 1}) for b in document.blocks[:-1]]
            + [table_block],
            "tables": [
                TableArtifact(
                    table_id="table",
                    block_id=table_block.block_id,
                    cells=[TableCell(row=0, column=0, text="Name", is_header=True)],
                )
            ],
        }
    )
    calls = []

    def planner(text, chars, byte_budget):
        calls.append(text)
        return [(0, len(text))]

    options = ChunkOptions(
        strategy="library-fixture",
        target_chars=80,
        max_chars=130,
        max_bytes=260,
        respect_page_boundaries=True,
    )
    result = chunk_document(document, options, range_planner=planner, planner_identity=IDENTITY)
    validate_chunk_set(document, result, options=options).raise_for_errors()
    obligation = next(c for c in result.chunks if "Providers" in c.display_text)
    assert "Except where" in obligation.display_text
    assert table_block.text not in calls
    assert any(c.kind == "table_slice" for c in result.chunks)
    assert all(
        len({b.page_number for b in document.blocks if b.block_id in c.block_ids}) == 1
        for c in result.chunks
    )
    assert all(
        not ("table-policy" in c.policy_refs and len(c.policy_refs) > 1) for c in result.chunks
    )
