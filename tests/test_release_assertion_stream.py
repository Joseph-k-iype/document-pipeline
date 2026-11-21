import pytest
from test_disclosure import runtime_fixture

from knowledge_docs.errors import ValidationFailure


def test_release_stream_visits_all_pages_without_materializing_entities(tmp_path):
    runtime, _, actor, job = runtime_fixture(tmp_path)
    runtime.run_pending()

    class Graph:
        calls = []

        def head(self):
            return {"revision": 7, "state": "sealed"}

        def assertions_page(self, *, states, cursor, limit):
            self.calls.append(cursor)
            start = int(cursor or 0)
            end = min(start + limit, 401)
            return dict(
                items=[
                    dict(id=f"{i:06}", document_ids=[job["document_id"]]) for i in range(start, end)
                ],
                complete=end == 401,
                next_cursor=str(end) if end < 401 else None,
            )

        def raw_entities(self):
            pytest.fail("Release staging materialized the whole entity graph")

    graph = Graph()
    batches = runtime._release_assertion_batches(
        graph, actor, document_ids=[job["document_id"]], expected_revision=7
    )
    assert [a["id"] for batch in batches for a in batch] == [f"{i:06}" for i in range(401)]
    assert graph.calls == [None, "200", "400"]


def test_release_stream_rejects_support_outside_frozen_manifest(tmp_path):
    runtime, _, actor, job = runtime_fixture(tmp_path)
    runtime.run_pending()

    class Graph:
        def head(self):
            return {"revision": 7, "state": "sealed"}

        def assertions_page(self, **kwargs):
            return dict(
                items=[dict(id="a", document_ids=["missing-source"])],
                complete=True,
                next_cursor=None,
            )

    with pytest.raises(ValidationFailure, match="every source"):
        list(
            runtime._release_assertion_batches(
                Graph(), actor, document_ids=[job["document_id"]], expected_revision=7
            )
        )
