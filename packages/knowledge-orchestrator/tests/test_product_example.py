"""Consumer-level checks for the complete seven-SDK example."""

import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
EXAMPLE = ROOT / "packages/knowledge-orchestrator/examples/create_knowledge_product.py"


def test_local_bundle_runs_without_network_and_survives_relocation(tmp_path):
    # A network call or dependence on the removed root SDK breaks this journey.
    guard = tmp_path / "guard"
    guard.mkdir()
    (guard / "sitecustomize.py").write_text(
        "import socket\n"
        "def denied(*args, **kwargs):\n"
        "    raise AssertionError('Network access is forbidden')\n"
        "socket.create_connection = denied\n"
        "socket.socket.connect = denied\n"
        "socket.socket.connect_ex = denied\n"
    )
    output = tmp_path / "product"
    paths = [str(guard), *[str(p / "src") for p in (ROOT / "packages").iterdir()]]
    process = subprocess.run(
        [sys.executable, str(EXAMPLE), "--output", str(output)],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(paths)},
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert process.returncode == 0, process.stderr
    relocated = tmp_path / "relocated"
    shutil.move(output, relocated)
    manifest = json.loads((relocated / "manifest.json").read_text())
    assert manifest["mode"] == "local"
    assert manifest["structured_revision"] == "structured-v1"
    assert manifest["semantic_status"] == "fixture_structured_checks"
    assert manifest["evaluation_status"] == "passed_structural_checks"
    assert set(manifest["packages"]) == {
        "document-parser",
        "chunk-embed",
        "entity-extract",
        "knowledge-eval",
        "knowledge-orchestrator",
        "knowledge-sources",
        "monitoring-audit",
    }
    for artifact in manifest["artifacts"]:
        path = Path(artifact["path"])
        assert not path.is_absolute() and ".." not in path.parts
        assert hashlib.sha256((relocated / path).read_bytes()).hexdigest() == artifact["sha256"]
    assert manifest["documents"]
    for document in manifest["documents"]:
        base = relocated / document["path"]
        chunks = json.loads((base / "chunks.json").read_text())
        vectors = json.loads((base / "embeddings.json").read_text())
        extraction = json.loads((base / "extraction.json").read_text())
        evaluation = json.loads((base / "evaluation.json").read_text())
        graph = json.loads((base / "graphrag.json").read_text())
        orchestration = json.loads((base / "orchestration.json").read_text())
        assert len(chunks["chunk_set"]["chunks"]) == len(vectors["vectors"]) > 0
        chunk_ids = {c["chunk_id"] for c in chunks["chunk_set"]["chunks"]}
        assert {v["chunk_id"] for v in vectors["items"]} == chunk_ids
        blocks = {b["block_id"]: b["text"] for b in extraction["document"]["blocks"]}
        assert extraction["entities"] and extraction["assertions"] and extraction["evidence"]
        for evidence in extraction["evidence"]:
            for span in evidence["spans"]:
                assert blocks[span["block_id"]][span["start"] : span["end"]] == span["quote"]
        assert all(t["passed"] for t in evaluation["threshold_results"])
        assert (
            evaluation["provenance"]["execution"]["context"]["parent_run_id"]
            == extraction["provenance"]["context"]["run_id"]
        )
        assert graph["tables"]["entities"] and graph["tables"]["relationships"]
        assert orchestration["payloads"] and orchestration["provenance"]["edges"]
        for capture in orchestration["captures"]:
            if capture.get("artifact"):
                artifact = capture["artifact"]
                payload = orchestration["payloads"][artifact["id"]]
                if isinstance(payload, dict) and set(payload) == {"$bytes"}:
                    raw = base64.b64decode(payload["$bytes"])
                else:
                    raw = json.dumps(
                        payload,
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                        allow_nan=False,
                    ).encode()
                assert hashlib.sha256(raw).hexdigest() == artifact["sha256"]
        assert (base / "source.bin").read_bytes() == b"Alice works at Acme.\n"
        assert document["acknowledgement"]["run_id"] == document["run_id"]
    assert json.loads((relocated / "audit.json").read_text())


