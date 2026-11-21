import json

import pytest
from test_disclosure import runtime_fixture

from knowledge_docs.intelligence.openrouter import Completion


def test_partial_extraction_can_retry_without_parse_or_accepted_window_calls(tmp_path):
    runtime, model, actor, job = runtime_fixture(tmp_path)
    row = runtime._get("job", job["id"], actor)
    source = runtime.artifacts.put(
        ("A" * 10000 + "B" * 10000 + "C" * 10000).encode(),
        tenant_id=actor.tenant_id,
        kind="sources",
        content_type="text/plain",
    )
    runtime._save("job", job["id"], {**row["payload"], "source": source.model_dump()}, actor)
    failed = True
    calls = []

    async def complete(system, user, schema, *, context):
        text = json.loads(user)["blocks"][0]["text"]
        calls.append(text)
        if failed and "B" in text:
            raise ConnectionError("Transient provider failure")
        return Completion(content={"entities": [], "assertions": []}, model="fake")

    model.complete_json = complete
    runtime.run_pending()
    old = runtime._get("job", job["id"], actor)["payload"]
    assert old["state"] == "failed" and old["error"]["code"] == "partial_extraction"
    metadata = runtime._get("document", job["document_id"], actor)["payload"]
    assert metadata["status"] == "partial" and metadata["extraction_state"] == "partial"
    failed_windows = sum(item["state"] == "failed" for item in metadata["window_manifest"])
    assert failed_windows and runtime.ledger.list("extraction", tenant=actor.tenant_id) == []
    initial_calls = len(calls)
    failed = False
    runtime.executor.process = lambda *a, **k: pytest.fail("Partial retry parsed source again")
    retry = runtime.retry_job(job["id"], actor)
    runtime.run_pending()
    assert runtime._get("job", retry["id"], actor)["payload"]["state"] == "complete"
    assert runtime._get("document", job["document_id"], actor)["payload"]["status"] == "complete"
    assert len(calls) - initial_calls == failed_windows
