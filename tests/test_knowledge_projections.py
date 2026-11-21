from test_knowledge_runtime import request, runtime

from knowledge_docs.runtime.extensions import RuntimeAdapters


class Projection:
    def __init__(self, name):
        self.index, self.rows, self.sealed = name, {}, False

    def initialize(self):
        return self

    def index_records(self, items, *, vectors=None):
        assert not self.sealed
        self.rows.update({r["record_id"]: r for r in items})
        return {"indexed": len(items)}

    def search(self, query, **kwargs):
        rows = [r for r in self.rows.values() if query.casefold() in r["text"].casefold()]
        return {
            "hits": rows[: kwargs["limit"]],
            "complete": len(rows) <= kwargs["limit"],
            "mode": "bm25",
        }

    def delete_ids(self, ids):
        for id in ids:
            self.rows.pop(id, None)

    def seal(self):
        self.sealed = True

    def is_sealed(self):
        return self.sealed


def test_memory_projection_is_not_an_authoritative_reader(tmp_path):
    from knowledge_docs.runtime.knowledge_projections import KnowledgeProjections

    service, _, actor = runtime(tmp_path)
    indices = {}

    def factory(name, dimensions):
        return indices.setdefault(name, Projection(name))

    service.adapters = RuntimeAdapters(
        graph_factory=service.adapters.graph_factory, knowledge_search_factory=factory
    )
    projections = KnowledgeProjections(service)
    saved = service.save_memory(request(), actor)
    projections.index_memory(saved, actor)
    result = projections.memory_candidates("EUR", actor, limit=20)
    assert result["hits"][0]["logical_id"] == saved.id
    updated = service.update_memory(
        saved.id,
        request(content="Use EUR for reports", idempotency_key="two", expected_version=1),
        actor,
    )
    current = service.search_memory({"query": "EUR"}, actor)
    assert [m.record_id for m in current["items"]] == [updated.record_id]
    service.delete_memory(saved.id, actor)
    # Stale index rows are candidates only; authoritative tombstone wins.
    assert service.search_memory({"query": "EUR"}, actor)["items"] == []
    projections.purge_memory(
        [saved.record_id, updated.record_id], actor, workspace_id=saved.workspace_id
    )
    assert projections.memory_candidates("EUR", actor, limit=20)["hits"] == []


def test_purge_uses_captured_workspace_after_host_workspace_changes(tmp_path):
    from knowledge_docs.runtime.knowledge_projections import KnowledgeProjections
    from knowledge_docs.runtime.memory_purge import MemoryPurge

    service, _, actor = runtime(tmp_path)
    indices = {}

    def factory(name, dimensions):
        return indices.setdefault(name, Projection(name))

    service.adapters = RuntimeAdapters(
        graph_factory=service.adapters.graph_factory, knowledge_search_factory=factory
    )
    original = service.context
    selected = "a"
    service.context = lambda *args, **kwargs: original(*args, **kwargs).model_copy(
        update={"workspace_id": selected}
    )
    saved = service.save_memory(request(), actor)
    old_index = KnowledgeProjections(service).memory_index(actor)
    service.delete_memory(saved.id, actor)
    selected = "b"
    assert MemoryPurge(service).purge(saved.id, actor)["live_stores"] == "complete"
    assert saved.record_id not in old_index.rows
