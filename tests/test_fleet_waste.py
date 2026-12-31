"""Fleet loop and retry cost roll-up (REQ-EVD-WASTE-001).

The fixture fleet is small enough to check by hand: a looping
session whose waste is an exact fraction of a known cost, a
repeated-failure session, a no-progress session, a clean session and
an unpriced looping session. The roll-up's totals, splits and
provenance stamps must match the hand arithmetic, and an unpriced
session must contribute counts and no money, never a zero.
"""
from __future__ import annotations

import json
import os
import sys
from types import SimpleNamespace

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from clawmetry import fleet_waste as fw  # noqa: E402


# ── event builders, store shape, newest-first (as in test_detectors) ───────

def _ts(i: int) -> str:
    return f"2026-06-11T10:{i // 60:02d}:{i % 60:02d}"


def _tool_call(name, args=None, i=0):
    return {"event_type": "tool_call", "ts": _ts(i),
            "data": {"tool": name, "args": args or {}}}


def _tool_result(is_error=False, tool="", i=0):
    d = {"is_error": is_error}
    if tool:
        d["tool"] = tool
    return {"event_type": "tool_result", "ts": _ts(i), "data": d}


def _newest_first(chronological):
    return list(reversed(chronological))


def _loop_events():
    # Five identical Bash calls: stuck_loop, repeats 5, wasted 4 of 5.
    return _newest_first(
        [_tool_call("Bash", {"cmd": "git status"}, i) for i in range(5)])


def _failure_events():
    # Four Bash calls with different commands, each failing:
    # repeated_tool_failure, failures 4, wasted 3 of 4.
    chrono = []
    for i in range(4):
        chrono.append(_tool_call("Bash", {"cmd": f"git push attempt {i}"},
                                 i * 2))
        chrono.append(_tool_result(is_error=True, tool="Bash", i=i * 2 + 1))
    return _newest_first(chrono)


def _no_progress_events():
    # Twenty five read-only calls, no writes: no_progress, wasted 25 of 25.
    return _newest_first(
        [_tool_call("Read", {"p": f"/f{i}"}, i) for i in range(25)])


def _clean_events():
    return _newest_first([
        {"event_type": "user", "ts": _ts(0),
         "data": {"role": "user", "content": "look at the file"}},
        _tool_call("Read", {"p": "/f0"}, 1),
        _tool_result(is_error=False, tool="Read", i=2),
        {"event_type": "assistant", "ts": _ts(3),
         "data": {"role": "assistant",
                  "content": [{"type": "text", "text": "done"}]}},
    ])


def _fleet():
    return [
        {"session_id": "claude_code:a", "runtime": "claude_code",
         "node_id": "node-1", "started_at": "2026-12-30T10:00:00Z",
         "cost_usd": 10.0, "cost_basis": "measured", "events": _loop_events()},
        {"session_id": "codex:b", "runtime": "codex",
         "node_id": "node-1", "started_at": "2026-12-30T11:00:00Z",
         "cost_usd": 8.0, "cost_basis": "measured",
         "events": _failure_events()},
        {"session_id": "claude_code:c", "runtime": "claude_code",
         "node_id": "node-2", "started_at": "2026-12-30T12:00:00Z",
         "cost_usd": 25.0, "cost_basis": "measured",
         "events": _no_progress_events()},
        {"session_id": "codex:d", "runtime": "codex",
         "node_id": "node-2", "started_at": "2026-12-30T13:00:00Z",
         "cost_usd": 5.0, "cost_basis": "measured", "events": _clean_events()},
        {"session_id": "claude_code:e", "runtime": "claude_code",
         "node_id": "node-2", "started_at": "2026-12-29T09:00:00Z",
         "cost_usd": None, "cost_basis": None, "events": _loop_events()},
    ]


# ── per-kind wasted-call rules ──────────────────────────────────────────────

def test_wasted_call_rules():
    assert fw.wasted_calls_for(
        {"kind": "stuck_loop",
         "evidence": {"pattern": "identical", "repeats": 5}}) == 4
    assert fw.wasted_calls_for(
        {"kind": "stuck_loop",
         "evidence": {"pattern": "cycle", "cycle": ["A", "B"],
                      "repeats": 3}}) == 4
    assert fw.wasted_calls_for(
        {"kind": "repeated_tool_failure", "evidence": {"failures": 4}}) == 3
    assert fw.wasted_calls_for(
        {"kind": "no_progress", "evidence": {"tool_calls": 25}}) == 25
    assert fw.wasted_calls_for({"kind": "stuck_loop", "evidence": {}}) == 0
    assert fw.wasted_calls_for({"kind": "other", "evidence": {}}) == 0
    assert fw.wasted_calls_for("junk") == 0


# ── the roll-up, checked against hand arithmetic ────────────────────────────

def test_rollup_totals_match_hand_arithmetic():
    report = fw.rollup(_fleet())
    assert report["sessions"] == 5
    assert report["sessions_flagged"] == 4
    assert report["wasted_calls"] == 4 + 3 + 25 + 0 + 4
    assert report["waste_usd"] == 8.0 + 6.0 + 25.0
    assert report["sessions_priced"] == 4
    assert report["sessions_unpriced"] == 1


