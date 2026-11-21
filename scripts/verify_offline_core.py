"""Run with a clean, noneditable core wheel installation and no PYTHONPATH."""

import asyncio
import importlib.metadata
import io
import json
import socket
import sys
from pathlib import Path


def denied(*args, **kwargs):
    raise AssertionError("Offline core attempted a network connection")


def main():
    socket.socket.connect = denied
    socket.socket.connect_ex = denied
    socket.create_connection = denied
    import knowledge_docs
    from knowledge_docs import DocumentClient

    assert "site-packages" in str(Path(knowledge_docs.__file__))
    client = DocumentClient()
    result = client.process(b"# Policy\n\nKeep exact evidence.", media_type="text/markdown")
    assert result.chunks.chunks and result.document.quality.status == "complete"
    batch = list(client.process_batch([b"One.", b"Two."], media_type="text/plain"))
    assert len(batch) == 2 and all(item.result for item in batch)

    async def asynchronous():
        assert (await client.aprocess(b"Async evidence.", media_type="text/plain")).chunks.chunks
        events = [event async for event in client.astream(b"Event.", media_type="text/plain")]
        assert events[-1].terminal and events[-1].stage == "complete"

    asyncio.run(asynchronous())
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    pdf = PdfWriter()
    page = pdf.add_blank_page(width=612, height=792)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
    )
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 72 720 Td (Native PDF evidence.) Tj ET")
    page[NameObject("/Contents")] = stream
    buffer = io.BytesIO()
    pdf.write(buffer)
    document = client.parse(buffer.getvalue(), media_type="application/pdf")
    assert "Native PDF evidence." in document.blocks[0].text
    assert document.evidence[0].precision == "page"
    forbidden = {
        "rdflib",
        "maplib",
        "pyoxigraph",
        "fastapi",
        "sqlalchemy",
        "temporalio",
        "torch",
        "transformers",
        "tiktoken",
        "tokenizers",
        "elasticsearch",
        "falkordb",
        "httpx",
        "chonkie",
        "chonkie-core",
        "langchain_text_splitters",
        "langchain-text-splitters",
        "langchain_core",
        "langchain-core",
        "llama_index",
        "unstructured",
        "spacy",
        "tokie",
    }
    assert not forbidden.intersection(name.split(".")[0] for name in sys.modules)
    installed = sorted(dist.metadata["Name"] for dist in importlib.metadata.distributions())
    assert not forbidden.intersection(name.lower() for name in installed)
    print(
        json.dumps(
            {
                "installed_packages": installed,
                "noneditable_core_wheel": True,
                "network_connections_blocked": True,
                "native_pdf": True,
                "sync_async_stream_batch": True,
                "enterprise_imports": False,
                "tokenizer_packages": False,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
