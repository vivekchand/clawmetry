"""Tests for clawmetry.outcome_classifier — Issue #1614.

Coverage:
  1. Pure-classifier scenarios: success / failed / escalated / ongoing
  2. Real v3 event shapes (per memory
     ``feedback_synthetic_tests_missed_real_event_shape``): we exercise the
     same field names ingest sees on a live OpenClaw daemon, not synthetic
     "type=message" stubs. ``tool.result``, ``model.completed``,
     ``session.ended``.
  3. Aggregator math: success_rate excludes ongoing + escalated.
  4. DuckDB integration: ingest a session, run the classifier, read back
     via query_outcomes, hit /api/outcomes through Flask test client.
  5. Re-classification: a session that looked "ongoing" becomes "failed"
     after a tool-error event lands.
"""

from __future__ import annotations

import importlib
import os
import sys
import time

import pytest


_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)


# ── 1. Pure classifier — 4 outcome scenarios ───────────────────────────────


def test_classify_success_terminal_session_ended():
    """A session with a session.ended event + no errors → success."""
    from clawmetry.outcome_classifier import classify_session, OUTCOME_SUCCESS

    events = [
        {"event_type": "session.started", "ts": _recent_iso(0)},
        {"event_type": "prompt.submitted", "ts": "2026-05-17T10:00:05Z",
         "data": {"finalPromptText": "list files"}},
        {"event_type": "tool.result", "ts": "2026-05-17T10:00:10Z",
         "data": {"name": "bash", "output": "a.txt b.txt", "status": "ok"}},
        {"event_type": "model.completed", "ts": _recent_iso(12),
         "data": {"modelId": "claude-opus-4", "text": "Here are the files."}},
        {"event_type": "session.ended", "ts": _recent_iso(13)},
    ]
    outcome, conf = classify_session(events, {})
    assert outcome == OUTCOME_SUCCESS
    assert conf >= 0.8


def test_classify_failed_tool_error_at_tail():
    """tool.result with error=True at the tail → failed (high confidence)."""
    from clawmetry.outcome_classifier import classify_session, OUTCOME_FAILED

    events = [
        {"event_type": "session.started", "ts": _recent_iso(0)},
        {"event_type": "model.completed", "ts": "2026-05-17T10:00:05Z",
         "data": {"modelId": "claude-opus-4", "text": "Let me try."}},
        {"event_type": "tool.result", "ts": "2026-05-17T10:00:10Z",
         "data": {"name": "bash", "error": True,
                  "error_message": "command not found"}},
        {"event_type": "session.ended", "ts": _recent_iso(11)},
    ]
    outcome, conf = classify_session(events, {})
    assert outcome == OUTCOME_FAILED
    assert conf >= 0.85


def test_classify_failed_assistant_text_pattern():
    """Last assistant text contains a configured failure pattern → failed."""
    from clawmetry.outcome_classifier import classify_session, OUTCOME_FAILED

    events = [
        {"event_type": "session.started", "ts": _recent_iso(0)},
        {"event_type": "model.completed", "ts": _recent_iso(12),
         "data": {"modelId": "claude-opus-4",
                  "text": "I couldn't complete that request because the API returned 403."}},
        {"event_type": "session.ended", "ts": _recent_iso(13)},
    ]
    outcome, conf = classify_session(events, {})
    assert outcome == OUTCOME_FAILED
    assert 0.5 < conf < 0.9  # heuristic confidence, not the hard 0.9 signal


def test_classify_escalated_when_approval_row_exists():
    """An approval row scoped to this session → escalated, regardless of
    whether the tool itself succeeded or failed."""
    from clawmetry.outcome_classifier import classify_session, OUTCOME_ESCALATED

    events = [
        {"event_type": "session.started", "ts": _recent_iso(0)},
        {"event_type": "tool.result", "ts": "2026-05-17T10:00:10Z",
         "data": {"name": "bash", "status": "ok"}},
        {"event_type": "session.ended", "ts": _recent_iso(11)},
    ]
    approvals = [{"id": "app-1", "status": "approved"}]
    outcome, conf = classify_session(events, {}, approvals=approvals)
    assert outcome == OUTCOME_ESCALATED
    assert conf >= 0.9


def test_classify_ongoing_when_recent_no_terminal():
    """No session.ended AND last event <5 min ago → ongoing."""
    from clawmetry.outcome_classifier import classify_session, OUTCOME_ONGOING

    now = time.time()
    from datetime import datetime, timezone
    recent_ts = datetime.fromtimestamp(now - 30, tz=timezone.utc).isoformat()
    events = [
        {"event_type": "session.started", "ts": recent_ts},
        {"event_type": "model.completed", "ts": recent_ts,
         "data": {"modelId": "claude-opus-4", "text": "Working on it..."}},
    ]
    outcome, conf = classify_session(events, {}, now=now)
    assert outcome == OUTCOME_ONGOING
    assert conf > 0.5


def test_classify_stale_no_terminal_defaults_to_success():
    """No terminal event + old activity → falls through to conservative
    success (default). We err this direction per the issue spec — false
    failures are worse than missed failures."""
    from clawmetry.outcome_classifier import classify_session, OUTCOME_SUCCESS

    events = [
        {"event_type": "model.completed", "ts": "2026-05-17T10:00:05Z",
         "data": {"modelId": "claude-opus-4", "text": "Done."}},
    ]
    # now is 1 day later — events are stale.
    outcome, _ = classify_session(events, {}, now=time.time())
    assert outcome == OUTCOME_SUCCESS


def test_classify_explicit_failed_status_on_session_row():
    """sessions.status='errored' → failed with confidence 1.0."""
    from clawmetry.outcome_classifier import classify_session, OUTCOME_FAILED

    outcome, conf = classify_session([], {"status": "errored"})
    assert outcome == OUTCOME_FAILED
    assert conf == 1.0


# ── 2. Aggregator math ─────────────────────────────────────────────────────


def test_aggregate_success_rate_excludes_ongoing_and_escalated():
    """success_rate is success / (success + failed), NOT success / total.
    Ongoing + escalated have their own buckets."""
    from clawmetry.outcome_classifier import aggregate_outcomes

    rows = (
        [{"outcome": "success"}] * 80
        + [{"outcome": "failed"}] * 20
        + [{"outcome": "escalated"}] * 10
        + [{"outcome": "ongoing"}] * 5
    )
    agg = aggregate_outcomes(rows)
    assert agg["total"] == 115
    assert agg["success"] == 80
    assert agg["failed"] == 20
    assert agg["escalated"] == 10
    assert agg["ongoing"] == 5
    # 80 / (80 + 20) = 0.80
    assert agg["success_rate"] == 0.8
    # 10 / 115 ≈ 0.087
    assert agg["needed_human_rate"] == round(10 / 115, 4)