def test_rollup_splits_by_node_runtime_and_kind():
    report = fw.rollup(_fleet())
    node1 = report["by_node"]["node-1"]
    assert (node1["sessions"], node1["sessions_flagged"],
            node1["wasted_calls"], node1["waste_usd"]) == (2, 2, 7, 14.0)
    node2 = report["by_node"]["node-2"]
    assert (node2["sessions"], node2["sessions_flagged"],
            node2["wasted_calls"], node2["waste_usd"]) == (3, 2, 29, 25.0)
    assert report["by_runtime"]["claude_code"]["waste_usd"] == 33.0
    assert report["by_runtime"]["codex"]["waste_usd"] == 6.0
    assert report["by_kind"]["stuck_loop"] == {"sessions": 2, "wasted_calls": 8}
    assert report["by_kind"]["repeated_tool_failure"] == {
        "sessions": 1, "wasted_calls": 3}
    assert report["by_kind"]["no_progress"] == {
        "sessions": 1, "wasted_calls": 25}


def test_provenance_stamps_are_honest():
    report = fw.rollup(_fleet())
    prov = report["provenance"]
    assert prov["wasted_calls"]["basis"] == "measured"
    assert prov["sessions_flagged"]["basis"] == "measured"
    # Apportioned money is an estimate even over measured costs, and
    # the formula on the stamp says why.
    assert prov["waste_usd"]["basis"] == "estimated"
    assert "evenly" in prov["waste_usd"]["formula"]


def test_unpriced_only_bucket_reports_unknown_money():
    report = fw.rollup([_fleet()[-1]])
    assert report["sessions_flagged"] == 1
    assert report["wasted_calls"] == 4
    assert report["waste_usd"] is None
    assert report["provenance"]["waste_usd"]["basis"] == "unknown"


def test_window_filter_excludes_outside_sessions():
    report = fw.rollup(_fleet(), since="2026-12-30T00:00:00Z")
    assert report["sessions"] == 4
    assert report["sessions_flagged"] == 3
    assert report["wasted_calls"] == 32
    assert report["waste_usd"] == 39.0


def test_money_is_capped_at_session_cost():
    # Overlapping kinds on the same calls must not price a session
    # above its own recorded cost.
    bundle = {"session_id": "claude_code:x", "runtime": "claude_code",
              "node_id": "node-1", "started_at": "2026-12-30T10:00:00Z",
              "cost_usd": 10.0, "cost_basis": "measured", "tool_calls": 5,
              "incidents": [
                  {"kind": "stuck_loop",
                   "evidence": {"pattern": "identical", "repeats": 5}},
                  {"kind": "no_progress", "evidence": {"tool_calls": 5}},
              ]}
    row = fw.session_waste(bundle)
    assert row["wasted_calls"] == 9
    assert row["waste_usd"] == 10.0


# ── store glue ──────────────────────────────────────────────────────────────

class _FakeStore:
    def __init__(self, rows, events_by_session):
        self._rows = rows
        self._events = events_by_session

    def query_sessions_table(self, limit=200):
        return self._rows[:limit]

    def query_events(self, session_id=None, limit=2000):
        return self._events.get(session_id, [])


def test_sessions_from_store_pricing_rules():
    rows = [
        {"session_id": "claude_code:a", "agent_type": "claude_code",
         "started_at": "2026-12-30T10:00:00Z", "cost_usd": 10.0,
         "total_tokens": 5000, "node_id": "node-1"},
        {"session_id": "codex:b", "agent_type": "codex",
         "started_at": "2026-12-30T11:00:00Z", "cost_usd": 0.0,
         "total_tokens": 9000, "node_id": "node-1"},
        {"session_id": "codex:c", "agent_type": "codex",
         "started_at": "2026-12-30T12:00:00Z", "cost_usd": 0.0,
         "total_tokens": 0, "node_id": "node-1"},
    ]
    events = {"claude_code:a": _loop_events(), "codex:b": _loop_events(),
              "codex:c": _clean_events()}
    bundles = fw.sessions_from_store(_FakeStore(rows, events))
    by_id = {b["session_id"]: b for b in bundles}
    assert by_id["claude_code:a"]["cost_usd"] == 10.0
    # Tokens but no cost: a hole, not a measurement.
    assert by_id["codex:b"]["cost_usd"] is None
    # No tokens and no cost: a genuinely free session, priced at zero.
    assert by_id["codex:c"]["cost_usd"] == 0.0
    report = fw.rollup(bundles)
    assert report["by_runtime"]["claude_code"]["waste_usd"] == 8.0
    assert report["sessions_unpriced"] == 1


# ── CLI: clawmetry report --waste ───────────────────────────────────────────

def test_report_waste_cli_json(monkeypatch, capsys):
    from clawmetry.cli_cmds import _common as c
    from clawmetry.cli_cmds import report as report_cmd

    rows = [{"session_id": "claude_code:a", "agent_type": "claude_code",
             "started_at": "2026-12-30T10:00:00Z", "cost_usd": 10.0,
             "total_tokens": 5000, "node_id": "node-1"}]
    store = _FakeStore(rows, {"claude_code:a": _loop_events()})
    monkeypatch.setattr(c, "get_read_store", lambda: (store, "direct"))
    args = SimpleNamespace(waste=True, all=True, since=None, until=None,
                           as_json=True)
    assert report_cmd.run(args) == c.EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["sessions"] == 1
    assert payload["sessions_flagged"] == 1
    assert payload["wasted_calls"] == 4
    assert payload["waste_usd"] == 8.0
    assert payload["provenance"]["waste_usd"]["basis"] == "estimated"
