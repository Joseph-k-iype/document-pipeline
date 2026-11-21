import asyncio
import json
import subprocess
import sys

import pytest


def test_core_import_does_not_load_enterprise_dependencies():
    script = "import knowledge_docs, sys; print(','.join(sorted(sys.modules)))"
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    )
    for module in (
        "rdflib",
        "fastapi",
        "sqlalchemy",
        "temporalio",
        "torch",
        "elasticsearch",
        "maplib",
        "pyoxigraph",
        "langchain_text_splitters",
        "chonkie",
        "llama_index",
        "unstructured",
        "tiktoken",
        "tokenizers",
        "transformers",
        "spacy",
        "nltk",
    ):
        assert module not in result.stdout.split(",")


def test_text_process_is_stable_and_has_exact_source_evidence():
    from knowledge_docs import DocumentClient

    client = DocumentClient()
    first = client.process(
        b"# Incident policy\n\nProviders must notify within 24 hours.\n\nExcept for outages.",
        media_type="text/markdown",
    )
    second = client.process(
        b"# Incident policy\n\nProviders must notify within 24 hours.\n\nExcept for outages.",
        media_type="text/markdown",
    )
    assert first.document.generation_id == second.document.generation_id
    assert [c.chunk_id for c in first.chunks.chunks] == [c.chunk_id for c in second.chunks.chunks]
    assert first.document.blocks[0].text == "Incident policy"
    assert first.chunks.chunks
    assert all(c.evidence_refs for c in first.chunks.chunks)
    assert json.loads(client.export(first, "json"))["document"]["schema_version"] == "1.0"


def test_async_and_stream_have_terminal_status():
    from knowledge_docs import DocumentClient

    async def run():
        async with DocumentClient() as client:
            result = await client.aprocess(b"A policy paragraph.", media_type="text/plain")
            events = [
                e async for e in client.astream(b"A policy paragraph.", media_type="text/plain")
            ]
            assert result.document.quality.status == "complete"
            assert events[-1].stage == "complete"
            assert sum(e.terminal for e in events) == 1

    asyncio.run(run())


def test_source_limits_and_unknown_format_are_typed():
    from knowledge_docs import DocumentClient, ParseOptions
    from knowledge_docs.errors import ResourceLimitError, UnsupportedFormatError

    with pytest.raises(ResourceLimitError):
        DocumentClient().parse(
            b"too much", options=ParseOptions(max_source_bytes=2), media_type="text/plain"
        )
    with pytest.raises(UnsupportedFormatError):
        DocumentClient().parse(b"\x00\x01\x02", media_type="application/octet-stream")


def test_pdf_source_produces_page_precision_not_fabricated_boxes(tmp_path):
    from reportlab.pdfgen.canvas import Canvas

    from knowledge_docs import DocumentClient

    path = tmp_path / "policy.pdf"
    canvas = Canvas(str(path))
    canvas.drawString(50, 700, "Providers must notify within 24 hours.")
    canvas.showPage()
    canvas.save()
    doc = DocumentClient().parse(path)
    assert doc.pages[0].page_number == 1
    assert "24 hours" in doc.blocks[0].text
    assert doc.evidence[0].precision == "page"
    assert doc.evidence[0].bbox is None


def test_cli_process_and_validate(tmp_path):
    source = tmp_path / "policy.txt"
    source.write_text("An evidence-backed policy.")
    result = subprocess.run(
        [sys.executable, "-m", "knowledge_docs.cli", "process", str(source)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    artifact = json.loads(result.stdout)
    assert artifact["chunks"]["chunks"][0]["display_text"] == "An evidence-backed policy."


def test_generation_identity_includes_access_identity_and_policy_context():
    from knowledge_docs import DocumentClient, ProcessingContext

    client = DocumentClient()
    contexts = [
        ProcessingContext(tenant_id="a", workspace_id="w", source_policy_ref="policy:1"),
        ProcessingContext(tenant_id="b", workspace_id="w", source_policy_ref="policy:1"),
        ProcessingContext(tenant_id="a", workspace_id="w", source_policy_ref="policy:2"),
    ]
    documents = [
        client.parse(
            b"Same source bytes.",
            media_type="text/plain",
            document_id="logical-document",
            context=context,
        )
        for context in contexts
    ]
    assert len({d.source.sha256 for d in documents}) == 1
    assert len({d.generation_id for d in documents}) == 3


def test_stream_capture_reads_in_bounded_buffers_instead_of_preallocating_source_limit():
    import io

    from knowledge_docs import DocumentClient

    class Stream(io.BytesIO):
        def read(self, size=-1):
            assert 0 < size <= 65536
            return super().read(size)

    assert (
        DocumentClient()
        .process(Stream(b"Small source."), media_type="text/plain")
        .document.blocks[0]
        .text
        == "Small source."
    )


@pytest.mark.parametrize("corruption", ["checksum", "size"])
def test_artifact_reference_rejects_reader_bytes_outside_committed_manifest(corruption):
    from hashlib import sha256
    from types import SimpleNamespace

    from knowledge_docs import DocumentClient
    from knowledge_docs.errors import EvidenceIntegrityError

    payload = b"Original evidence."
    ref = SimpleNamespace(
        key="source",
        sha256=sha256(payload).hexdigest(),
        size=len(payload),
        content_type="text/plain",
    )

    class Reader:
        def get(self, reference):
            return b"Modified evidence." if corruption == "checksum" else payload

    if corruption == "size":
        ref.size += 1
    with pytest.raises(EvidenceIntegrityError):
        DocumentClient(artifact_reader=Reader()).parse(ref)


def test_artifact_reference_verified_reader_preserves_source_identity():
    from hashlib import sha256
    from types import SimpleNamespace

    from knowledge_docs import DocumentClient

    payload = b"Original evidence."
    ref = SimpleNamespace(
        key="source",
        sha256=sha256(payload).hexdigest(),
        size=len(payload),
        content_type="text/plain",
    )

    class Reader:
        def get(self, reference):
            return payload

    document = DocumentClient(artifact_reader=Reader()).parse(ref)
    assert document.source.sha256 == ref.sha256
    assert document.source.byte_size == ref.size


def test_compact_crlf_markdown_preserves_section_boundaries_and_exact_unicode_evidence():
    from knowledge_docs import DocumentClient

    text = "# Payment controls\r\nInvoice 合同 within thirty days.\r\n\r\n## Exceptions\r\nExcept during an outage."
    doc = DocumentClient().parse(text.encode(), media_type="text/markdown")
    assert [block.type for block in doc.blocks] == ["heading", "paragraph", "heading", "paragraph"]
    assert [block.text for block in doc.blocks] == [
        "Payment controls",
        "Invoice 合同 within thirty days.",
        "Exceptions",
        "Except during an outage.",
    ]
    assert doc.blocks[-1].section_path == ["Payment controls", "Exceptions"]
    for block in doc.blocks:
        evidence = next(item for item in doc.evidence if item.evidence_id == block.evidence_refs[0])
        assert text[evidence.start : evidence.end] == block.text


def test_markdown_code_fences_do_not_manufacture_sections_from_quoted_headings():
    from knowledge_docs import DocumentClient

    text = "# Policy\nApply the policy.\n\n```text\n# This is quoted source code\n\nKeep this line in the code block.\n```\n\n## Review\nReview annually."
    doc = DocumentClient().parse(text.encode(), media_type="text/markdown")
    assert [block.text for block in doc.blocks if block.type == "heading"] == ["Policy", "Review"]
    assert any(
        "# This is quoted source code\n\nKeep this line" in block.text for block in doc.blocks
    )
