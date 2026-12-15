"""Tests for /api/replay-tree/<sid> + query_replay_events (#4813 part 2).

Foundation tests: query method reads rows correctly, endpoint returns
the empty shape when no rows exist, and _build_replay_tree correctly
folds turns / delegations / workflows / approvals / mode changes from
a flat canonical event stream.
"""

from __future__ import annotations

import json
import time

import pytest


# ── query_replay_events (store method) ───────────────────────────────────


@pytest.fixture
def store(tmp_path, monkeypatch):
    """Fresh writable LocalStore per test.

    Skips the get_store() singleton (which returns a ProxyStore forwarding
    through the real daemon on developer machines) — we want a direct
    LocalStore for isolated schema tests. DB_PATH is captured at import
    time, so we monkeypatch the module attribute rather than the env var.
    """
    from pathlib import Path
    from clawmetry import local_store as ls

    monkeypatch.setattr(ls, "DB_PATH", Path(str(tmp_path / "t.duckdb")))
    ls._reset_singleton_for_tests()
    s = ls.LocalStore(read_only=False)
    s.start()
    try:
        yield s
    finally:
        try:
            s.stop(flush=True)
        except Exception:
            pass
        ls._reset_singleton_for_tests()


def test_query_replay_events_empty_for_unknown_session(store):
    """Fresh store with no rows → empty list, not an error."""
    assert store.query_replay_events(session_id="does-not-exist") == []