def test_aggregate_empty_input():
    """No sessions → zeros everywhere, no div-by-zero."""
    from clawmetry.outcome_classifier import aggregate_outcomes

    agg = aggregate_outcomes([])
    assert agg["total"] == 0
    assert agg["success_rate"] == 0.0
    assert agg["needed_human_rate"] == 0.0


# ── 3. Real-event-shape sanity (memory: synthetic tests missed real data) ──


def test_v3_message_envelope_assistant_role():
    """Legacy ``message`` event with role=assistant carrying failure text
    must be recognised — not just the v3 ``model.completed`` shape."""
    from clawmetry.outcome_classifier import classify_session, OUTCOME_FAILED

    events = [
        {"event_type": "message", "ts": "2026-05-17T10:00:05Z",
         "data": {"message": {"role": "assistant",
                              "content": "I was unable to find that file."}}},
        {"event_type": "session.ended", "ts": "2026-05-17T10:00:06Z"},
    ]
    outcome, _ = classify_session(events, {})
    assert outcome == OUTCOME_FAILED


def test_v3_anthropic_block_list_content():
    """Anthropic content-block list shape: data.message.content is a list
    of {type, text} blocks. The text extractor must join them, not drop
    everything."""
    from clawmetry.outcome_classifier import classify_session, OUTCOME_FAILED

    events = [
        {"event_type": "message", "ts": "2026-05-17T10:00:05Z",
         "data": {"message": {"role": "assistant", "content": [
             {"type": "text", "text": "Trying the request now. "},
             {"type": "text", "text": "I couldn't complete that — auth failed."},
         ]}}},
        {"event_type": "session.ended", "ts": "2026-05-17T10:00:06Z"},
    ]
    outcome, _ = classify_session(events, {})
    assert outcome == OUTCOME_FAILED


# ── 4. DuckDB integration + API endpoint ───────────────────────────────────


@pytest.fixture
def isolated_store(tmp_path, monkeypatch):
    """Spin up a fresh DuckDB store backed by tmp_path."""
    monkeypatch.setenv("CLAWMETRY_LOCAL_STORE_PATH", str(tmp_path / "events.duckdb"))
    monkeypatch.setenv("CLAWMETRY_LOCAL_FLUSH_SECS", "0.05")
    monkeypatch.setenv("CLAWMETRY_LOCAL_FLUSH_BATCH", "5")
    monkeypatch.setenv("CLAWMETRY_LOCAL_STORE_READ", "1")
    import clawmetry.local_store as ls
    importlib.reload(ls)
    store = ls.get_store()
    yield ls, store
    try:
        store.stop(flush=True)
    except Exception:
        pass


def _recent_iso(offset_secs: int = 0) -> str:
    """An ISO timestamp a few minutes old.

    The seeds used to carry a hard-coded 2026-05-17, which sat inside the
    endpoint's ``?window=30d`` when the test was written and fell out of it
    three months later — the assertion then read ``0 == 3`` for reasons that
    had nothing to do with outcomes. Anchoring to now keeps the window test
    testing the window.
    """
    import datetime as _dt
    t = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(seconds=600 - offset_secs)
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _seed_finished_session(store, *, sid, ok=True, with_error=False):
    """Insert a session row + a handful of events that wind to session.ended."""
    store.ingest_session({
        "agent_type": "openclaw",
        "session_id": sid,
        "started_at": _recent_iso(0),
        "last_active_at": _recent_iso(13),
        "ended_at": _recent_iso(13),
        "status": "completed" if ok else "errored",
        "total_tokens": 1000,
        "cost_usd": 0.02,
    })
    base = [
        {"id": f"{sid}-1", "agent_type": "openclaw", "node_id": "n",
         "agent_id": "main", "session_id": sid,
         "event_type": "session.started", "ts": _recent_iso(0)},
        {"id": f"{sid}-2", "agent_type": "openclaw", "node_id": "n",
         "agent_id": "main", "session_id": sid,
         "event_type": "model.completed", "ts": _recent_iso(12),
         "data": {"modelId": "claude-opus-4", "text": "All done."}},
    ]
    if with_error:
        base.append({
            "id": f"{sid}-err", "agent_type": "openclaw", "node_id": "n",
            "agent_id": "main", "session_id": sid,
            "event_type": "tool.result", "ts": _recent_iso(11),
            "data": {"name": "bash", "error": True,
                     "error_message": "command not found"},
        })
    base.append({
        "id": f"{sid}-end", "agent_type": "openclaw", "node_id": "n",
        "agent_id": "main", "session_id": sid,
        "event_type": "session.ended", "ts": _recent_iso(13),
    })
    for e in base:
        store.ingest(e)
    store.flush()


def test_query_outcomes_classifies_unlabeled_rows(isolated_store):
    """Fresh session with no outcome column populated → query_outcomes
    inline-classifies and persists the result so the next call is pure
    SELECT."""
    _ls, store = isolated_store
    _seed_finished_session(store, sid="sess-ok")
    _seed_finished_session(store, sid="sess-bad", ok=True, with_error=True)

    rows = store.query_outcomes(agent_type="openclaw")
    by_id = {r["session_id"]: r for r in rows}
    assert "sess-ok" in by_id
    assert "sess-bad" in by_id
    # ok session — explicit status=completed isn't a "failed/errored" hit,
    # so classifier falls to event-walk. With session.ended + no errors
    # the outcome is success.
    assert by_id["sess-ok"]["outcome"] == "success"
    # bad session has both: status="errored" on the row (hard signal) + a
    # tool.result error in events. Either route lands on "failed".
    assert by_id["sess-bad"]["outcome"] == "failed"


@pytest.mark.parametrize("label", ["ongoing", "waiting", "cognitive_loop", "tool_call_stuck"])
def test_expired_outcome_waits_for_a_successful_refresh(isolated_store, monkeypatch, label):
    ls, store = isolated_store
    _seed_finished_session(store, sid="done")
    with store._write_lock:
        store._conn.execute(
            "UPDATE sessions SET outcome = ?, outcome_confidence = 0.9, "
            "outcome_classified_at = 1 WHERE session_id = 'done'", [label],
        )

    with monkeypatch.context() as m:
        m.setattr(store, "reclassify_session_outcome", lambda *a, **kw: (None, None))
        row, = store.query_outcomes()
    assert row["outcome"] is None
    assert row["outcome_confidence"] is None
    assert row["outcome_classified_at"] == 1
    with store._write_lock:
        assert store._conn.execute(
            "SELECT outcome, outcome_confidence FROM sessions WHERE session_id = 'done'"
        ).fetchone() == (label, 0.9)

    ls.invalidate_read_cache()
    refreshed, = store.query_outcomes()
    assert refreshed["outcome"] == "success"
    assert refreshed["outcome_confidence"] is not None


