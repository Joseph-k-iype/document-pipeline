"""Injected execution adapters must pass the runtime's acceptance contract."""

import pytest
from postgres_test_support import postgres_test_url

from knowledge_docs import DocumentClient
from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
from knowledge_docs.runtime.extensions import RuntimeAdapters
from knowledge_docs.runtime.security import Principal


def corrupt_result(result, defect):
    if defect == "source_identity":
        document = result.document.model_copy(
            update={"source": result.document.source.model_copy(update={"sha256": "0" * 64})}
        )
        return result.model_copy(update={"document": document})
    if defect == "producer_version":
        return result.model_copy(
            update={
                "document": result.document.model_copy(
                    update={"parser_version": "fabricated-version"}
                )
            }
        )
    if defect == "chunk_generation":
        return result.model_copy(
            update={
                "chunks": result.chunks.model_copy(
                    update={"document_generation_id": "different-generation"}
                )
            }
        )
    first, *rest = result.chunks.chunks
    if defect == "chunk_span":
        span, *other_spans = first.spans
        first = first.model_copy(
            update={"spans": [span.model_copy(update={"end": span.end + 1000}), *other_spans]}
        )
    elif defect == "native_sizes":
        first = first.model_copy(update={"char_count": first.char_count + 1})
    else:
        raise AssertionError(f"Unknown test defect {defect}")
    return result.model_copy(
        update={"chunks": result.chunks.model_copy(update={"chunks": [first, *rest]})}
    )


@pytest.mark.parametrize(
    "defect",
    ["source_identity", "producer_version", "chunk_generation", "chunk_span", "native_sizes"],
)
def test_injected_executor_invalid_parse_or_chunks_never_reach_acceptance(tmp_path, defect):
    class Executor:
        calls = 0
        returned = None

        def process(self, payload, *, timeout_seconds, **kwargs):
            self.calls += 1
            self.returned = corrupt_result(DocumentClient().process(payload, **kwargs), defect)
            return self.returned

    executor = Executor()
    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime")),
        adapters=RuntimeAdapters(executor=executor),
    )
    actor = Principal(tenant_id="t", actor_id="curator", roles=["curator"])
    submitted = runtime.submit_files(
        [("source.txt", "text/plain", "Native Unicode evidence: café 日本語.".encode())], actor
    )[0]
    runtime.run_pending()
    job = runtime._get("job", submitted["id"], actor)["payload"]
    assert executor.calls == 1 and executor.returned is not None
    assert job["state"] == "failed" and job["error"]["code"] == "evidence_integrity"
    assert runtime.ledger.get("document", submitted["document_id"], tenant="t") is None
    assert runtime.ledger.list("artifact", tenant="t") == []
    assert runtime.ledger.list("processing_generation", tenant="t") == []
    assert runtime.ledger.list("candidates", tenant="t") == []


def test_injected_executor_valid_result_can_be_accepted(tmp_path):
    class Executor:
        calls = 0

        def process(self, payload, *, timeout_seconds, **kwargs):
            self.calls += 1
            return DocumentClient().process(payload, **kwargs)

    executor = Executor()
    runtime = DocumentRuntime(
        RuntimeSettings(data_dir=tmp_path, database_url=postgres_test_url("runtime")),
        adapters=RuntimeAdapters(executor=executor),
    )
    actor = Principal(tenant_id="t", actor_id="curator", roles=["curator"])
    submitted = runtime.submit_files(
        [("valid.txt", "text/plain", b"Valid injected evidence.")], actor
    )[0]
    runtime.run_pending()
    assert executor.calls == 1
    assert runtime._get("job", submitted["id"], actor)["payload"]["state"] == "complete"
    assert (
        runtime._get("document", submitted["document_id"], actor)["payload"]["status"] == "complete"
    )
    assert len(runtime.ledger.list("artifact", tenant="t")) == 2
    assert len(runtime.ledger.list("processing_generation", tenant="t")) == 1