def test_example_rejects_existing_output_without_overwriting(tmp_path):
    tmp_path.joinpath("keep.txt").write_text("keep me")
    result = subprocess.run(
        [sys.executable, str(EXAMPLE), "--output", str(tmp_path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert tmp_path.joinpath("keep.txt").read_text() == "keep me"
    assert not tmp_path.joinpath("manifest.json").exists()


@pytest.mark.parametrize(
    "allow_remote,config", [(False, None), (True, None), (False, "missing.json")]
)
def test_live_requires_config_and_consent_before_writing(tmp_path, allow_remote, config):
    from create_knowledge_product import run_product

    with pytest.raises(ValueError, match="requires --config or --env-file and --allow-remote"):
        run_product(tmp_path / "out", mode="live", config=config, allow_remote=allow_remote)
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("failure", ["provider", "incomplete", "evaluation"])
def test_failed_processing_never_acknowledges_or_writes_success(tmp_path, monkeypatch, failure):
    import create_knowledge_product as example
    import knowledge_orchestrator.products.builder as product_builder
    from knowledge_sources import SyncClient

    acknowledgements = []
    original_acknowledge = SyncClient.acknowledge

    def record_acknowledgement(self, *args, **kwargs):
        acknowledgements.append(args[0])
        return original_acknowledge(self, *args, **kwargs)

    monkeypatch.setattr(SyncClient, "acknowledge", record_acknowledgement)
    if failure == "provider":

        async def fail(*args, **kwargs):
            raise OSError("injected provider failure")

        monkeypatch.setattr(example.FixtureCompletion, "complete_json", fail)
    elif failure == "incomplete":
        original = example.ExtractionClient.aextract

        async def partial(self, *args, **kwargs):
            result = await original(self, *args, **kwargs)
            return result.model_copy(update={"state": "partial"})

        monkeypatch.setattr(example.ExtractionClient, "aextract", partial)
    else:
        from knowledge_eval import EvaluationSuite, KnowledgeEvaluator
        from knowledge_eval.builtin import source_span_fidelity
        from knowledge_eval.contracts import Threshold

        def failed_evaluation(result, monitor, audit):
            return KnowledgeEvaluator(
                EvaluationSuite(
                    metrics=(source_span_fidelity(),),
                    thresholds=(
                        Threshold(metric_id="knowledge:source_span_fidelity", minimum=1.1),
                    ),
                )
            ).evaluate(
                [
                    product_builder.EvaluationCase(
                        id=result.id, snapshot=product_builder.from_extraction(result)
                    )
                ],
                context=product_builder.EvaluationContext(
                    tenant_id="example", workspace_id="default", corpus_id="knowledge-product"
                ),
            )

        monkeypatch.setattr(product_builder, "evaluate_extraction", failed_evaluation)
    with pytest.raises(ValueError):
        example.run_product(tmp_path / "out")
    assert acknowledgements == []
    assert not (tmp_path / "out/manifest.json").exists()


def test_live_http_providers_export_their_actual_outputs(tmp_path, monkeypatch):
    import create_knowledge_product as example
    import httpx
    import knowledge_orchestrator.products.builder as product_builder
    from chunk_embed.providers import HTTPProvider

    requests = []

    def respond(request):
        body = json.loads(request.content)
        requests.append(request)
        if request.url.path.endswith("/embeddings"):
            return httpx.Response(
                200,
                json={
                    "model": "embedding-test",
                    "usage": {"prompt_tokens": 5, "total_tokens": 5},
                    "data": [
                        {"index": i, "embedding": [0.3, 0.7]} for i, _ in enumerate(body["input"])
                    ],
                },
            )
        payload = json.loads(body["messages"][1]["content"])
        block = payload["blocks"][0]

        def span(a, b):
            return [
                {"block_id": block["block_id"], "start": a, "end": b, "quote": block["text"][a:b]}
            ]

        content = {
            "entities": [
                {
                    "local_id": "a",
                    "label": "Alice",
                    "class_uri": "urn:knowledge-docs:open:class:person",
                    "evidence": span(0, 5),
                },
                {
                    "local_id": "b",
                    "label": "Acme",
                    "class_uri": "urn:knowledge-docs:open:class:organization",
                    "evidence": span(15, 19),
                },
            ],
            "assertions": [
                {
                    "subject": "a",
                    "object": "b",
                    "predicate_uri": "urn:knowledge-docs:open:property:works-at",
                    "evidence": span(0, 19),
                }
            ],
        }
        return httpx.Response(
            200,
            json={
                "id": "mock-completion",
                "model": "completion-test",
                "choices": [{"message": {"content": json.dumps(content)}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 8, "total_tokens": 18},
            },
        )

    transport = httpx.MockTransport(respond)
    original_embedding_init = HTTPProvider.__init__
    original_completion_init = product_builder.HTTPCompletionProvider.__init__

    def embedding_init(self, config, **kwargs):
        original_embedding_init(
            self, config, **{**kwargs, "transport": transport, "async_transport": transport}
        )

    def completion_init(self, **kwargs):
        original_completion_init(self, **{**kwargs, "transport": transport})

    monkeypatch.setattr(HTTPProvider, "__init__", embedding_init)
    monkeypatch.setattr(product_builder.HTTPCompletionProvider, "__init__", completion_init)
    monkeypatch.setenv("EXAMPLE_TEST_KEY", "sentinel-test-credential")
    config = tmp_path / "live.json"
    config.write_text(
        json.dumps(
            {
                "completion": {
                    "provider": "gateway",
                    "model": "completion-test",
                    "base_url": "https://models.example/v1",
                    "api_key_env": "EXAMPLE_TEST_KEY",
                },
                "embedding": {
                    "provider": "gateway",
                    "model": "embedding-test",
                    "base_url": "https://models.example/v1",
                    "api_key_env": "EXAMPLE_TEST_KEY",
                    "dimensions": 2,
                    "max_attempts": 1,
                },
                "extraction": {"window_chars": 256, "request_timeout_seconds": 90},
                "quote_grounding": False,
            }
        )
    )
    output = tmp_path / "out"
    source_dir = tmp_path / "sources"
    source_dir.mkdir()
    (source_dir / "first.txt").write_text("Alice works at Acme.\n")
    (source_dir / "second.txt").write_text("Alice works at Acme.\n")
    manifest = example.run_product(
        output, mode="live", config=config, source_dir=source_dir, allow_remote=True
    )
    assert manifest["mode"] == "live" and manifest["fixture_providers"] is False
    assert len(requests) == 4
    assert len({d["document_id"] for d in manifest["documents"]}) == 2
    base = output / manifest["documents"][0]["path"]
    assert json.loads((base / "embeddings.json").read_text())["vectors"] == [[0.3, 0.7]]
    assert json.loads((base / "extraction.json").read_text())["model"] == "completion-test"
    assert (
        json.loads((base / "extraction.json").read_text())["resolved_config"]["window_chars"] == 256
    )
    assert all(
        "sentinel-test-credential" not in path.read_text() for path in output.rglob("*.json")
    )


def test_local_mode_rejects_arbitrary_documents(tmp_path):
    from create_knowledge_product import run_product

    with pytest.raises(ValueError, match="checked-in fixture corpus"):
        run_product(tmp_path / "out", source_dir=tmp_path)
    assert not (tmp_path / "out").exists()


def test_live_rejects_nested_embedding_configuration_before_capture(tmp_path, monkeypatch):
    from create_knowledge_product import run_product

    monkeypatch.setenv("COMPLETION_TEST_KEY", "synthetic-completion-credential")
    monkeypatch.delenv("UNSET_EMBEDDING_KEY", raising=False)
    config = tmp_path / "nested.json"
    config.write_text(
        json.dumps(
            {
                "completion": {
                    "model": "declared-completion",
                    "api_key_env": "COMPLETION_TEST_KEY",
                },
                "embedding": {
                    "model": "declared-embedding",
                    "api_key_env": "UNSET_EMBEDDING_KEY",
                    "embedding": {"provider": "openrouter", "api_key": "synthetic-inline-key"},
                },
            }
        )
    )
    with pytest.raises((TypeError, ValueError)):
        run_product(tmp_path / "out", mode="live", config=config, allow_remote=True)
    assert not (tmp_path / "out").exists()


def test_concurrent_build_cannot_overwrite_reserved_product(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from create_knowledge_product import run_product
    from knowledge_sources import SyncClient

    entered, release = Event(), Event()
    original = SyncClient.register

    def pause_first(self, *args, **kwargs):
        if not entered.is_set():
            entered.set()
            assert release.wait(20)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(SyncClient, "register", pause_first)
    output = tmp_path / "out"
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(run_product, output)
        try:
            assert entered.wait(20)
            with pytest.raises(ValueError, match="already in use"):
                run_product(output)
        finally:
            release.set()
        manifest = first.result(timeout=30)
    assert manifest == json.loads((output / "manifest.json").read_text())
    for artifact in manifest["artifacts"]:
        assert (
            hashlib.sha256((output / artifact["path"]).read_bytes()).hexdigest()
            == artifact["sha256"]
        )