def test_outcome_refresh_limit_does_not_reinstate_expired_labels(isolated_store, monkeypatch):
    from clawmetry.outcome_classifier import aggregate_outcomes

    _, store = isolated_store
    with store._write_lock:
        store._conn.executemany(
            "INSERT INTO sessions (session_id, last_active_at, outcome, outcome_confidence, "
            "outcome_classified_at, updated_at) VALUES (?, ?, 'waiting', 0.8, 1, 0)",
            [(str(i), _recent_iso(i)) for i in range(201)],
        )
    calls = []

    def refresh(sid, **kwargs):
        calls.append(sid)
        return "success", 1.0

    monkeypatch.setattr(store, "reclassify_session_outcome", refresh)
    rows = store.query_outcomes()
    assert calls == [str(i) for i in range(200, 0, -1)]
    assert rows[-1]["session_id"] == "0"
    assert rows[-1]["outcome_confidence"] is None
    counts = aggregate_outcomes(rows)
    assert counts["total"] == 201
    assert counts["success"] == 200
    assert counts["unclassified"] == 1


def test_overview_counts_one_session_with_two_requests(isolated_store, monkeypatch):
    from flask import Flask
    from routes.sessions import bp_sessions

    _, store = isolated_store
    monkeypatch.setattr("routes.local_query.local_store_via_daemon", lambda *a, **kw: None)
    _seed_finished_session(store, sid="two-prompts")
    for i in (1, 2):
        store.ingest({
            "id": f"prompt-{i}", "agent_type": "openclaw", "node_id": "n",
            "agent_id": "main", "session_id": "two-prompts",
            "event_type": "prompt.submitted", "ts": _recent_iso(i),
            "data": {"text": f"Request {i}"},
        })
    store.flush()
    assert len(store.query_events(session_id="two-prompts", event_type="prompt.submitted")) == 2

    app = Flask(__name__)
    app.register_blueprint(bp_sessions)
    body = app.test_client().get("/api/outcomes?window=1d").get_json()
    assert body["window"] == "1d"
    assert body["total"] == body["success"] == 1


def test_api_outcomes_endpoint_returns_aggregate(isolated_store):
    """End-to-end: GET /api/outcomes returns the aggregator output."""
    _ls, store = isolated_store
    _seed_finished_session(store, sid="sess-1", ok=True)
    _seed_finished_session(store, sid="sess-2", ok=True)
    _seed_finished_session(store, sid="sess-3", ok=False, with_error=True)

    # Build a Flask app with bp_sessions registered. The route module
    # late-imports dashboard so we stub the missing bits to keep this
    # test hermetic.
    from flask import Flask
    import routes.sessions as sessions_mod
    importlib.reload(sessions_mod)
    app = Flask(__name__)
    app.register_blueprint(sessions_mod.bp_sessions)
    body = app.test_client().get("/api/outcomes?window=30d").get_json()
    assert body["total"] == 3
    assert body["success"] == 2
    assert body["failed"] == 1
    # 2 / (2 + 1) ≈ 0.667
    assert 0.65 < body["success_rate"] < 0.68
    assert body["_source"] == "local_store"


@pytest.mark.parametrize("rows, source", [(None, "unavailable"), ([], "local_store")])
def test_outcome_details_distinguish_unavailable_from_empty(monkeypatch, rows, source):
    from flask import Flask
    import routes.sessions as sessions

    monkeypatch.setattr(sessions, "_ls_call", lambda *a, **kw: rows)
    app = Flask(__name__)
    app.register_blueprint(sessions.bp_sessions)
    client = app.test_client()
    for outcome in ("failed", "escalated"):
        response = client.get(f"/api/outcomes/sessions?outcome={outcome}&window=1d")
        assert response.status_code == 200
        assert response.get_json() == {
            "outcome": outcome, "window": "1d", "count": 0, "sessions": [], "_source": source,
        }


@pytest.mark.parametrize("runtime", ["goose", "nemoclaw"])
def test_transcript_outcomes_scope_before_the_scan_limit(isolated_store, monkeypatch, runtime):
    from flask import Flask
    from routes.sessions import bp_sessions

    _, store = isolated_store
    monkeypatch.setattr("routes.local_query.local_store_via_daemon", lambda *a, **kw: None)
    _seed_finished_session(store, sid=runtime + ":one", ok=False, with_error=True)
    # The visible transcript is older than a full scan of Codex outcomes.
    with store._write_lock:
        store._conn.execute(
            "INSERT INTO sessions (session_id, last_active_at, outcome, updated_at) "
            "SELECT 'codex:' || i, ?, 'success', 0 FROM range(300) AS t(i)", [_recent_iso(20)],
        )

    app = Flask(__name__)
    app.register_blueprint(bp_sessions)
    body = app.test_client().get("/api/transcripts?runtime=" + runtime).get_json()
    row, = body["transcripts"]
    assert row["id"] == runtime + ":one"
    assert row["outcome"] == "failed"
    assert row["cost_usd"] == pytest.approx(0.02)


@pytest.mark.parametrize("prefix", ["goose", "custom"])
def test_native_transcript_does_not_borrow_another_runtime_outcome(
    isolated_store, monkeypatch, prefix,
):
    from flask import Flask
    from routes.sessions import bp_sessions

    _, store = isolated_store
    monkeypatch.setattr("routes.local_query.local_store_via_daemon", lambda *a, **kw: None)
    # The native session has a message but no row in the typed sessions table.
    store.ingest({"id": "native", "session_id": "shared", "agent_type": "openclaw",
                  "agent_id": "main", "node_id": "n", "event_type": "message",
                  "ts": _recent_iso(0), "data": {"role": "user", "content": "hi"}})
    _seed_finished_session(store, sid=prefix + ":shared")
    app = Flask(__name__)
    app.register_blueprint(bp_sessions)
    body = app.test_client().get("/api/transcripts?runtime=openclaw").get_json()
    row, = body["transcripts"]
    assert row["id"] == "shared"
    assert {"outcome", "outcome_confidence", "cost_usd", "ended_at"}.isdisjoint(row)


