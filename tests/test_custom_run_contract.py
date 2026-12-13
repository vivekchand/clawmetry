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

    read = store.custom_run_get(run_id="run_a")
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
    assert store.custom_run_get(run_id="run_e")["event_count"] == 5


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
    assert store.custom_run_get(run_id="ghost") == {"found": False, "run_id": "ghost"}


def test_bad_events_are_rejected_with_a_reason_and_good_ones_still_land(store):
    out = store.custom_run_append(run_id="run_g", runtime="my_engine", events=[
        {"id": "g1", "event_type": "step"},
        {"id": "", "event_type": "step"},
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
    names = ("custom_run_start", "custom_run_append", "custom_run_end", "custom_run_get")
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
    assert proxy.custom_run_get(run_id="r") is None  # not [] : unavailable, not absent
    assert [name for name, _ in calls] == list(names)
    assert calls[1][1] == {"run_id": "r", "events": []}


# ── independent review of 659ec50809 ─────────────────────────────────────────
def _seed_real_session(store):
    store.ingest_session({
        "session_id": "real-1", "agent_type": "claude_code", "node_id": "n",
        "agent_id": "agentX", "workspace_id": "ws1", "status": "active",
        "total_tokens": 5000, "cost_usd": 1.25, "message_count": 40,
        "started_at": "2025-12-01T00:00:00Z"})
    return store._fetch(
        "SELECT agent_type, agent_id, workspace_id, status, total_tokens, cost_usd,"
        " message_count, ended_at FROM sessions WHERE session_id = 'real-1'", [])


def test_a_custom_run_cannot_touch_another_runtimes_session(store):
    before = _seed_real_session(store)
    refused = {"ok": False, "error": "run_id_in_use", "run_id": "real-1", "runtime": "claude_code"}
    assert store.custom_run_append(
        run_id="real-1", runtime="eng", events=[{"id": "b1", "event_type": "x"}]) == refused
    assert store.custom_run_end(run_id="real-1", status="failed") == refused
    assert store.custom_run_start(run_id="real-1", runtime="eng") == refused
    assert store.custom_run_get(run_id="real-1") == {"found": False, "run_id": "real-1"}
    after = store._fetch(
        "SELECT agent_type, agent_id, workspace_id, status, total_tokens, cost_usd,"
        " message_count, ended_at FROM sessions WHERE session_id = 'real-1'", [])
    assert after == before
    assert store._fetch("SELECT COUNT(*) FROM events WHERE id = 'b1'", [])[0][0] == 0


def test_an_id_owned_by_another_run_is_rejected_not_called_a_duplicate(store):
    store.custom_run_append(run_id="A1", runtime="eng", events=[dict(DOC_EVENT)])
    out = store.custom_run_append(run_id="A2", runtime="eng2", events=[dict(DOC_EVENT)])
    assert out["accepted"] == 0 and out["duplicates"] == []
    assert out["rejected"] == [{"id": "evt_1", "reason": "id already used by another run"}]
    assert store.custom_run_get(run_id="A2") == {"found": False, "run_id": "A2"}


def test_an_append_that_overlaps_an_end_does_not_reopen_the_run(store):
    store.custom_run_start(run_id="X", runtime="eng")
    real_flush = store.flush

    def flush_then_end():
        real_flush()
        import threading
        t = threading.Thread(target=lambda: store.custom_run_end(run_id="X", ended_at=1765620500))
        t.start()
        t.join(timeout=0.5)  # blocked behind the append if the contract is serialised

    store.flush = flush_then_end
    try:
        store.custom_run_append(run_id="X", events=[{"id": "x1", "event_type": "s"}])
    finally:
        store.flush = real_flush
    import time
    for _ in range(50):
        run = store.custom_run_get(run_id="X")["run"]
        if run["ended_at"]:
            break
        time.sleep(0.05)
    assert run["status"] == "ended" and run["ended_at"] == "2025-12-13T10:08:20.000000Z"


def test_two_starts_at_once_leave_one_run(store):
    import threading
    gate = threading.Barrier(2)
    results = []

    def go(runtime):
        gate.wait()
        results.append(store.custom_run_start(run_id="race", runtime=runtime))

    threads = [threading.Thread(target=go, args=(r,)) for r in ("one", "two")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(r["ok"] for r in results) == [False, True]
    assert len(_sessions(store, "race")) == 1


def test_two_identical_batches_at_once_are_counted_once(store):
    import threading
    batch = [{"id": f"c{i}", "event_type": "s"} for i in range(50)]
    results = []
    threads = [threading.Thread(target=lambda: results.append(
        store.custom_run_append(run_id="dup", runtime="eng", events=batch))) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(r["accepted"] for r in results) == [0, 50]
    assert sorted(len(r["duplicates"]) for r in results) == [0, 50]


def test_a_run_id_with_a_known_runtime_prefix_is_refused(store):
    assert store.custom_run_start(run_id="claude_code:evil", runtime="eng") == {
        "ok": False, "error": "bad_run_id"}
    assert store.custom_run_append(run_id="claude_code:evil", events=[])["error"] == "bad_run_id"
    assert store.custom_run_start(run_id="job:42", runtime="eng")["ok"] is True


def test_append_does_not_reset_what_the_run_already_holds(store):
    store.custom_run_start(run_id="keep", runtime="eng", node_id="node-9",
                           metadata={"build": "b1"}, started_at=1765620000)
    store.custom_run_append(run_id="keep", events=[dict(DOC_EVENT, id="k1")])
    run = store.custom_run_get(run_id="keep")["run"]
    assert run["node_id"] == "node-9" and run["metadata"]["build"] == "b1"
    assert run["started_at"] == "2025-12-13T10:00:00.000000Z"
    assert run["last_active_at"] == "2025-12-13T10:00:00.250000Z"


def test_ending_twice_keeps_the_first_end(store):
    store.custom_run_start(run_id="twice", runtime="eng")
    first = store.custom_run_end(run_id="twice", ended_at=1765620300, status="failed")
    again = store.custom_run_end(run_id="twice")
    assert again["already_ended"] is True
    assert again["run"]["ended_at"] == first["run"]["ended_at"]
    assert again["run"]["status"] == "failed"


def test_an_empty_or_wholly_rejected_append_creates_no_run(store):
    assert store.custom_run_append(run_id="ghost2", events=[])["accepted"] == 0
    assert store.custom_run_append(run_id="ghost2", events=["nope"])["accepted"] == 0
    assert _sessions(store, "ghost2") == []


def test_a_missing_id_is_filled_and_float_or_text_counts_are_counted(store):
    out = store.custom_run_append(run_id="fill", runtime="eng", events=[
        {"event_type": "model.completed", "model": "claude-3.5-sonnet",
         "data": {"input_tokens": 100.0, "output_tokens": "20"}}])
    assert out["accepted"] == 1 and out["ids"][0].startswith("evt_")
    ((_, _, _, tokens, cost, _),) = _events(store, "fill")
    assert tokens == 120 and cost > 0


def test_the_rpc_route_refuses_these_methods_without_the_daemon_token():
    """The dashboard also serves this blueprint. Without the gate the writes
    skipped the ingest routes' authentication and entitlement check."""
    import flask
    import routes.local_query as lq
    app = flask.Flask(__name__)
    app.register_blueprint(lq.bp_local_query)
    client = app.test_client()
    for name in ("custom_run_start", "custom_run_append", "custom_run_end", "custom_run_get"):
        response = client.post("/__local_query__/" + name, json={"kwargs": {"run_id": "r"}})
        assert response.status_code == 401, name
