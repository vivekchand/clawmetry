"""A custom run keeps one identity and reports what was stored.

AC-OBS-CUSTOM-RUN-001 (P-012, P-013, P-014, P-015). A real temporary DuckDB
store: every defect here was in what reached the tables, so nothing between
the contract and the tables is faked.
"""
import importlib

import pytest

DOC_EVENT = {  # the literal event published in docs/CUSTOM_RUNTIME_INGEST.md
    "id": "evt_1", "ts": 1765620000.25, "event_type": "model.completed",
    "model": "claude-3.5-sonnet",
    "data": {"input_tokens": 1240, "output_tokens": 312},
}


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAWMETRY_LOCAL_STORE_PATH", str(tmp_path / "events.duckdb"))
    monkeypatch.setenv("CLAWMETRY_LOCAL_FLUSH_SECS", "0.05")
    import clawmetry.local_store as ls
    ls = importlib.reload(ls)
    s = ls.LocalStore()
    s.start()
    yield s
    s.stop(flush=True)


def _sessions(store, run_id):
    return store._fetch(
        "SELECT agent_type, started_at, ended_at, status FROM sessions WHERE session_id = ?",
        [run_id])


def _events(store, run_id):
    return store._fetch(
        "SELECT id, agent_type, ts, token_count, cost_usd, model FROM events"
        " WHERE session_id = ? ORDER BY id", [run_id])


def test_one_run_keeps_one_identity_from_start_to_end(store):
    started = store.custom_run_start(
        run_id="run_a", runtime="audit_engine", node_id="node-1",
        metadata={"build": "abc123"}, started_at=1765620000)
    assert started["ok"] and started["created"]
    assert started["run"]["started_at"] == "2025-12-13T10:00:00.000000Z"
    appended = store.custom_run_append(run_id="run_a", events=[DOC_EVENT])
    assert appended["accepted"] == 1 and appended["runtime"] == "audit_engine"
    ended = store.custom_run_end(run_id="run_a", ended_at="2025-12-13T10:05:00Z")
    assert ended["ok"] and ended["run"]["status"] == "ended"

    rows = _sessions(store, "run_a")
    assert len(rows) == 1, rows  # no second session under another runtime
    runtime, started_at, ended_at, status = rows[0]
    assert (runtime, status) == ("audit_engine", "ended")
    assert started_at == "2025-12-13T10:00:00.000000Z"
    assert ended_at == "2025-12-13T10:05:00.000000Z"

    read = store.query_custom_run(run_id="run_a")
    assert read["found"] and read["event_count"] == 1
    assert read["run"]["runtime"] == "audit_engine"
    assert read["run"]["metadata"]["build"] == "abc123"
    assert [row[1] for row in _events(store, "run_a")] == ["audit_engine"]


def test_the_documented_event_is_counted_and_priced(store):
    store.custom_run_start(run_id="run_b", runtime="my_engine")
    store.custom_run_append(run_id="run_b", events=[DOC_EVENT])
    ((_, _, ts, tokens, cost, model),) = _events(store, "run_b")
    assert tokens == 1552
    assert cost is not None and cost > 0
    assert model == "claude-3.5-sonnet"
    assert ts == "2025-12-13T10:00:00.250000Z"


def test_a_recorded_cost_wins_and_cache_fields_are_kept(store):
    store.custom_run_append(run_id="run_c", runtime="my_engine", events=[
        {"id": "c1", "event_type": "model.completed", "model": "claude-3.5-sonnet",
         "data": {"input_tokens": 100, "output_tokens": 10, "cost_usd": 0.5}},
        {"id": "c2", "event_type": "model.completed", "model": "claude-3.5-sonnet",
         "data": {"input_tokens": 100, "output_tokens": 10}},
        {"id": "c3", "event_type": "model.completed", "model": "claude-3.5-sonnet",
         "data": {"input_tokens": 100, "output_tokens": 10, "cache_read_tokens": 50000}},
        {"id": "c4", "event_type": "note", "data": {"input_tokens": 0, "output_tokens": 0}},
        {"id": "c5", "event_type": "model.completed", "model": "model-nobody-knows-zz",
         "data": {"usage": {"input_tokens": 7, "output_tokens": 3}, "input_tokens": 999}},
    ])
    rows = {row[0]: row for row in _events(store, "run_c")}
    assert rows["c1"][4] == 0.5
    assert 0 < rows["c2"][4] < rows["c3"][4]  # cached input is priced on top
    assert rows["c4"][3] in (None, 0)
    assert rows["c5"][3] == 10  # an existing usage block is left alone


