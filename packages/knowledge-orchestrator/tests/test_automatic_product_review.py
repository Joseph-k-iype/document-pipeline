"""Turnkey automatic review must run before product success or acknowledgement."""

import json

import pytest


def _clients():
    from chunk_embed import ChunkingClient, EmbeddingClient, GovernancePolicy
    from document_parser import ParserClient
    from entity_extract import ExtractionClient
    from knowledge_orchestrator.products import ProductClients
    from knowledge_product_fixtures import FixtureCompletion, FixtureEmbeddings

    return ProductClients(
        ParserClient(),
        ChunkingClient(),
        EmbeddingClient(
            {
                "provider": "gateway",
                "base_url": "http://localhost/fixture",
                "model": "fixture-embedding-v1",
                "dimensions": 8,
            },
            provider=FixtureEmbeddings(),
            policy=GovernancePolicy(remote_processing_consent=True),
        ),
        ExtractionClient({"strategy": "llm_joint"}, provider=FixtureCompletion()),
    )


class Reviewer:
    capabilities = {"provider": "fixture", "model": "review-fixture", "remote": False}

    async def complete_json(self, system, user, schema, **kwargs):
        from entity_extract.providers import Completion

        p = json.loads(user)
        if p["stage"] in ("review_entities", "review_claims"):
            content = {
                "decisions": [
                    {
                        "id": i["id"],
                        "action": "retain",
                        "reason": "Fixture decision.",
                        "replacement_kind": None,
                    }
                    for i in p["items"]
                ]
            }
        elif p["stage"] == "review_coverage":
            content = {"unit_ids": list(p["units"]), "entities": []}
        else:
            content = {"issues": []}
        return Completion(content, "review-fixture", {"total_tokens": 1})


def _config():
    return {
        "completion": {"model": "review-fixture"},
        "embedding": {"model": "fixture-embedding-v1", "api_key_env": "UNUSED"},
        "automatic_review": {},
    }


def test_product_automatically_exports_and_loads_reviewed_knowledge(tmp_path, monkeypatch):
    from create_knowledge_product import CORPUS
    from knowledge_orchestrator.products import (
        automatic_review,
        create_product,
        load_product_extractions,
        verify_product,
    )

    monkeypatch.setattr(automatic_review, "HTTPCompletionProvider", lambda **kwargs: Reviewer())
    out = tmp_path / "reviewed"
    m = create_product(CORPUS, out, config=_config(), clients=_clients(), allow_remote=True)
    assert m["automatic_review"] == "automatic-review.json"
    assert m["documents"][0]["knowledge_view"]
    effective = load_product_extractions(out)[0]
    assert len(effective.assertions) == 1
    assert all(a.predicate_uri.endswith(":reports-source-statement") for a in effective.assertions)
    report = verify_product(out)
    assert report["review"]["documents"][0]["added_claims"] == 1
    calls = json.loads((out / "automatic-review.json").read_text())["documents"][0][
        "provider_calls"
    ]
    assert {c["stage"] for c in calls} == {
        "review_entities",
        "review_claims",
        "review_coverage",
        "review_conflicts",
    }


def test_automatic_review_failure_cannot_publish_or_acknowledge(tmp_path, monkeypatch):
    from create_knowledge_product import CORPUS
    from knowledge_orchestrator.products import automatic_review, create_product
    from knowledge_sources import SyncClient

    acks = []
    monkeypatch.setattr(SyncClient, "acknowledge", lambda *args, **kwargs: acks.append(args))

    class Broken(Reviewer):
        async def complete_json(self, *args, **kwargs):
            raise RuntimeError("Fixture provider failure")

    monkeypatch.setattr(automatic_review, "HTTPCompletionProvider", lambda **kwargs: Broken())
    out = tmp_path / "failure"
    with pytest.raises(ValueError, match="review failed"):
        create_product(CORPUS, out, config=_config(), clients=_clients(), allow_remote=True)
    assert not (out / "manifest.json").exists()
    assert not acks