@pytest.mark.parametrize("prefix", ["goose", "custom"])
@pytest.mark.parametrize("query", ["", "?runtime=all", "?runtime=ALL"])
def test_unfiltered_native_transcript_does_not_borrow_another_runtime_outcome(
    isolated_store, monkeypatch, prefix, query,
):
    from flask import Flask
    from routes.sessions import bp_sessions

    _, store = isolated_store
    monkeypatch.setattr("routes.local_query.local_store_via_daemon", lambda *a, **kw: None)
    # The native session has a message but no row in the typed sessions table.
    store.ingest({"id": "native", "session_id": "shared", "agent_type": "openclaw",
                  "agent_id": "main", "node_id": "n", "event_type": "message",
                  "ts": _recent_iso(0), "data": {"role": "user", "content": "hi"}})
    _seed_finished_session(store, sid=prefix + ":shared", ok=False, with_error=True)
    app = Flask(__name__)
    app.register_blueprint(bp_sessions)
    body = app.test_client().get("/api/transcripts" + query).get_json()
    by_id = {row["id"]: row for row in body["transcripts"]}
    assert set(by_id) == {"shared", prefix + ":shared"}
    assert by_id[prefix + ":shared"]["outcome"] == "failed"
    assert by_id[prefix + ":shared"]["cost_usd"] == pytest.approx(0.02)
    assert {"outcome", "outcome_confidence", "cost_usd", "ended_at"}.isdisjoint(by_id["shared"])


def test_transcript_runtime_filter_is_case_insensitive(isolated_store, monkeypatch):
    from flask import Flask
    from routes.sessions import bp_sessions

    _, store = isolated_store
    monkeypatch.setattr("routes.local_query.local_store_via_daemon", lambda *a, **kw: None)
    _seed_finished_session(store, sid="goose:one", ok=False, with_error=True)
    _seed_finished_session(store, sid="open-one", ok=True)
    app = Flask(__name__)
    app.register_blueprint(bp_sessions)
    client = app.test_client()

    goose_rows = client.get("/api/transcripts?runtime=Goose").get_json()["transcripts"]
    assert [r["id"] for r in goose_rows] == ["goose:one"]
    assert goose_rows[0]["outcome"] == "failed"
    assert goose_rows[0]["cost_usd"] == pytest.approx(0.02)

    openclaw_rows = client.get("/api/transcripts?runtime=OpenClaw").get_json()["transcripts"]
    assert [r["id"] for r in openclaw_rows] == ["open-one"]
    assert openclaw_rows[0]["outcome"] == "success"


def test_fill_outcomes_preserves_bare_id_match_only_when_scoped_to_family_runtime(
    isolated_store, monkeypatch,
):
    from routes.sessions import _fill_outcomes

    _, store = isolated_store
    monkeypatch.setattr("routes.local_query.local_store_via_daemon", lambda *a, **kw: None)
    _seed_finished_session(store, sid="claude_code:bare-1", ok=False, with_error=True)

    scoped = [{"id": "bare-1"}]
    _fill_outcomes(scoped, runtime="claude_code")
    assert scoped[0]["outcome"] == "failed"
    assert scoped[0]["cost_usd"] == pytest.approx(0.02)

    unfiltered = [{"id": "bare-1"}]
    _fill_outcomes(unfiltered, runtime="")
    assert {"outcome", "outcome_confidence", "cost_usd", "ended_at"}.isdisjoint(unfiltered[0])

    other_prefixed = [{"id": "codex:bare-1"}]
    _fill_outcomes(other_prefixed, runtime="claude_code")
    assert {"outcome", "outcome_confidence", "cost_usd", "ended_at"}.isdisjoint(other_prefixed[0])


def test_impact_scopes_sessions_before_the_scan_limit(isolated_store, monkeypatch):
    from flask import Flask
    from routes.sessions import bp_sessions

    _, store = isolated_store
    monkeypatch.setattr("routes.local_query.local_store_via_daemon", lambda *a, **kw: None)
    # A busy runtime must not squeeze the selected one out of the 500-row scan.
    with store._write_lock:
        store._conn.execute(
            "INSERT INTO sessions (session_id, last_active_at, outcome, updated_at) "
            "SELECT 'codex:' || i, ?, 'success', 0 FROM range(500) AS t(i)", [_recent_iso(20)],
        )
    _seed_finished_session(store, sid="goose:one", ok=False, with_error=True)
    app = Flask(__name__)
    app.register_blueprint(bp_sessions)
    client = app.test_client()

    def impact(query):
        return client.get("/api/outcomes/impact?window=1h" + query).get_json()

    assert impact("&runtime=goose")["total_sessions_in_window"] == 1
    assert impact("&runtime=openclaw")["total_sessions_in_window"] == 0
    assert impact("&runtime=codex")["total_sessions_in_window"] == 500
    assert impact("") == impact("&runtime=all")


def test_outcome_window_filters_and_orders_instants_before_limit(isolated_store):
    _, store = isolated_store
    boundary = "2026-10-31T07:30:00.500000Z"
    times = {
        "z": boundary,
        "lower": boundary.lower(),
        "compact": "2026-10-31T13:15:00.5000+0545",
        "short": "2026-10-31T03:30:00.500000999-04",
        "offset": "2026-10-31T13:15:00.5+05:45",
        "naive": "2026-10-31T07:30:00.500",
        "older": "2026-10-31T15:30:00.499999+08:00",
        "newer": "2026-10-31T03:30:00.500001-04:00",
        "bad": "not a timestamp",
    }
    for sid, stamp in times.items():
        store.ingest_session({
            "session_id": sid, "agent_type": "openclaw", "status": "errored",
            "started_at": boundary, "last_active_at": stamp,
        })
    store.flush()

    def ids(**kwargs):
        return {row["session_id"] for row in store.query_outcomes(**kwargs)}

    equal = {"z", "offset", "naive", "lower", "compact", "short"}
    assert ids(since=times["short"], until=boundary.lower()) == equal
    assert ids(since=times["compact"], until=boundary) == equal
    assert ids(until=times["offset"]) == equal | {"older"}
    assert ids(since=times["naive"]) == equal | {"newer"}
    assert ids(limit=1) == {"newer"}
    rows = store.query_outcomes()
    assert rows[-1]["session_id"] == "bad"
    assert {r["session_id"]: r["last_active_at"] for r in rows} == times


def test_outcome_trends_agree_with_the_store_at_the_boundary(isolated_store, monkeypatch):
    import datetime as dt
    from flask import Flask
    from clawmetry import sync
    from routes.sessions import bp_sessions

    _, store = isolated_store
    monkeypatch.setattr("routes.local_query.local_store_via_daemon", lambda *a, **kw: None)
    start = "2026-11-01T07:30:00+00:00"
    earlier = "2026-11-01T08:29:59+01:00"
    for sid, active, began, ended in [
        ("boundary", start, earlier, start),
        ("previous", None, earlier, start),
        ("no-end", None, start, None),
    ]:
        store.ingest_session({
            "session_id": sid, "agent_type": "openclaw", "status": "errored",
            "started_at": began, "last_active_at": active, "ended_at": ended,
        })
    store.flush()

    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 8, 7, 30, tzinfo=dt.timezone.utc).astimezone(tz)

    app = Flask(__name__)
    app.register_blueprint(bp_sessions)
    monkeypatch.setattr(dt, "datetime", Clock)
    client = app.test_client()
    summary = client.get("/api/outcomes?window=7d").get_json()
    trend = client.get("/api/outcomes/trend?window=7d").get_json()
    snapshot = sync._outcomes_trend_slice_for_snapshot()
    assert summary["total"] == 2
    for result in (trend, snapshot):
        assert result["current"]["total"] == 2
        assert result["previous"]["total"] == 1


