import copy
import re

import pytest
from postgres_test_support import postgres_projection_engine
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from test_disclosure import runtime_fixture

from knowledge_docs.errors import ValidationFailure
from knowledge_docs.runtime.projections import ProjectionAccumulator


class Search:
    def __init__(self, *, corrupt=False):
        self.rows, self.sealed, self.corrupt = [], False, corrupt

    def initialize(self):
        return self

    def index_chunks(self, rows, **kwargs):
        self.rows.extend(copy.deepcopy(rows))
        if self.corrupt:
            self.rows[-1]["text"] = "same count, substituted content"
        return {"indexed": len(rows)}

    def refresh(self):
        pass

    def count(self):
        return len(self.rows)

    def is_sealed(self):
        return self.sealed

    def seal(self):
        self.sealed = True

    def projection_fingerprint(self, **kwargs):
        with ProjectionAccumulator(engine=postgres_projection_engine()) as expected:
            expected.add_rows(self.rows)
            return expected.finish()


class Graph:
    def head(self):
        return {"revision": 0, "state": "sealed"}


def setup_release(tmp_path, *, corrupt=False):
    runtime, model, actor, job = runtime_fixture(tmp_path)
    runtime.run_pending()
    metadata = runtime._get("document", job["document_id"], actor)["payload"]
    search = Search(corrupt=corrupt)
    runtime._search = lambda *a, **k: search
    release = dict(
        id="r",
        index="i",
        state="building",
        graph_revision=0,
        embedding_dimensions=None,
        embedding_model=None,
        documents=[metadata],
        ontology_version_id=None,
        validation_receipt={"conforms": True, "shacl": "not_configured"},
    )
    runtime._save("release", "r", release, actor)
    return runtime, actor, release, search


def test_runtime_rejects_same_count_projection_substitution(tmp_path):
    runtime, actor, release, search = setup_release(tmp_path, corrupt=True)
    with pytest.raises(ValidationFailure, match="content differs"):
        runtime._project_release(release, Graph(), actor)
    assert runtime._get("release", "r", actor)["payload"]["state"] != "ready"


def test_sealed_resume_verifies_content_not_only_count(tmp_path):
    runtime, actor, release, search = setup_release(tmp_path)
    result = runtime._project_release(release, Graph(), actor)
    search.rows[0]["acl_terms"] = ["different-reader"]
    with pytest.raises(ValidationFailure, match="content differs"):
        runtime._project_release(result, Graph(), actor)


@pytest.mark.parametrize("fail_indexing", [False, True])
def test_release_projection_preserves_single_slot_pool(tmp_path, monkeypatch, fail_indexing):
    runtime, actor, release, search = setup_release(tmp_path)
    original_engine = runtime.ledger.engine
    engine = create_engine(original_engine.url, pool_size=1, max_overflow=0, pool_timeout=0.15)
    monkeypatch.setattr(runtime.ledger, "engine", engine)
    projections = []

    def capture_projection(conn, cursor, statement, parameters, context, executemany):
        match = re.search(r"CREATE TEMPORARY TABLE (projection_[a-f0-9]+)", statement)
        if match:
            projections.append((conn, match[1]))

    if fail_indexing:
        index_chunks = search.index_chunks

        def fail_after_indexing(rows, **kwargs):
            index_chunks(rows, **kwargs)
            raise RuntimeError("injected indexing failure")

        monkeypatch.setattr(search, "index_chunks", fail_after_indexing)

    event.listen(Engine, "after_cursor_execute", capture_projection)
    try:
        if fail_indexing:
            with pytest.raises(RuntimeError, match="injected indexing failure"):
                runtime._project_release(release, Graph(), actor)
            assert not search.sealed
        else:
            result = runtime._project_release(release, Graph(), actor)
            assert result["state"] == "projected"
            assert result["projection"]["count"] == len(search.rows)
            assert search.sealed
        assert search.rows
        assert projections
        assert all(conn.closed for conn, _ in projections)
        assert engine.pool.checkedout() == 0
        assert runtime.ledger.engine is engine
        with engine.connect() as conn:
            assert conn.execute(text("SELECT 1")).scalar_one() == 1
            for _, table_name in projections:
                assert (
                    conn.execute(
                        text("SELECT count(*) FROM pg_class WHERE relname = :name"),
                        {"name": table_name},
                    ).scalar_one()
                    == 0
                )
        assert runtime.authorization.acl(actor.tenant_id, release["documents"][0]["id"])
    finally:
        event.remove(Engine, "after_cursor_execute", capture_projection)
        runtime.ledger.engine = original_engine
        engine.dispose()


@pytest.mark.parametrize("field", ["embedding_batches", "validation_receipt"])
def test_publication_checks_all_frozen_intelligence_receipts(tmp_path, monkeypatch, field):
    runtime, actor, release, search = setup_release(tmp_path)
    release.update(graph="g", corpus_id="default", document_ids=[], embedding_batches=[])
    runtime._save("release", "r", release, actor)
    release = runtime._project_release(release, Graph(), actor)
    release.update(state="ready")
    release[field] = [{"tampered": True}] if field == "embedding_batches" else {"conforms": False}
    runtime._save("release", "r", release, actor)
    monkeypatch.setattr(runtime, "_graph", lambda name: Graph())
    monkeypatch.setattr(search, "exists", lambda: True, raising=False)
    monkeypatch.setattr(
        runtime.ledger, "publish_release", lambda **kwargs: {"payload": {"published": True}}
    )
    with pytest.raises(ValidationFailure, match="manifest"):
        runtime.publish_release("r", actor)
