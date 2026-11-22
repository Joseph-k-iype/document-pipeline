"""Run state updates preserve tenant, lease and transaction boundaries."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from knowledge_orchestrator.stores import FenceLost, LeaseBusy, MemoryRunStore, RunCancelled


@pytest.fixture
def store():
    instance = MemoryRunStore()
    instance.create("run", "tenant", {"plan_id": "plan", "source_sha256": "sha", "attempts": 0})
    return instance


def test_create_is_idempotent_only_for_same_plan_and_source(store):
    initial = {"plan_id": "plan", "source_sha256": "sha", "attempts": 99}
    assert store.create("run", "tenant", initial)["attempts"] == 0
    for changed in (
        {"plan_id": "other", "source_sha256": "sha"},
        {"plan_id": "plan", "source_sha256": "other"},
    ):
        with pytest.raises(ValueError):
            store.create("run", "tenant", changed)
    assert store.durable is False


def test_tenant_queries_do_not_disclose_another_tenants_run(store):
    with pytest.raises(KeyError):
        store.get("run", "other")
    with pytest.raises(KeyError):
        store.update("run", "other", lambda state: state.update(attempts=4))
    store.create("run", "other", {"plan_id": "other", "source_sha256": "sha"})
    assert store.get("run", "tenant")["plan_id"] == "plan"
    assert store.get("run", "other")["plan_id"] == "other"


def test_states_are_copied_on_create_get_and_update(store):
    value = {"plan_id": "p", "source_sha256": "s", "refs": ["artifact"]}
    returned = store.create("new", "tenant", value)
    value["refs"].append("input mutation")
    returned["refs"].append("return mutation")
    fetched = store.get("new", "tenant")
    fetched["refs"].append("read mutation")
    updated = store.update("new", "tenant", lambda state: state["refs"].append("committed"))
    updated["refs"].append("update mutation")
    assert store.get("new", "tenant")["refs"] == ["artifact", "committed"]


def test_concurrent_provider_counters_merge_latest_state_atomically(store):
    def increment(_):
        def consume(state):
            state["attempts"] += 1

        store.update("run", "tenant", consume)

    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(increment, range(100)))
    state = store.get("run", "tenant")
    assert state["attempts"] == 100
    assert state["_revision"] == 100


def test_callback_failure_rolls_back_and_replacement_is_supported(store):
    def fail(state):
        state["attempts"] = 20
        raise RuntimeError("callback failed")

    with pytest.raises(RuntimeError, match="callback failed"):
        store.update("run", "tenant", fail)
    assert store.get("run", "tenant")["attempts"] == 0
    changed = store.update("run", "tenant", lambda state: {**state, "attempts": 3})
    assert changed["attempts"] == 3
    assert changed["_revision"] == 1


@pytest.mark.parametrize(
    "key,value",
    [
        ("run_id", "other"),
        ("tenant_id", "other"),
        ("_revision", 100),
        ("_owner", "other"),
        ("_fence", 100),
        ("_lease_until", 100),
    ],
)
def test_callback_cannot_change_reserved_state(store, key, value):
    before = store.get("run", "tenant")
    with pytest.raises(ValueError, match="reserved"):
        store.update("run", "tenant", lambda state: state.update({key: value}))
    assert store.get("run", "tenant") == before


def test_lease_renewal_fences_previous_owner_after_expiry(store, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr("knowledge_orchestrator.stores.time.time", lambda: clock[0])
    first = store.claim("run", "tenant", "worker-a", lease_seconds=10)
    with pytest.raises(LeaseBusy):
        store.claim("run", "tenant", "worker-b")
    clock[0] = 105
    store.renew("run", "tenant", "worker-a", first, lease_seconds=10)
    clock[0] = 111
    with pytest.raises(LeaseBusy):
        store.claim("run", "tenant", "worker-b")
    clock[0] = 116
    second = store.claim("run", "tenant", "worker-b")
    assert second > first
    with pytest.raises(FenceLost):
        store.update(
            "run", "tenant", lambda state: state.update(attempts=99), owner="worker-a", fence=first
        )
    with pytest.raises(FenceLost):
        store.renew("run", "tenant", "worker-a", first)
    store.release("run", "tenant", "worker-a", first)
    assert store.get("run", "tenant")["_owner"] == "worker-b"
    store.update(
        "run", "tenant", lambda state: state.update(attempts=1), owner="worker-b", fence=second
    )
    store.release("run", "tenant", "worker-b", second)
    assert store.get("run", "tenant")["_owner"] is None


def test_expired_owner_cannot_update_or_renew_even_before_reclaim(store, monkeypatch):
    monkeypatch.setattr("knowledge_orchestrator.stores.time.time", lambda: 100)
    fence = store.claim("run", "tenant", "owner", lease_seconds=1)
    monkeypatch.setattr("knowledge_orchestrator.stores.time.time", lambda: 101)
    with pytest.raises(FenceLost):
        store.update(
            "run", "tenant", lambda state: state.update(attempts=4), owner="owner", fence=fence
        )
    with pytest.raises(FenceLost):
        store.renew("run", "tenant", "owner", fence)


def test_cancel_invalidates_fence_and_never_calls_stale_callback(store):
    fence = store.claim("run", "tenant", "owner")
    store.cancel("run", "tenant")

    def forbidden(state):
        pytest.fail("cancelled callback executed")

    with pytest.raises((RunCancelled, FenceLost)):
        store.update("run", "tenant", forbidden, owner="owner", fence=fence)
    with pytest.raises(RunCancelled):
        store.claim("run", "tenant", "new-owner")
    with pytest.raises(RunCancelled):
        store.update("run", "tenant", forbidden)
    state = store.update(
        "run", "tenant", lambda state: state.update(report_ref="artifact"), allow_cancelled=True
    )
    assert state["cancelled"] is True
    assert state["_fence"] > fence
    assert state["report_ref"] == "artifact"


@pytest.mark.parametrize("seconds", [0, -1, float("inf"), float("nan")])
def test_lease_duration_must_be_finite_positive(store, seconds):
    with pytest.raises(ValueError):
        store.claim("run", "tenant", "owner", lease_seconds=seconds)


def test_partial_fence_credentials_are_rejected(store):
    with pytest.raises(ValueError):
        store.update("run", "tenant", lambda state: None, owner="owner")


def test_create_rejects_missing_identity_and_non_json_state():
    store = MemoryRunStore()
    with pytest.raises(ValueError):
        store.create("run", "tenant", {})
    with pytest.raises((ValueError, TypeError)):
        store.create("run", "tenant", {"plan_id": "p", "source_sha256": "s", "body": b"raw"})


def test_callback_cannot_commit_after_its_lease_expires(store, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr("knowledge_orchestrator.stores.time.time", lambda: clock[0])
    fence = store.claim("run", "tenant", "owner", lease_seconds=1)

    def slow_mutation(state):
        state["attempts"] = 10
        clock[0] = 102

    with pytest.raises(FenceLost):
        store.update("run", "tenant", slow_mutation, owner="owner", fence=fence)
    assert store.get("run", "tenant")["attempts"] == 0


def test_cancelled_bookkeeping_cannot_reopen_a_run(store):
    store.cancel("run", "tenant")
    with pytest.raises(ValueError, match="terminal"):
        store.update(
            "run", "tenant", lambda state: state.update(cancelled=False), allow_cancelled=True
        )