def test_outcome_drilldown_scopes_before_limiting(isolated_store, monkeypatch):
    from flask import Flask
    import routes.sessions as sessions

    _, store = isolated_store
    monkeypatch.setattr("routes.local_query.local_store_via_daemon", lambda *a, **kw: None)
    for prefix, offset in [("codex:", 60), ("", 120)]:
        for outcome in ("failed", "escalated"):
            sid = prefix + outcome
            store.ingest_session({
                "session_id": sid, "agent_type": "openclaw",
                "started_at": _recent_iso(0), "last_active_at": _recent_iso(offset),
                "status": "errored" if outcome == "failed" else "completed",
            })
            if outcome == "escalated":
                store.ingest_approval({"id": sid, "requestor_session_id": sid})

    app = Flask(__name__)
    app.register_blueprint(sessions.bp_sessions)
    client = app.test_client()
    for outcome in ("failed", "escalated"):
        url = f"/api/outcomes/sessions?outcome={outcome}&window=1d"

        def ids(q):
            return [s["session_id"] for s in client.get(url + q).get_json()["sessions"]]

        # The newer OpenClaw row would hide the Codex row if we limited first.
        assert ids("") == ids("&runtime=all") == [outcome, "codex:" + outcome]
        assert ids("&runtime=codex&limit=1") == ["codex:" + outcome]
        assert ids("&runtime=openclaw&limit=1") == [outcome]
        assert ids("&runtime=goose") == []


# ── 5. Reclassification on new events ──────────────────────────────────────


def test_reclassify_after_new_error_event(isolated_store):
    """A session that classified as success → reclassified as failed when
    a tool.result error lands later (e.g. a delayed retry hook). Closes
    the spec's "re-classification: if session reopens, outcome updates"
    requirement."""
    _ls, store = isolated_store
    sid = "sess-reopen"
    _seed_finished_session(store, sid=sid, ok=True)
    rows = store.query_outcomes(agent_type="openclaw")
    by_id = {r["session_id"]: r for r in rows}
    assert by_id[sid]["outcome"] == "success"

    # New event lands: a tool error that retroactively fails the session.
    store.ingest({
        "id": f"{sid}-late-err", "agent_type": "openclaw", "node_id": "n",
        "agent_id": "main", "session_id": sid,
        "event_type": "tool.result", "ts": "2026-05-17T10:00:20Z",
        "data": {"name": "bash", "error": True,
                 "error_message": "post-hook fail"},
    })
    store.flush()
    outcome, conf = store.reclassify_session_outcome(sid)
    assert outcome == "failed"
    assert conf >= 0.85

    # Persisted: next query_outcomes returns the new label without re-
    # running the classifier (already populated → pure SELECT path).
    rows2 = store.query_outcomes(agent_type="openclaw")
    by_id2 = {r["session_id"]: r for r in rows2}
    assert by_id2[sid]["outcome"] == "failed"


# ── 7. Cognitive loop detection (issue #1706) ──────────────────────────────


def _assistant_msg(ts_iso, text, *, session_id="loop-sess", tool_uses=()):
    """Build a real ``message`` envelope event matching v3 ingest shape."""
    content = [{"type": "text", "text": text}]
    for name, file_path in tool_uses:
        content.append({
            "type": "tool_use",
            "name": name,
            "input": {"file_path": file_path} if file_path else {},
        })
    return {
        "event_type": "message",
        "ts": ts_iso,
        "session_id": session_id,
        "data": {"message": {"role": "assistant", "content": content}},
    }


def test_classify_cognitive_loop_needs_more_than_repeated_text():
    """Repeated assistant text ALONE is no longer a loop verdict.

    Rewritten 2026-08-15. This test used to assert that five near-identical
    messages were sufficient. That rule is exactly what made the classifier
    flag real, productive sessions: its only false-positive guard read tool
    use from the Anthropic block-list shape, so on every family runtime it
    parsed nothing and never fired. Measured over a real week the resulting
    label was uncorrelated with the only ground truth available. Text
    repetition is now a supporting hint that needs corroboration from an
    evidence-bearing signal.
    """
    from clawmetry.outcome_classifier import (
        classify_session,
        OUTCOME_COGNITIVE_LOOP,
    )
    from datetime import datetime, timezone

    now = time.time()
    events = []
    for i in range(5):
        ts = datetime.fromtimestamp(now - (300 - 60 * i), tz=timezone.utc).isoformat()
        events.append(_assistant_msg(
            ts, "I should validate the results again to be sure."
        ))
    outcome, _conf = classify_session(events, {}, now=now)
    assert outcome != OUTCOME_COGNITIVE_LOOP, (
        "repeated prose with no corroborating evidence must not be a loop"
    )


def test_classify_cognitive_loop_with_corroborating_evidence():
    """Repeated text PLUS repeated failing identical tool calls -> loop.

    The other half of the contract: the label must still fire on a session
    that is genuinely stuck, or the guard has just deleted the signal.
    """
    from clawmetry.outcome_classifier import (
        classify_session,
        OUTCOME_COGNITIVE_LOOP,
    )
    from datetime import datetime, timezone

    now = time.time()
    events = []
    for i in range(9):
        ts = datetime.fromtimestamp(now - (300 - 20 * i), tz=timezone.utc).isoformat()
        events.append({
            "event_type": "tool_call", "ts": ts,
            "data": {"role": "assistant", "content": "",
                     "tool_calls": [{"name": "Edit",
                                     "input": {"file_path": "/a.py", "old": "x"}}],
                     "tool_name": "Edit"},
        })
        events.append({
            "event_type": "tool_result", "ts": ts,
            "data": {"role": "user", "content": "failed to apply",
                     "extra": {"isError": True}},
        })
        events.append(_assistant_msg(ts, "Retrying the same edit to be sure."))
    outcome, conf = classify_session(events, {"status": "ended"}, now=now)
    assert outcome == OUTCOME_COGNITIVE_LOOP, outcome
    assert 0.5 < conf <= 1.0


