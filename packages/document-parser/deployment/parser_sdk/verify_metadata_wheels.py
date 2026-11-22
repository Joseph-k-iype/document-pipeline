"""Run with an isolated Python containing only the installed SDK wheels and core deps."""

import importlib.abc
import json
import socket
import sys
from datetime import UTC, datetime


def main():
    blocked = (
        "knowledge_docs",
        "entity_extract",
        "sqlalchemy",
        "httpx",
        "torch",
        "transformers",
        "tokenizers",
        "tiktoken",
    )

    class ImportGuard(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path=None, target=None):
            if any(fullname == p or fullname.startswith(p + ".") for p in blocked):
                raise AssertionError("Unexpected runtime/optional import: " + fullname)

    def no_network(*args, **kwargs):
        raise AssertionError("Unexpected network discovery")

    sys.meta_path.insert(0, ImportGuard())
    socket.create_connection = no_network
    import chunk_embed as ce
    import document_parser as dp
    from chunk_embed.exporters import to_openlineage_events
    from document_parser.lineage import trace_lineage

    for name in ("UserFeedback", "Interaction", "RunIssue", "StoreKeyMap", "DocumentSection"):
        assert getattr(ce, name) is getattr(dp, name)
    result = dp.DocumentPipeline().process(
        b"Keep invoices for seven years.", media_type="text/plain"
    )
    chunk = result.chunking.chunk_set.chunks[0]
    answer = dp.LineageReference(
        scope="host", namespace="wheel-smoke", kind="answer", identity="42"
    )
    turn = dp.Interaction(
        id="turn",
        session_ref="session",
        role="assistant",
        occurred_at=datetime.now(UTC),
        consumed=(dp.LineageReference(kind="chunk", identity=chunk.chunk_id),),
        produced=(answer,),
    )
    feedback = dp.UserFeedback(
        targets=(answer,),
        interaction_ref=dp.LineageReference(kind="interaction", identity=turn.id),
        signal="rating",
        rating_value=4,
        rating_scheme_ref="five-stars",
    )
    mapping = dp.StoreKeyMap(
        target=answer,
        store_ref="index",
        namespace="answers",
        key="protected-key",
        storage_version="v9",
    )
    attached = dp.attach_metadata(result.provenance, turn, feedback, mapping)
    assert attached.schema_version == "1.2"
    assert attached.context.parent_run_id == result.provenance.context.run_id
    assert attached.completeness == result.provenance.completeness == "partial"
    assert dp.ProvenanceBundle.model_validate_json(attached.model_dump_json()) == attached
    upstream = trace_lineage(attached, feedback.id, direction="upstream", max_depth=20)
    assert result.provenance.source_records[0].id in upstream["node_ids"]
    exported = to_openlineage_events(attached, include_metadata_summary=True)
    assert "protected-key" not in json.dumps(exported)
    assert not any(p in sys.modules for p in (*blocked, "opentelemetry"))
    print(
        json.dumps(
            {
                "wheel_smoke": "passed",
                "schema": attached.schema_version,
                "upstream_nodes": len(upstream["node_ids"]),
                "optional_runtime_imports": 0,
            }
        )
    )


if __name__ == "__main__":
    main()
