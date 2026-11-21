import pytest
from postgres_test_support import postgres_test_url

from knowledge_docs.errors import CapabilityUnavailableError, ConflictError
from knowledge_docs.identity import digest
from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
from knowledge_docs.runtime.extensions import RuntimeAdapters
from knowledge_docs.runtime.security import Principal


class RecordGraph:
    def __init__(self, name):
        self.name, self.revision, self.values, self.markers = name, 0, {}, {}

    def exists(self):
        return True

    def initialize(self):
        return self

    def head(self):
        return {"revision": self.revision, "state": "draft"}

    def marker(self, operation_id):
        return self.markers.get(operation_id)

    def apply(self, operation):
        if operation.operation_id in self.markers:
            assert self.markers[operation.operation_id]["checksum"] == digest(operation)
            return self.markers[operation.operation_id]
        assert operation.expected_revision == self.revision
        for record in operation.records or []:
            assert record.id not in self.values
            self.values[record.id] = record.model_dump()
        for record_id in operation.purge_record_ids or []:
            self.values.pop(record_id)
        self.revision += 1
        marker = {
            "operation_id": operation.operation_id,
            "checksum": digest(operation),
            "revision": self.revision,
        }
        self.markers[operation.operation_id] = marker
        return marker

    def records_by_ids(self, ids):
        return [self.values[k] for k in ids if k in self.values]

    def records_page(self, *, kinds, cursor=None, limit=200):
        items = [v for v in self.values.values() if v["kind"] in kinds]
        return {"items": items[:limit], "complete": len(items) <= limit, "next_cursor": None}


def runtime(tmp_path, *, enabled=True):
    graphs = {}

    def factory(name):
        return graphs.setdefault(name, RecordGraph(name))

    settings = RuntimeSettings(
        data_dir=tmp_path, memory_enabled=enabled, database_url=postgres_test_url("runtime")
    )
    service = DocumentRuntime(settings, adapters=RuntimeAdapters(graph_factory=factory))
    return service, graphs, Principal(tenant_id="t", actor_id="alice", roles=["operator"])


def request(**overrides):
    return {"content": "Use EUR", "explicit_capture": True, "idempotency_key": "one", **overrides}


def test_disabled_memory_never_captures(tmp_path):
    service, graphs, actor = runtime(tmp_path, enabled=False)
    with pytest.raises(CapabilityUnavailableError):
        service.save_memory(request(), actor)
    assert not graphs


def test_memory_is_private_idempotent_versioned_and_deletable(tmp_path):
    service, graphs, actor = runtime(tmp_path)
    saved = service.save_memory(request(), actor)
    assert saved == service.save_memory(request(), actor)
    assert saved.retention == "until_deleted"
    assert saved.owner_id == "alice"
    with pytest.raises(ConflictError):
        service.save_memory(request(content="Use USD"), actor)
    bob = Principal(tenant_id="t", actor_id="bob", roles=["viewer"])
    assert service.search_memory({}, bob)["items"] == []
    changed = service.update_memory(
        saved.id, request(content="Use USD", idempotency_key="two", expected_version=1), actor
    )
    assert changed.version == 2
    assert len(service.memory_history(saved.id, actor)["items"]) == 2
    assert service.delete_memory(saved.id, actor)["state"] == "deleted"
    assert service.search_memory({}, actor)["items"] == []
    assert service.memory_history(saved.id, actor)["items"] == []
    # A restored stale graph cannot override the durable delete control.
    assert any(graph.values for graph in graphs.values())
    assert service.search_memory({}, actor)["items"] == []


def test_source_revocation_also_hides_saved_memory(tmp_path):
    service, _, actor = runtime(tmp_path)
    service.authorization.set_acl("source", tenant="t", readers=["alice"])
    service.save_memory(request(document_ids=["source"]), actor)
    assert len(service.search_memory({}, actor)["items"]) == 1
    service.authorization.set_acl("source", tenant="t", readers=[])
    assert service.search_memory({}, actor)["items"] == []
    # Ownership still permits erasure without disclosing revoked source text.
    memory_id = next(service._iter_records("memory_head", actor))["id"]
    assert service.delete_memory(memory_id, actor)["state"] == "deleted"


def test_context_packer_never_truncates_qualifiers_or_unicode(tmp_path):
    from knowledge_docs.intelligence.context import pack_context
    from knowledge_docs.knowledge import ContextItem

    item = ContextItem(
        id="a",
        kind="assertion",
        text="Acme may acquire Beta 界",
        version="v",
        state="human_verified",
    )
    packed, omitted, chars, size = pack_context([item], max_codepoints=10000, max_utf8_bytes=4)
    assert packed == []
    assert omitted == ["native_context_budget"]
    assert chars == size == 2  # the empty JSON list