def test_classify_distinct_messages_is_ongoing_not_loop():
    """5 different assistant messages in window -> ongoing, not a loop."""
    from clawmetry.outcome_classifier import classify_session, OUTCOME_ONGOING
    from datetime import datetime, timezone

    now = time.time()
    distinct = [
        "Let me read the file.",
        "Now I'll check the database schema.",
        "Running the test suite next.",
        "Inspecting the failed assertion.",
        "Drafting a patch for the bug.",
    ]
    events = []
    for i, txt in enumerate(distinct):
        ts = datetime.fromtimestamp(now - (300 - 60 * i), tz=timezone.utc).isoformat()
        events.append(_assistant_msg(ts, txt))
    outcome, _ = classify_session(events, {}, now=now)
    assert outcome == OUTCOME_ONGOING


def test_classify_repeated_text_with_new_tools_each_time_is_ongoing():
    """5 identical assistant texts, each invoking a NEW tool/file -> ongoing.

    Forward progress (new tool name OR new file path) shields the session
    from the cognitive-loop label even if the prose is verbatim repeated.
    """
    from clawmetry.outcome_classifier import classify_session, OUTCOME_ONGOING
    from datetime import datetime, timezone

    now = time.time()
    tools = ["bash", "read_file", "grep", "edit_file", "write_file"]
    events = []
    for i, tn in enumerate(tools):
        ts = datetime.fromtimestamp(now - (300 - 60 * i), tz=timezone.utc).isoformat()
        events.append(_assistant_msg(
            ts,
            "I should validate the results again to be sure.",
            tool_uses=[(tn, f"file_{i}.py")],
        ))
    outcome, _ = classify_session(events, {}, now=now)
    assert outcome == OUTCOME_ONGOING


# ── 8. Bug-class gate (memory: synthetic vs real event shape) ──────────────


def test_classifier_does_not_filter_on_legacy_event_shape_only():
    """Regression guard against the same bug captured in memory
    ``feedback_synthetic_tests_missed_real_event_shape`` — synthetic
    tests that pass only because they used ``event_type='message'``
    while real OpenClaw v3 emits ``event_type='model.completed'``.

    Both shapes MUST classify identically when they carry the same
    semantic content."""
    from clawmetry.outcome_classifier import classify_session

    legacy = [
        {"event_type": "message", "ts": "2026-05-17T10:00:05Z",
         "data": {"message": {"role": "assistant",
                              "content": "I couldn't complete that task."}}},
        {"event_type": "session.ended", "ts": "2026-05-17T10:00:06Z"},
    ]
    v3 = [
        {"event_type": "model.completed", "ts": "2026-05-17T10:00:05Z",
         "data": {"modelId": "claude-opus-4",
                  "text": "I couldn't complete that task."}},
        {"event_type": "session.ended", "ts": "2026-05-17T10:00:06Z"},
    ]
    assert classify_session(legacy, {})[0] == classify_session(v3, {})[0]
    assert classify_session(legacy, {})[0] == "failed"


# ── 4. Stuck tool-call detection (issue #1648) ─────────────────────────────


def _iso(epoch: float) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()


def test_find_stuck_tool_calls_unanswered_invocation():
    """Top-level toolCall event with no matching tool.result older than the
    threshold → returned by find_stuck_tool_calls."""
    from clawmetry.outcome_classifier import find_stuck_tool_calls

    now = time.time()
    events = [
        {"event_type": "tool.call", "ts": _iso(now - 600),
         "data": {"id": "call_abc", "name": "bash", "input": {"cmd": "sleep 9999"}}},
    ]
    stuck = find_stuck_tool_calls(events, now=now, threshold_seconds=120)
    assert len(stuck) == 1
    assert stuck[0][0] == "call_abc"
    assert stuck[0][1] >= 120


def test_find_stuck_tool_calls_skips_when_result_present():
    """An invocation that DOES have a matching tool.result is not stuck —
    irrespective of how long ago the invocation fired."""
    from clawmetry.outcome_classifier import find_stuck_tool_calls

    now = time.time()
    events = [
        {"event_type": "tool.call", "ts": _iso(now - 600),
         "data": {"id": "call_done", "name": "bash"}},
        {"event_type": "tool.result", "ts": _iso(now - 500),
         "data": {"tool_call_id": "call_done", "status": "ok"}},
    ]
    assert find_stuck_tool_calls(events, now=now, threshold_seconds=120) == []


def test_find_stuck_tool_calls_skips_recent_invocation():
    """Below-threshold age → not stuck yet."""
    from clawmetry.outcome_classifier import find_stuck_tool_calls

    now = time.time()
    events = [
        {"event_type": "tool.call", "ts": _iso(now - 30),
         "data": {"id": "call_recent", "name": "bash"}},
    ]
    assert find_stuck_tool_calls(events, now=now, threshold_seconds=120) == []


def test_find_stuck_tool_calls_message_envelope_shape():
    """Anthropic-shape tool_use block inside an assistant message event
    with a later tool_result block carrying tool_use_id — matched."""
    from clawmetry.outcome_classifier import find_stuck_tool_calls

    now = time.time()
    events = [
        {"event_type": "message", "ts": _iso(now - 600),
         "data": {"message": {"role": "assistant", "content": [
             {"type": "tool_use", "id": "tu_xyz", "name": "bash", "input": {}},
         ]}}},
        # Result block carried in a later (user-role) message turn.
        {"event_type": "message", "ts": _iso(now - 500),
         "data": {"message": {"role": "user", "content": [
             {"type": "tool_result", "tool_use_id": "tu_xyz", "content": "ok"},
         ]}}},
    ]
    assert find_stuck_tool_calls(events, now=now, threshold_seconds=120) == []


def test_find_stuck_tool_calls_multiple_calls_only_unanswered():
    """Two invocations, one answered + one not — only the unanswered one
    is returned, with age measured from the earlier of duplicate emits."""
    from clawmetry.outcome_classifier import find_stuck_tool_calls

    now = time.time()
    events = [
        {"event_type": "tool.call", "ts": _iso(now - 800),
         "data": {"id": "call_a", "name": "bash"}},
        {"event_type": "tool.call", "ts": _iso(now - 600),
         "data": {"id": "call_b", "name": "bash"}},
        # Only call_a returned.
        {"event_type": "tool.result", "ts": _iso(now - 700),
         "data": {"tool_call_id": "call_a", "status": "ok"}},
    ]
    stuck = find_stuck_tool_calls(events, now=now, threshold_seconds=120)
    assert [c for c, _ in stuck] == ["call_b"]


