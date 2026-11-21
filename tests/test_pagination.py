import pytest
from postgres_test_support import postgres_test_url
from sqlalchemy import insert

from knowledge_docs.errors import ConflictError
from knowledge_docs.runtime.ledger import Ledger, links


def test_updates_between_pages_do_not_omit_snapshot_dependencies(tmp_path):
    ledger = Ledger(postgres_test_url(f"{tmp_path}/pages.db"))
    for i in range(12):
        ledger.put(
            "document",
            str(i),
            {"corpus_id": "a", "state": "done", "graph": "g", "value": i},
            tenant="t",
        )
    first = ledger.scan_records(
        "document", tenant="t", corpus_id="a", graph="g", state="done", limit=3
    )
    seen = list(first.items)
    ledger.put("document", "11", {"corpus_id": "other", "state": "done", "value": 99}, tenant="t")
    ledger.put("document", "new", {"corpus_id": "a", "state": "done", "graph": "g"}, tenant="t")
    page = first
    while page.next_cursor:
        page = ledger.scan_records(
            "document",
            tenant="t",
            corpus_id="a",
            graph="g",
            state="done",
            cursor=page.next_cursor,
            limit=3,
        )
        seen.extend(page.items)
    assert len(seen) == len({r["id"] for r in seen}) == 12
    assert next(r for r in seen if r["id"] == "11")["payload"]["value"] == 11
    assert page.complete and page.total == 12 and page.consistency == "snapshot"
    with pytest.raises(ConflictError, match="changed"):
        ledger.assert_snapshot_current(first.snapshot_id, tenant="t")
    with pytest.raises(ConflictError):
        ledger.scan_records("document", tenant="other", cursor=first.next_cursor)


def test_lineage_star_never_calls_truncated_prefix_complete(tmp_path):
    ledger = Ledger(postgres_test_url(f"{tmp_path}/trace.db"))
    with ledger.engine.begin() as conn:
        conn.execute(
            insert(links),
            [
                {"tenant": "t", "parent": "root", "child": str(i), "relation": "derived_from"}
                for i in range(1001)
            ],
        )
    trace = ledger.trace("root", tenant="t", depth=8)
    assert trace["truncated"] is True
    assert trace["complete"] is False
    assert trace["truncation_reason"] == "edge_limit"


def test_snapshot_filters_are_applied_before_membership_and_expire(tmp_path):
    ledger = Ledger(postgres_test_url(f"{tmp_path}/filter.db"))
    ledger.clock = lambda: 100
    for i in range(4):
        ledger.put(
            "intent",
            str(i),
            {"corpus_id": "wanted" if i > 1 else "other", "state": "done"},
            tenant="t",
        )
    page = ledger.scan_records("intent", tenant="t", corpus_id="wanted", limit=1)
    assert page.total == 2 and len(page.items) == 1
    ledger.clock = lambda: 1000
    with pytest.raises(ConflictError, match="expired"):
        ledger.scan_records("intent", tenant="t", corpus_id="wanted", cursor=page.next_cursor)


def test_lineage_depth_and_cycles_are_truthful(tmp_path):
    ledger = Ledger(postgres_test_url(f"{tmp_path}/depth.db"))
    with ledger.engine.begin() as conn:
        conn.execute(
            insert(links),
            [
                {"tenant": "t", "parent": a, "child": b, "relation": "derived_from"}
                for a, b in [("a", "b"), ("b", "c"), ("c", "a"), ("c", "d")]
            ],
        )
    assert ledger.trace("a", tenant="t", depth=1)["truncation_reason"] == "depth_limit"
    assert ledger.trace("a", tenant="t", depth=8)["complete"] is True


def test_cursor_cannot_be_changed_to_skip_snapshot_members(tmp_path):
    import base64
    import json

    ledger = Ledger(postgres_test_url(f"{tmp_path}/forgery.db"))
    for id in ["a", "b", "c"]:
        ledger.put("document", id, {}, tenant="t")
    page = ledger.scan_records("document", tenant="t", limit=1)
    token = json.loads(base64.urlsafe_b64decode(page.next_cursor))
    token["after"] = "z"
    forged = base64.urlsafe_b64encode(json.dumps(token).encode()).decode()
    with pytest.raises(ConflictError):
        ledger.scan_records("document", tenant="t", cursor=forged)


def test_snapshot_scope_filters_and_cleanup_are_exact(tmp_path):
    from sqlalchemy import func, select

    from knowledge_docs.runtime.ledger import read_snapshots, snapshot_entries

    ledger = Ledger(postgres_test_url(f"{tmp_path}/scopes.db"), clock=lambda: 100)
    for id, payload in {
        "wanted": {"corpus_id": "c", "graph": "g", "state": "ready"},
        "wrong-corpus": {"corpus_id": "other", "graph": "g", "state": "ready"},
        "wrong-graph": {"corpus_id": "c", "graph": "other", "state": "ready"},
        "wrong-state": {"corpus_id": "c", "graph": "g", "state": "failed"},
        "default": {"status": "complete"},
    }.items():
        ledger.put("document", id, payload, tenant="t")
    ledger.put(
        "document",
        "wrong-tenant",
        {"corpus_id": "c", "graph": "g", "state": "ready"},
        tenant="other",
    )
    page = ledger.scan_records(
        "document", tenant="t", corpus_id="c", graph="g", state=["ready", "complete"]
    )
    assert [row["id"] for row in page.items] == ["wanted"]
    default = ledger.scan_records("document", tenant="t", corpus_id="default", state="complete")
    assert [row["id"] for row in default.items] == ["default"]
    ledger.clock = lambda: 500
    assert ledger.cleanup_snapshots() == 2
    with ledger.engine.connect() as conn:
        assert conn.execute(select(func.count()).select_from(read_snapshots)).scalar_one() == 0
        assert conn.execute(select(func.count()).select_from(snapshot_entries)).scalar_one() == 0
