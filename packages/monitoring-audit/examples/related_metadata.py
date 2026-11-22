"""Offline host attachment after parse/chunk processing; no host storage writes."""

from datetime import UTC, datetime

from document_parser import (
    DocumentPipeline,
    Interaction,
    LineageReference,
    StoreKeyMap,
    UserFeedback,
    attach_metadata,
)
from document_parser.lineage import trace_lineage


def main():
    result = DocumentPipeline().process(b"Keep invoices for seven years.", media_type="text/plain")
    chunk = result.chunking.chunk_set.chunks[0]
    answer = LineageReference(
        scope="host", namespace="example-app", kind="answer", identity="answer-42", version="v1"
    )
    turn = Interaction(
        id="turn-42",
        session_ref="session-7",
        role="assistant",
        occurred_at=datetime.now(UTC),
        consumed=(LineageReference(kind="chunk", identity=chunk.chunk_id),),
        produced=(answer,),
    )
    feedback = UserFeedback(
        targets=(answer,),
        interaction_ref=LineageReference(kind="interaction", identity=turn.id),
        signal="rating",
        rating_value=4,
        rating_scheme_ref="five-stars-v1",
    )
    mapping = StoreKeyMap(
        target=answer,
        store_ref="example-search",
        namespace="answers",
        key="answer-42",
        storage_version="object-version-9",
    )
    attached = attach_metadata(result.provenance, turn, feedback, mapping)
    upstream = trace_lineage(attached, feedback.id, direction="upstream", max_depth=20)
    print(f"schema={attached.schema_version} producer={attached.context.parent_run_id}")
    print(f"feedback={len(attached.user_feedback)} upstream_nodes={len(upstream['node_ids'])}")


if __name__ == "__main__":
    main()