def test_find_stuck_tool_calls_skips_calls_without_id():
    """An invocation without a parseable id cannot be matched to a result;
    we can't tell whether it ever completed, so we don't flag it as stuck.
    Conservative on purpose."""
    from clawmetry.outcome_classifier import find_stuck_tool_calls

    now = time.time()
    events = [
        {"event_type": "tool.call", "ts": _iso(now - 600),
         "data": {"id": "", "name": "bash"}},
    ]
    assert find_stuck_tool_calls(events, now=now, threshold_seconds=120) == []


def test_classify_session_returns_tool_call_stuck():
    """An ongoing-looking session with an unmatched tool invocation older
    than the threshold → tool_call_stuck (not ``ongoing``)."""
    from clawmetry.outcome_classifier import (
        classify_session, OUTCOME_TOOL_CALL_STUCK,
    )

    now = time.time()
    events = [
        {"event_type": "session.started", "ts": _iso(now - 700)},
        {"event_type": "tool.call", "ts": _iso(now - 600),
         "data": {"id": "call_stuck", "name": "bash"}},
        # No tool.result; session.ended also absent. Last event is recent
        # enough that the old classifier would have called this "ongoing".
        {"event_type": "model.completed", "ts": _iso(now - 30),
         "data": {"modelId": "claude-opus-4", "text": "still waiting..."}},
    ]
    outcome, conf = classify_session(events, {}, now=now)
    assert outcome == OUTCOME_TOOL_CALL_STUCK
    assert conf >= 0.7


def test_classify_session_completed_tool_is_not_stuck():
    """Same shape as the stuck-tool test, but with a result event — the
    session should NOT be flagged as tool_call_stuck."""
    from clawmetry.outcome_classifier import (
        classify_session, OUTCOME_TOOL_CALL_STUCK,
    )

    now = time.time()
    events = [
        {"event_type": "session.started", "ts": _iso(now - 700)},
        {"event_type": "tool.call", "ts": _iso(now - 600),
         "data": {"id": "call_done", "name": "bash"}},
        {"event_type": "tool.result", "ts": _iso(now - 590),
         "data": {"tool_call_id": "call_done", "status": "ok"}},
        {"event_type": "model.completed", "ts": _iso(now - 30),
         "data": {"modelId": "claude-opus-4", "text": "done"}},
    ]
    outcome, _ = classify_session(events, {}, now=now)
    assert outcome != OUTCOME_TOOL_CALL_STUCK


def test_classify_session_terminal_session_ended_wins_over_stuck():
    """Once the session emits ``session.ended``, the run is no longer
    in-flight; a tail tool_result-shaped failure should classify cleanly
    as success/failed via the existing rules, not as tool_call_stuck."""
    from clawmetry.outcome_classifier import (
        classify_session, OUTCOME_TOOL_CALL_STUCK,
    )

    now = time.time()
    events = [
        {"event_type": "tool.call", "ts": _iso(now - 600),
         "data": {"id": "call_orphan", "name": "bash"}},
        # Session ended without a matching tool.result. Operator decided
        # to terminate — we don't double-flag this as stuck.
        {"event_type": "session.ended", "ts": _iso(now - 60)},
    ]
    outcome, _ = classify_session(events, {}, now=now)
    assert outcome != OUTCOME_TOOL_CALL_STUCK


def test_aggregate_outcomes_counts_tool_call_stuck_against_success_rate():
    """tool_call_stuck IS counted in the success-rate denominator — a tool
    that never returned is a failure mode the user cares about (matches
    OpenClaw's ``blocked_tool_call`` triage class)."""
    from clawmetry.outcome_classifier import aggregate_outcomes

    rows = (
        [{"outcome": "success"}] * 80
        + [{"outcome": "failed"}] * 15
        + [{"outcome": "tool_call_stuck"}] * 5
    )
    agg = aggregate_outcomes(rows)
    assert agg["total"] == 100
    assert agg["tool_call_stuck"] == 5
    # 80 / (80 + 15 + 5) = 0.80
    assert agg["success_rate"] == 0.8


# ── the stored label decays (2026-09-05 "Still running" regression) ─────────
#
# The classifier being right is only half the fix. ``ongoing`` was written once
# and then treated as final: ``reclassify_session_outcome`` fired only on a
# ``session.ended`` event, which the family runtimes never emit, and the read
# path re-ran the classifier only for rows where ``outcome IS NULL``. So the
# first label a Claude Code session ever received was also its last.

def test_a_decayed_ongoing_label_is_re_resolved_on_read(isolated_store):
    """A stale ``ongoing`` must be re-run, not served."""
    import clawmetry.local_store as ls
    now_ms = int(time.time() * 1000)
    assert ls._is_stale_classification(
        {"outcome": "ongoing", "outcome_classified_at": now_ms - 9 * 3600_000})
    assert ls._is_stale_classification(
        {"outcome": "waiting", "outcome_classified_at": now_ms - 9 * 3600_000})


def test_a_fresh_live_label_is_served_from_the_stamp(isolated_store):
    """Within the TTL the stored label stands — this is the cost guard.

    Without it a page of 50 live rows would re-scan 50 sessions' events on
    every single read.
    """
    import clawmetry.local_store as ls
    assert not ls._is_stale_classification(
        {"outcome": "ongoing", "outcome_classified_at": int(time.time() * 1000)})


def test_settled_labels_never_re_resolve(isolated_store):
    """Only the two process-shaped labels decay.

    ``success``/``failed``/``escalated`` describe a transcript and read the
    same tomorrow; re-running them would be pure cost.
    """
    import clawmetry.local_store as ls
    old = int(time.time() * 1000) - 30 * 24 * 3600_000
    for label in ("success", "failed", "escalated"):
        assert not ls._is_stale_classification(
            {"outcome": label, "outcome_classified_at": old}), label