def test_epoch_and_iso_times_are_both_found_by_a_time_window(store):
    store.custom_run_append(run_id="run_d", runtime="my_engine", events=[
        {"id": "d1", "ts": 1765620000, "event_type": "step"},
        {"id": "d2", "ts": "2025-12-13T10:00:01+00:00", "event_type": "step"},
        {"id": "d3", "ts": "1765620002.5", "event_type": "step"},
    ])
    found = store.query_events(
        session_id="run_d", since="2025-12-13T09:59:00", until="2025-12-13T10:01:00")
    assert sorted(e["id"] for e in found) == ["d1", "d2", "d3"]


def test_a_retry_stores_nothing_twice_and_says_so(store):
    batch = [dict(DOC_EVENT, id=f"r{i}") for i in range(5)]
    first = store.custom_run_append(run_id="run_e", runtime="my_engine", events=batch)
    again = store.custom_run_append(run_id="run_e", runtime="my_engine", events=batch)
    assert first["accepted"] == 5 and first["duplicates"] == []
    assert again["accepted"] == 0 and sorted(again["duplicates"]) == sorted(first["ids"])
    assert store.query_custom_run(run_id="run_e")["event_count"] == 5


def test_the_persisted_run_decides_the_runtime(store):
    store.custom_run_start(run_id="run_f", runtime="audit_engine")
    out = store.custom_run_append(run_id="run_f", runtime="custom", events=[DOC_EVENT])
    assert out["runtime"] == "audit_engine"
    refused = store.custom_run_start(run_id="run_f", runtime="other_engine")
    assert refused == {"ok": False, "error": "run_exists_other_runtime",
                       "run_id": "run_f", "runtime": "audit_engine"}
    again = store.custom_run_start(run_id="run_f", runtime="audit_engine", started_at=1)
    assert again["ok"] and again["created"] is False
    assert len(_sessions(store, "run_f")) == 1


def test_ending_an_unknown_run_creates_nothing(store):
    assert store.custom_run_end(run_id="ghost") == {
        "ok": False, "error": "run_not_found", "run_id": "ghost"}
    assert _sessions(store, "ghost") == []
    assert store.query_custom_run(run_id="ghost") == {"found": False, "run_id": "ghost"}


def test_bad_events_are_rejected_with_a_reason_and_good_ones_still_land(store):
    out = store.custom_run_append(run_id="run_g", runtime="my_engine", events=[
        {"id": "g1", "event_type": "step"},
        {"event_type": "step"},
        {"id": "g3", "ts": "not a time"},
        "nope",
        {"id": "g1", "event_type": "step"},
        {"id": "g6", "event_type": 5},
    ])
    assert out["ids"] == ["g1"] and out["accepted"] == 1
    assert sorted(r["index"] for r in out["rejected"]) == [1, 2, 3, 4, 5]
    assert all(r["reason"] for r in out["rejected"])


@pytest.mark.parametrize("call,kwargs", [
    ("custom_run_start", {"run_id": "", "runtime": "x"}),
    ("custom_run_start", {"run_id": "ok", "runtime": "bad runtime!"}),
    ("custom_run_start", {"run_id": "ok", "runtime": "x", "started_at": "never"}),
    ("custom_run_append", {"run_id": "ok", "events": {"id": "x"}}),
    ("custom_run_append", {"run_id": "ok", "events": [{}] * 1001}),
    ("custom_run_append", {"run_id": 7, "events": []}),
    ("custom_run_end", {"run_id": None}),
])
def test_bad_arguments_are_refused_without_writing(store, call, kwargs):
    out = getattr(store, call)(**kwargs)
    assert out["ok"] is False and out["error"]
    assert store._fetch("SELECT COUNT(*) FROM sessions", [])[0][0] == 0


def test_the_contract_is_reachable_through_the_daemon_and_fails_as_unavailable(monkeypatch):
    import routes.local_query as lq
    import clawmetry.local_store as ls
    names = ("custom_run_start", "custom_run_append", "custom_run_end", "query_custom_run")
    assert set(names) <= set(lq._DAEMON_METHODS)
    # The daemon cannot be reached (stubbed: this must never call a real one).
    # Each write answers None, which the route maps to a retryable 503; it is
    # never a false success.
    calls = []
    monkeypatch.setattr(lq, "local_store_via_daemon",
                        lambda name, **kwargs: calls.append((name, kwargs)) and None)
    proxy = ls._ProxyStore()
    assert proxy.custom_run_start(run_id="r", runtime="x") is None
    assert proxy.custom_run_append(run_id="r", events=[]) is None
    assert proxy.custom_run_end(run_id="r") is None
    assert [name for name, _ in calls] == list(names[:3])
    assert calls[1][1] == {"run_id": "r", "events": []}