def test_verifier_replays_automatic_decisions_and_rejects_rehashed_trace_corruption(
    tmp_path, monkeypatch
):
    import hashlib

    from create_knowledge_product import CORPUS
    from knowledge_orchestrator.products import automatic_review, create_product, verify_product

    monkeypatch.setattr(automatic_review, "HTTPCompletionProvider", lambda **kwargs: Reviewer())
    out = tmp_path / "reviewed"
    manifest = create_product(CORPUS, out, config=_config(), clients=_clients(), allow_remote=True)
    path = out / "automatic-review.json"
    trace = json.loads(path.read_text())
    trace["documents"][0]["provider_calls"][0]["response"] = {"decisions": []}
    path.write_text(json.dumps(trace))
    for artifact in manifest["artifacts"]:
        if artifact["path"] == "automatic-review.json":
            artifact["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    (out / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="review"):
        verify_product(out)


def test_product_ocr_warning_is_reviewed_but_parser_errors_still_block(tmp_path, monkeypatch):
    import io
    import shutil
    import sys

    fitz = pytest.importorskip("pymupdf")
    if not shutil.which("tesseract") or sys.platform != "darwin":
        pytest.skip("Configured native layout/OCR sandbox and local traineddata required")
    from document_parser import ParserClient
    from entity_extract import ExtractionClient
    from entity_extract.providers import Completion
    from knowledge_orchestrator.products import automatic_review, create_product, verify_product
    from knowledge_product_fixtures import FixtureCompletion
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    image_pdf = io.BytesIO()
    c = canvas.Canvas(image_pdf, pagesize=(500, 100))
    c.setFont("Helvetica", 20)
    c.drawString(10, 45, "Image evidence for review.")
    c.save()
    image_source = fitz.open(stream=image_pdf.getvalue(), filetype="pdf")
    image = image_source[0].get_pixmap(matrix=fitz.Matrix(2, 2)).tobytes("png")
    image_source.close()
    source = tmp_path / "documents"
    source.mkdir()
    c = canvas.Canvas(str(source / "document.pdf"))
    c.drawString(50, 780, "Alice works at Acme.")
    c.drawImage(ImageReader(io.BytesIO(image)), 50, 500, width=500, height=100)
    c.save()

    class NativeAndImage(FixtureCompletion):
        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            selected = [b for b in p["blocks"] if b["text"].strip() == "Alice works at Acme."]
            if not selected:
                return Completion({"entities": [], "assertions": []}, "fixture-extraction-v1", {})
            return await super().complete_json(
                system, json.dumps({**p, "blocks": selected}), schema, **kwargs
            )

    clients = _clients()
    parser = ParserClient(
        {
            "engine": "pymupdf",
            "strategy": "layout",
            "profiles": [{"engine": "pymupdf"}],
            "require_qualified": False,
            "allow_partial": True,
            "ocr_images": True,
        }
    )
    clients = type(clients)(
        parser,
        clients.chunking,
        clients.embeddings,
        ExtractionClient({"strategy": "llm_joint"}, provider=NativeAndImage()),
    )
    monkeypatch.setattr(automatic_review, "HTTPCompletionProvider", lambda **kwargs: Reviewer())
    out = tmp_path / "product"
    manifest = create_product(source, out, config=_config(), clients=clients, allow_remote=True)
    checked = verify_product(out, source_dir=source)
    assert checked["review"]["documents"][0]["source_issues"] >= 1
    assert manifest["documents"][0]["knowledge_view"]
    assert any(
        e["event_name"] == "semantic_review.call.completed"
        for e in json.loads((out / "observations.json").read_text())
    )
    from knowledge_orchestrator.adapters import SourceRichChunkingResult
    from knowledge_orchestrator.products.builder import reviewable_source_evaluation

    chunk_path = out / manifest["documents"][0]["path"] / "chunks.json"
    chunked = SourceRichChunkingResult.model_validate_json(chunk_path.read_text())
    broken = chunked.model_copy(
        update={"source_findings": ({"code": "missing_content", "severity": "error"},)}
    )
    assert not reviewable_source_evaluation(broken, context=None, config={}).eligible


def test_model_consistency_comments_remain_candidates_and_replay_never_calls_providers(
    tmp_path, monkeypatch
):
    from create_knowledge_product import CORPUS
    from entity_extract.providers import Completion
    from knowledge_orchestrator.products import (
        automatic_review,
        create_product,
        replay_product_review,
        verify_product,
    )
    from knowledge_sources import SyncClient

    class WrongComment(Reviewer):
        async def complete_json(self, system, user, schema, **kwargs):
            p = json.loads(user)
            if p["stage"] == "review_conflicts":
                return Completion(
                    {
                        "issues": [
                            {
                                "unit_ids": list(p["units"])[:1],
                                "description": "An invented arithmetic explanation is not a measured source issue.",
                            }
                        ]
                    },
                    "review-fixture",
                    {},
                )
            if p["stage"] == "adjudicate_conflicts":
                return Completion(
                    {
                        "judgments": [
                            {
                                "id": i["id"],
                                "status": "incompatible",
                                "reason": "A rubber stamp cannot certify its own comment.",
                            }
                            for i in p["items"]
                        ]
                    },
                    "review-fixture",
                    {},
                )
            return await super().complete_json(system, user, schema, **kwargs)

    monkeypatch.setattr(automatic_review, "HTTPCompletionProvider", lambda **kwargs: WrongComment())
    original = tmp_path / "original"
    create_product(CORPUS, original, config=_config(), clients=_clients(), allow_remote=True)
    trace = json.loads((original / "automatic-review.json").read_text())
    assert trace["issue_policy"] == "source-observations-v1"
    assert any(
        c["stage"] == "adjudicate_conflicts" for c in trace["documents"][0]["provider_calls"]
    )
    assert not json.loads((original / "semantic-review.json").read_text())["documents"][0][
        "source_issues"
    ]

    def forbidden(*args, **kwargs):
        raise AssertionError("Replay cannot call a provider or acknowledge a source again")

    monkeypatch.setattr(automatic_review, "HTTPCompletionProvider", forbidden)
    monkeypatch.setattr(SyncClient, "acknowledge", forbidden)
    output = tmp_path / "replayed"
    replay_product_review(original, output)
    assert verify_product(output)["status"] == "verified"
    recorded = json.loads((output / "automatic-review.json").read_text())
    assert recorded["documents"] == trace["documents"]