def test_reclassify_retires_a_dead_session_that_reads_as_ongoing(
    isolated_store, monkeypatch, tmp_path
):
    """End to end, on the store: the exact 9a3e3302 shape.

    A two-message session, last event moments old, stamped ``ongoing`` — then
    the process goes away. The label must move off "still running" on the next
    read, with no new event to trigger it (there will never be one).
    """
    import datetime as _dt
    # Point process_control at an empty sessions dir so absence of a per-pid
    # record reads as LIVE_DEAD, not "cannot tell" (which is what an absent
    # directory returns — the distinction between a container with no ~/.claude
    # mount and a terminal that was closed).
    sessions_dir = tmp_path / "claude_cfg" / "sessions"
    sessions_dir.mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude_cfg"))
    _ls, store = isolated_store
    sid = "claude_code:dead-one"

    def iso(offset):
        return (_dt.datetime.now(_dt.timezone.utc)
                - _dt.timedelta(seconds=offset)).strftime("%Y-%m-%dT%H:%M:%SZ")

    store.ingest_session({
        "agent_type": "claude_code", "session_id": sid,
        "started_at": iso(20), "last_active_at": iso(10),
        "status": "active", "total_tokens": 16, "cost_usd": 0.13,
    })
    for e in [
        {"id": "d-1", "agent_type": "claude_code", "node_id": "n",
         "agent_id": "main", "session_id": sid,
         "event_type": "session.started", "ts": iso(20)},
        {"id": "d-2", "agent_type": "claude_code", "node_id": "n",
         "agent_id": "main", "session_id": sid,
         "event_type": "model.completed", "ts": iso(10),
         "data": {"text": "Ready. What would you like me to do?"}},
    ]:
        store.ingest(e)
    store.flush()

    # No per-pid record exists for this id, so the probe reports it dead —
    # exactly what it reports for a closed terminal.
    outcome, _conf = store.reclassify_session_outcome(sid,
                                                      agent_type="claude_code")
    assert outcome != "ongoing", (
        "a session with no live process must not read as still running")


def test_iso_to_epoch_utc_naive_bool_nonfinite_and_numeric_strings():
    from datetime import datetime, timezone
    from clawmetry.outcome_classifier import _iso_to_epoch

    assert _iso_to_epoch(True) == 0.0
    assert _iso_to_epoch(False) == 0.0
    assert _iso_to_epoch(float("nan")) == 0.0
    assert _iso_to_epoch(float("inf")) == 0.0
    expected = datetime(2026, 5, 17, 10, 0, 0, tzinfo=timezone.utc).timestamp()
    assert _iso_to_epoch("2026-05-17T10:00:00") == expected
    assert _iso_to_epoch("2026-05-17T10:00:00.5z") == expected + 0.5
    assert _iso_to_epoch("1700000000") == 1700000000.0
    assert _iso_to_epoch("1700000000000") == 1700000000.0


def test_classify_session_sorts_mixed_and_offset_timestamps_chronologically():
    from clawmetry.outcome_classifier import OUTCOME_FAILED, OUTCOME_SUCCESS, classify_session

    # Reversed mixed-type timestamps: numeric epoch newer than ISO string, with
    # a tool error on the OLDEST event and 5 clean events after it. Without
    # epoch sorting, sort() silently fails and evs[-5:] sees the oldest error.
    events = [
        {"event_type": "session.ended", "ts": 1779012060.0},
        {"event_type": "model.completed", "ts": "2026-05-17T06:00:50-04:00",
         "data": {"text": "Finished cleanly."}},
        {"event_type": "tool.result", "ts": "2026-05-17T10:00:40Z",
         "data": {"status": "ok"}},
        {"event_type": "tool.result", "ts": "2026-05-17T10:00:30Z",
         "data": {"status": "ok"}},
        {"event_type": "tool.result", "ts": "2026-05-17T10:00:20Z",
         "data": {"status": "ok"}},
        {"event_type": "tool.result", "ts": "2026-05-17T10:00:10Z",
         "data": {"status": "ok"}},
        {"event_type": "tool.result", "ts": "2026-05-17T10:00:00Z",
         "data": {"error": True, "error_message": "transient early error"}},
    ]
    outcome, _ = classify_session(events, {})
    assert outcome == OUTCOME_SUCCESS

    # Offset-aware failure timestamp 06:00:55-04:00 (10:00:55Z) is LATER than
    # 10:00:05Z even though lexicographically "06:00:55" < "10:00:05".
    offset_events = [
        {"event_type": "message", "ts": "2026-05-17T10:00:05Z",
         "data": {"role": "assistant", "content": "All good."}},
        {"event_type": "message", "ts": "2026-05-17T06:00:55-04:00",
         "data": {"role": "assistant", "content": "I couldn't complete this job."}},
        {"event_type": "session.ended", "ts": "2026-05-17T10:01:00Z"},
    ]
    outcome_off, _ = classify_session(offset_events, {})
    assert outcome_off == OUTCOME_FAILED


def test_find_stuck_tool_calls_recovers_timestamp_after_missing_ts_and_tool_call_id():
    from clawmetry.outcome_classifier import find_stuck_tool_calls

    now = 1779012600.0
    events = [
        {"event_type": "tool.call", "ts": None,
         "data": {"tool_call_id": "call_late_ts", "name": "bash"}},
        {"event_type": "tool.call", "ts": now - 300,
         "data": {"tool_call_id": "call_late_ts", "name": "bash"}},
        {"event_type": "tool.call", "ts": now - 300,
         "data": {"id": "   ", "name": "bash"}},
    ]
    stuck = find_stuck_tool_calls(events, now=now, threshold_seconds=120)
    assert [cid for cid, _ in stuck] == ["call_late_ts"]


def test_find_cognitive_loops_ignores_user_messages_and_numeric_only_turns():
    from clawmetry.outcome_classifier import find_cognitive_loops

    base = 1779012000.0
    user_events = [
        {
            "session_id": "user-only",
            "event_type": "message",
            "ts": base + i * 10,
            "data": {"message": {"role": "user", "content": "please rerun the unit tests now"}},
        }
        for i in range(4)
    ]
    numeric_events = [
        {
            "session_id": "numeric-only",
            "event_type": "model.completed",
            "ts": base + i * 10,
            "data": {"text": f"{100 + i}"},
        }
        for i in range(4)
    ]
    assert find_cognitive_loops(user_events + numeric_events) == []


def test_aggregate_outcomes_normalizes_case_whitespace_and_guards_malformed_rows():
    from clawmetry.outcome_classifier import aggregate_outcomes

    agg = aggregate_outcomes([
        {"outcome": " FAILED "},
        {"outcome": "Success"},
        {"outcome": ["unhashable"]},
        "not-a-dict",
    ])
    assert agg["failed"] == 1
    assert agg["success"] == 1
    assert agg["unclassified"] == 1
    assert agg["total"] == 3
    assert agg["success_rate"] == 0.5


def test_unclassified_sessions_stay_in_total_but_do_not_finish_a_period():
    from clawmetry.outcome_classifier import outcome_trend

    pending = [{"outcome": label, "cost_usd": 1} for label in (None, " ", "unknown")]
    previous = [{"outcome": "success"}] * 3
    trend = outcome_trend(pending + [{}, {"outcome": "escalated"}], previous)
    period = trend["current"]
    assert period["total"] == 5
    assert period["unclassified"] == 4
    assert period["needed_human_rate"] == 0.2
    assert period["finished"] == period["success"] == 0
    assert period["success_rate"] == 0.0
    assert period["cost_usd"] == 3
    assert period["cost_per_finished"] is None
    assert trend["direction"] == "unknown"