def test_query_replay_events_roundtrips_row_with_blobs(store):
    """Insert one row directly, read it back, verify blobs decode to dicts."""
    from clawmetry.replay_schema import KIND_AGENT_SPAWN

    with store._write_lock:
        store._conn.execute(
            """
            INSERT INTO replay_events
              (span_id, parent_span_id, session_id, runtime, kind, ts,
               payload, mode, approval, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                "span-A", None, "sess-1", "claude_code",
                KIND_AGENT_SPAWN, 100.0,
                json.dumps({"prompt": "hi"}).encode(),
                None, None,
                int(time.time() * 1000),
            ],
        )
    rows = store.query_replay_events(session_id="sess-1")
    assert len(rows) == 1
    r = rows[0]
    assert r["span_id"] == "span-A"
    assert r["kind"] == KIND_AGENT_SPAWN
    assert r["payload"] == {"prompt": "hi"}   # decoded to dict
    assert r["mode"] is None
    assert r["approval"] is None


# ── _build_replay_tree (pure grouping fn) ────────────────────────────────


def _e(**kw):
    """Compact event builder with sensible defaults."""
    return {
        "span_id": kw.get("span_id"),
        "parent_span_id": kw.get("parent_span_id"),
        "session_id": kw.get("session_id", "sess-1"),
        "runtime": kw.get("runtime", "claude_code"),
        "kind": kw["kind"],
        "ts": kw.get("ts", 0.0),
        "payload": kw.get("payload"),
        "mode": kw.get("mode"),
        "approval": kw.get("approval"),
    }


def test_build_tree_empty_rows_returns_honest_shape():
    from routes.sessions import _build_replay_tree

    out = _build_replay_tree("sess-x", [])
    assert out == {
        "session_id": "sess-x",
        "runtime": None,
        "mode": None,
        "branches": None,
        "turns": [],
        "workflows": [],
        "row_count": 0,
    }


def test_build_tree_groups_events_by_turn():
    from routes.sessions import _build_replay_tree

    rows = [
        _e(span_id="u1", kind="llm.call", ts=1.0),
        _e(span_id="a1", kind="llm.response", ts=2.0, parent_span_id="u1"),
        _e(span_id="t1", kind="tool.call", ts=3.0, parent_span_id="a1"),
        _e(span_id="tr1", kind="tool.result", ts=4.0, parent_span_id="t1"),
        _e(span_id="u2", kind="llm.call", ts=5.0),
        _e(span_id="a2", kind="llm.response", ts=6.0, parent_span_id="u2"),
    ]
    out = _build_replay_tree("s1", rows)
    assert len(out["turns"]) == 2
    assert out["turns"][0]["turn_id"] == "u1"
    assert len(out["turns"][0]["events"]) == 4
    assert out["turns"][1]["turn_id"] == "u2"
    assert len(out["turns"][1]["events"]) == 2
    assert out["runtime"] == "claude_code"


def test_build_tree_captures_latest_mode():
    from routes.sessions import _build_replay_tree

    rows = [
        _e(span_id="m1", kind="mode.changed", ts=0.0,
           mode={"permission": "default"}),
        _e(span_id="u1", kind="llm.call", ts=1.0),
        _e(span_id="m2", kind="mode.changed", ts=2.0,
           mode={"permission": "bypassPermissions"}),
    ]
    out = _build_replay_tree("s1", rows)
    assert out["mode"] == {"permission": "bypassPermissions"}


def test_build_tree_reports_branch_counts_from_the_mode_event():
    """A Pi session replays its active branch only. The mapper counts what
    it left out on the mode event, and the tree hands the counts on."""
    from routes.sessions import _build_replay_tree

    rows = [
        _e(span_id="m1", kind="mode.changed", ts=0.0, runtime="pi",
           mode={"permission": "unknown", "sandbox": "unknown"},
           payload={"source": "none", "branch_points": 2,
                    "entries_off_active_path": 7}),
        _e(span_id="u1", kind="llm.call", ts=1.0, runtime="pi"),
    ]
    out = _build_replay_tree("s1", rows)
    assert out["branches"] == {"branch_points": 2, "entries_off_active_path": 7}
    assert out["mode"] == {"permission": "unknown", "sandbox": "unknown"}


def test_build_tree_has_no_branch_counts_without_a_branch_point():
    from routes.sessions import _build_replay_tree

    for payload in (None, {}, {"source": "none"}, {"branch_points": 0},
                    {"branch_points": "3"}, {"branch_points": True},
                    {"branch_points": 1.5}, "branch_points"):
        rows = [_e(span_id="m1", kind="mode.changed", payload=payload),
                _e(span_id="u1", kind="llm.call", ts=1.0)]
        assert _build_replay_tree("s1", rows)["branches"] is None, payload


def test_build_tree_branch_counts_survive_a_later_mode_event():
    """A later mode change without counts does not erase them, and a count
    of hidden entries that is not a whole number reads as zero."""
    from routes.sessions import _build_replay_tree

    rows = [
        _e(span_id="m1", kind="mode.changed", ts=0.0,
           payload={"branch_points": 1, "entries_off_active_path": "many"}),
        _e(span_id="u1", kind="llm.call", ts=1.0),
        _e(span_id="m2", kind="mode.changed", ts=2.0,
           mode={"permission": "yolo"}, payload={"source": "launch_flag"}),
    ]
    out = _build_replay_tree("s1", rows)
    assert out["branches"] == {"branch_points": 1, "entries_off_active_path": 0}


def test_build_tree_lists_the_branches_the_mapper_stored():
    """The Pi mapper stores each other branch as its own replay stream and
    names it on the mode event. The tree hands on the rows the viewer can
    open and drops the rest."""
    from routes.sessions import _build_replay_tree

    listed = [
        {"session_id": "pi:s1::branch-b7", "leaf_entry": "b7", "entries": 3,
         "shared_entries": 2, "ended_at": 1700000000000, "label": "  try sqlite  "},
        {"session_id": "pi:s1::branch-c9", "entries": -1, "shared_entries": True,
         "label": "x" * 300},
        {"session_id": "pi:s1::branch-b7", "label": "same id twice"},
        {"session_id": ""}, {"label": "no id"}, {"session_id": 7}, "branch", None,
    ]
    rows = [
        _e(span_id="m1", kind="mode.changed", ts=0.0, runtime="pi",
           payload={"branch_points": 2, "entries_off_active_path": 5,
                    "branches": listed}),
        _e(span_id="u1", kind="llm.call", ts=1.0, runtime="pi"),
    ]
    out = _build_replay_tree("s1", rows)["branches"]
    assert out["branch_points"] == 2
    assert out["stored"] == [
        {"session_id": "pi:s1::branch-b7", "entries": 3, "shared_entries": 2,
         "label": "try sqlite"},
        {"session_id": "pi:s1::branch-c9", "label": "x" * 200},
    ]


def test_build_tree_has_no_stored_branches_when_none_can_be_opened():
    from routes.sessions import _build_replay_tree

    for listed in (None, [], "pi:s1::branch-b7", [{"label": "no id"}], {"session_id": "x"}):
        rows = [_e(span_id="m1", kind="mode.changed",
                   payload={"branch_points": 1, "branches": listed}),
                _e(span_id="u1", kind="llm.call", ts=1.0)]
        out = _build_replay_tree("s1", rows)["branches"]
        assert out == {"branch_points": 1, "entries_off_active_path": 0}, listed


def test_build_tree_caps_the_stored_branch_list():
    from routes.sessions import _REPLAY_TREE_MAX_BRANCHES, _build_replay_tree

    listed = [{"session_id": f"pi:s1::branch-{i}"} for i in range(_REPLAY_TREE_MAX_BRANCHES + 5)]
    rows = [_e(span_id="m1", kind="mode.changed",
               payload={"branch_points": 1, "branches": listed}),
            _e(span_id="u1", kind="llm.call", ts=1.0)]
    stored = _build_replay_tree("s1", rows)["branches"]["stored"]
    assert len(stored) == _REPLAY_TREE_MAX_BRANCHES
    assert stored[-1]["session_id"] == f"pi:s1::branch-{_REPLAY_TREE_MAX_BRANCHES - 1}"


def test_build_tree_folds_delegations_under_spawn():
    from routes.sessions import _build_replay_tree

    rows = [
        _e(span_id="u1", kind="llm.call", ts=1.0),
        _e(span_id="a1", kind="llm.response", ts=2.0, parent_span_id="u1"),
        _e(span_id="spawn1", kind="agent.spawn", ts=3.0, parent_span_id="a1"),
        # child events attached under spawn1 via parent_span_id
        _e(span_id="child-u1", kind="llm.call", ts=4.0, parent_span_id="spawn1"),
        _e(span_id="child-a1", kind="llm.response", ts=5.0, parent_span_id="spawn1"),
    ]
    out = _build_replay_tree("s1", rows)
    assert len(out["turns"]) == 1
    turn = out["turns"][0]
    assert len(turn["delegations"]) == 1
    d = turn["delegations"][0]
    assert d["span_id"] == "spawn1"
    assert len(d["events"]) == 2
    assert [e["span_id"] for e in d["events"]] == ["child-u1", "child-a1"]
    # The child's events are listed once, under the spawn, not in the turn.
    assert [e["span_id"] for e in turn["events"]] == ["u1", "a1", "spawn1"]
    assert d["delegations"] == []
    assert d["approvals"] == []


def test_build_tree_nests_delegations_to_the_depth_the_rows_carry():
    """The shape the Qwen Code and Claude Code mappers write: a spawn under
    the spawning tool call, the child's events under the spawn, a nested
    spawn under a tool call in the child."""
    from routes.sessions import _build_replay_tree

    rows = [
        _e(span_id="u1", kind="llm.call", ts=1.0),
        _e(span_id="t1", kind="tool.call", ts=2.0),
        _e(span_id="spawn1", kind="agent.spawn", ts=2.1, parent_span_id="t1",
           payload={"description": "Explore the repo",
                    "child_session_id": "s1::agent-a"}),
        _e(span_id="c-u1", kind="llm.call", ts=3.0, parent_span_id="spawn1"),
        _e(span_id="c-t1", kind="tool.call", ts=4.0, parent_span_id="spawn1"),
        _e(span_id="spawn2", kind="agent.spawn", ts=4.1, parent_span_id="c-t1",
           payload={"subagent_type": "general-purpose"}),
        _e(span_id="g-u1", kind="llm.call", ts=5.0, parent_span_id="spawn2"),
        _e(span_id="g-t1", kind="tool.call", ts=6.0, parent_span_id="spawn2"),
        _e(span_id="g-ap", kind="approval.decided", ts=6.1,
           parent_span_id="g-t1", approval={"status": "denied"}),
        _e(span_id="ret2", kind="agent.return", ts=7.0, parent_span_id="spawn2"),
        _e(span_id="c-ap", kind="approval.decided", ts=7.5,
           parent_span_id="c-t1", approval={"status": "approved"}),
        _e(span_id="ret1", kind="agent.return", ts=8.0, parent_span_id="spawn1"),
        _e(span_id="tr1", kind="tool.result", ts=9.0),
        _e(span_id="u2", kind="llm.call", ts=10.0),
    ]
    out = _build_replay_tree("s1", rows)
    assert [t["turn_id"] for t in out["turns"]] == ["u1", "u2"]
    turn = out["turns"][0]
    assert [e["span_id"] for e in turn["events"]] == ["u1", "t1", "spawn1", "tr1"]
    assert len(turn["delegations"]) == 1
    d1 = turn["delegations"][0]
    assert d1["span_id"] == "spawn1"
    assert d1["label"] == "Explore the repo"
    assert d1["child_session_id"] == "s1::agent-a"
    assert [e["span_id"] for e in d1["events"]] == [
        "c-u1", "c-t1", "spawn2", "ret1"]
    assert [a["span_id"] for a in d1["approvals"]] == ["c-ap"]
    assert len(d1["delegations"]) == 1
    d2 = d1["delegations"][0]
    assert d2["span_id"] == "spawn2"
    assert d2["label"] == "general-purpose"
    assert [e["span_id"] for e in d2["events"]] == ["g-u1", "g-t1", "ret2"]
    assert [a["span_id"] for a in d2["approvals"]] == ["g-ap"]
    assert d2["delegations"] == []
    # The turn total counts the delegated approvals too.
    assert sorted(a["span_id"] for a in turn["approvals"]) == ["c-ap", "g-ap"]
    # Every non-approval row appears exactly once in the tree.
    seen = []

    def walk(events, delegations):
        seen.extend(e["span_id"] for e in events)
        for d in delegations:
            walk(d["events"], d["delegations"])

    for t in out["turns"]:
        walk(t["events"], t["delegations"])
    assert sorted(seen) == sorted(
        r["span_id"] for r in rows if not r["kind"].startswith("approval."))


def test_build_tree_survives_a_parent_cycle_between_spawns():
    from routes.sessions import _build_replay_tree

    rows = [
        _e(span_id="u1", kind="llm.call", ts=1.0),
        _e(span_id="sA", kind="agent.spawn", ts=2.0, parent_span_id="sB"),
        _e(span_id="sB", kind="agent.spawn", ts=3.0, parent_span_id="sA"),
        _e(span_id="s0", kind="agent.spawn", ts=4.0, parent_span_id="s0"),
    ]
    out = _build_replay_tree("s1", rows)
    assert len(out["turns"]) == 1
    assert out["row_count"] == 4


def test_build_tree_groups_workflow_events():
    from routes.sessions import _build_replay_tree

    rows = [
        _e(span_id="wf1", kind="workflow.start", ts=0.0),
        _e(span_id="s1", kind="workflow.stage", ts=1.0, parent_span_id="wf1"),
        _e(span_id="s2", kind="workflow.stage", ts=2.0, parent_span_id="wf1"),
        _e(span_id="wfe", kind="workflow.end", ts=3.0, parent_span_id="wf1"),
    ]
    out = _build_replay_tree("s1", rows)
    assert len(out["workflows"]) == 1
    wf = out["workflows"][0]
    assert len(wf["events"]) == 4


def test_build_tree_attaches_approvals_to_gated_event():
    from routes.sessions import _build_replay_tree

    rows = [
        _e(span_id="u1", kind="llm.call", ts=1.0),
        _e(span_id="a1", kind="llm.response", ts=2.0, parent_span_id="u1"),
        _e(span_id="t1", kind="tool.call", ts=3.0, parent_span_id="a1"),
        _e(span_id="ap1", kind="approval.requested", ts=3.1,
           parent_span_id="t1",
           approval={"status": "requested"}),
        _e(span_id="ap2", kind="approval.decided", ts=3.2,
           parent_span_id="t1",
           approval={"status": "approved", "resolver": "user"}),
        _e(span_id="tr1", kind="tool.result", ts=4.0, parent_span_id="t1"),
    ]
    out = _build_replay_tree("s1", rows)
    assert len(out["turns"]) == 1
    assert len(out["turns"][0]["approvals"]) == 2


def test_build_tree_synthetic_turn_zero_when_events_precede_first_call():
    from routes.sessions import _build_replay_tree

    rows = [
        _e(span_id="sys", kind="thinking", ts=0.0),
        _e(span_id="u1", kind="llm.call", ts=1.0),
    ]
    out = _build_replay_tree("s1", rows)
    assert len(out["turns"]) == 2
    assert out["turns"][0]["turn_id"] == "turn-0"


# ── endpoint honesty: empty session returns valid empty shape ────────────


def test_endpoint_returns_empty_shape_for_unknown_session(store, monkeypatch):
    """No replay_events for the session → honest empty shape, HTTP 200.
    Guards against the 'no dead UI' FLYWHEEL rule (§0a.4).

    Uses a minimal Flask app with just bp_sessions registered — importing
    dashboard.app doesn't register blueprints (they're registered inside
    main() at first-run), so we scaffold the smallest surface that hosts
    the /api/replay-tree route.
    """
    from flask import Flask
    from routes.sessions import bp_sessions
    from clawmetry import local_store as ls

    # Force _ls_call's daemon-proxy to miss so it falls back to the
    # direct-open path against our tmp store — otherwise it'd hit the
    # real ~/.clawmetry daemon on a developer machine.
    monkeypatch.setattr(
        "routes.local_query.local_store_via_daemon",
        lambda *a, **kw: None,
    )
    monkeypatch.setattr(ls, "get_store", lambda read_only=False: store)

    app = Flask(__name__)
    app.register_blueprint(bp_sessions)
    client = app.test_client()

    r = client.get("/api/replay-tree/sess-nope")
    assert r.status_code == 200
    body = r.get_json()
    assert body["session_id"] == "sess-nope"
    assert body["turns"] == []
    assert body["workflows"] == []
    assert body["row_count"] == 0


def _replay_client(store, monkeypatch):
    from flask import Flask
    from routes.sessions import bp_sessions
    from clawmetry import local_store as ls

    monkeypatch.setattr(
        "routes.local_query.local_store_via_daemon",
        lambda *a, **kw: None,
    )
    monkeypatch.setattr(ls, "get_store", lambda read_only=False: store)
    app = Flask(__name__)
    app.register_blueprint(bp_sessions)
    return app.test_client()


def _turn_rows(session_id, count):
    return [{
        "span_id": "%s:%06d" % (session_id, i),
        "parent_span_id": None,
        "session_id": session_id,
        "runtime": "codex",
        "kind": "llm.call",
        "ts": 1_700_000_000.0 + i,
        "payload": {"prompt": "p%d" % i},
    } for i in range(count)]


def test_replay_tree_reads_past_the_store_default(store, monkeypatch):
    """A session longer than the store's 2000-row default is served whole.

    The endpoint used the default limit, so a 2500-event session came back
    as its first 2000 events with nothing saying the rest was missing.
    """
    assert store.ingest_replay_events(_turn_rows("codex:long", 2500)) == 2500
    body = _replay_client(store, monkeypatch).get(
        "/api/replay-tree/codex:long").get_json()
    assert body["row_count"] == 2500
    assert len(body["turns"]) == 2500
    assert body["truncated"] is False


def test_replay_tree_reports_a_cut_session(store, monkeypatch):
    """Past the endpoint cap the tree is the earliest events, flagged."""
    import routes.sessions as rs

    monkeypatch.setattr(rs, "_REPLAY_TREE_MAX_EVENTS", 5)
    assert store.ingest_replay_events(_turn_rows("codex:cut", 9)) == 9
    client = _replay_client(store, monkeypatch)
    body = client.get("/api/replay-tree/codex:cut").get_json()
    assert body["truncated"] is True
    assert body["event_limit"] == 5
    assert body["row_count"] == 5
    assert [t["turn_id"] for t in body["turns"]] == [
        "codex:cut:%06d" % i for i in range(5)]

    # Exactly at the cap is not a cut.
    monkeypatch.setattr(rs, "_REPLAY_TREE_MAX_EVENTS", 9)
    body = client.get("/api/replay-tree/codex:cut").get_json()
    assert body["truncated"] is False
    assert body["row_count"] == 9


def test_replay_tree_cap_fits_the_daemon_proxy_ceiling():
    """The ``replay_events`` query shape clamps to 10000 rows. The endpoint
    asks for cap + 1, so a cap at or above that ceiling could never see the
    extra row on that path and would report a long session as complete."""
    import routes.sessions as rs
    from routes.local_query import _coerce_args as sanitize

    asked = rs._REPLAY_TREE_MAX_EVENTS + 1
    got = sanitize("replay_events", {"session_id": "s", "limit": asked})
    assert got["limit"] == asked


def test_build_tree_accepts_iterators_and_guards_malformed_rows_and_fields():
    from clawmetry.replay_tree import _build_replay_tree, _replay_stored_branches

    assert _build_replay_tree("sess-none", None)["turns"] == []
    assert _replay_stored_branches([
        {"session_id": "   "},
        {"session_id": "pi:s1::ok"},
    ]) == [{"session_id": "pi:s1::ok"}]

    rows = [
        None,
        "bad-row",
        _e(span_id="u1", kind="llm.call", ts=1.0, runtime="claude_code"),
        {"span_id": ["unhashable"], "parent_span_id": {"bad": 1}, "kind": 123, "runtime": 99},
        _e(span_id="a1", kind="llm.response", ts=2.0, parent_span_id="u1", runtime="   "),
    ]
    out = _build_replay_tree("s1", (r for r in rows))
    assert len(out["turns"]) == 1
    assert out["turns"][0]["turn_id"] == "u1"
    assert out["runtime"] == "claude_code"
    assert out["row_count"] == 3


def test_build_tree_groups_nested_and_turn_parented_workflows_under_one_root():
    from clawmetry.replay_tree import _build_replay_tree

    rows = [
        _e(span_id="u1", kind="llm.call", ts=1.0),
        _e(span_id="wf1", kind="workflow.start", ts=1.1, parent_span_id="u1"),
        _e(span_id="s1", kind="workflow.stage", ts=1.2, parent_span_id="wf1"),
        _e(span_id="step1", kind="workflow.step", ts=1.3, parent_span_id="s1"),
        _e(span_id="wfe", kind="workflow.end", ts=1.4, parent_span_id="wf1"),
        _e(span_id="orphan1", kind="workflow.stage", ts=2.0, parent_span_id="wf-missing"),
        _e(span_id="orphan2", kind="workflow.end", ts=2.1, parent_span_id="wf-missing"),
    ]
    out = _build_replay_tree("s1", rows)
    by_root = {wf["span_id"]: [e["span_id"] for e in wf["events"]] for wf in out["workflows"]}
    assert by_root == {
        "wf1": ["wf1", "s1", "step1", "wfe"],
        "wf-missing": ["orphan1", "orphan2"],
    }


def test_build_tree_preserves_self_parented_spawn_and_ignores_self_loop_links():
    from clawmetry.replay_tree import _build_replay_tree

    rows = [
        _e(span_id="u1", kind="llm.call", ts=1.0),
        _e(span_id="s0", kind="agent.spawn", ts=2.0, parent_span_id="s0",
           payload={"description": "Self loop spawn"}),
        _e(span_id="c1", kind="tool.call", ts=3.0, parent_span_id="s0"),
    ]
    out = _build_replay_tree("s1", rows)
    assert len(out["turns"]) == 1
    turn = out["turns"][0]
    assert [e["span_id"] for e in turn["events"]] == ["u1", "s0"]
    assert len(turn["delegations"]) == 1
    assert turn["delegations"][0]["span_id"] == "s0"
    assert [e["span_id"] for e in turn["delegations"][0]["events"]] == ["c1"]


def test_build_tree_deduplicates_approvals_and_delegations_on_repeated_span_ids():
    from clawmetry.replay_tree import _build_replay_tree

    rows = [
        _e(span_id="u1", kind="llm.call", ts=1.0),
        _e(span_id="t1", kind="tool.call", ts=2.0, parent_span_id="u1"),
        _e(span_id="t1", kind="tool.call", ts=2.1, parent_span_id="u1"),
        _e(span_id="ap1", kind="approval.decided", ts=2.2, parent_span_id="t1",
           approval={"status": "approved"}),
        _e(span_id="sp1", kind="agent.spawn", ts=3.0, parent_span_id="t1"),
        _e(span_id="sp1", kind="agent.spawn", ts=3.1, parent_span_id="t1"),
        _e(span_id="c1", kind="tool.call", ts=3.2, parent_span_id="sp1"),
        _e(span_id="cap1", kind="approval.decided", ts=3.3, parent_span_id="c1",
           approval={"status": "approved"}),
    ]
    out = _build_replay_tree("s1", rows)
    turn = out["turns"][0]
    assert [a["span_id"] for a in turn["approvals"]] == ["ap1", "cap1"]
    assert [d["span_id"] for d in turn["delegations"]] == ["sp1"]


def test_build_tree_delegation_label_and_child_session_id_fallback():
    from clawmetry.replay_tree import _build_replay_tree

    rows = [
        _e(span_id="u1", kind="llm.call", ts=1.0),
        _e(span_id="sp1", kind="agent.spawn", ts=2.0, parent_span_id="u1",
           payload={"description": "   ", "agent_type": "researcher", "child_session_id": "   "}),
        _e(span_id="sp2", kind="agent.spawn", ts=3.0, parent_span_id="u1",
           payload={"description": 42, "subagent_type": "  planner  ", "child_session_id": 123}),
    ]
    out = _build_replay_tree("s1", rows)
    delegs = out["turns"][0]["delegations"]
    assert delegs[0]["label"] == "researcher"
    assert delegs[0]["child_session_id"] is None
    assert delegs[1]["label"] == "planner"
    assert delegs[1]["child_session_id"] is None
