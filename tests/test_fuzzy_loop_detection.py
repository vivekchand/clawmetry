"""Fuzzy stuck-loop detection (REQ-EVD-LOOP-001).

The exact args hash misses any loop that perturbs its arguments. The
fuzzy path normalises volatile values only (timestamps, ids, retry
counters) and adds a token-similarity run, so perturbed loops fire with
pattern ``similar`` while changing work (new search queries, varied
files, the next page) stays quiet. Event shapes mirror
tests/test_detectors.py: store on-the-wire dicts, newest-first.
"""
from __future__ import annotations

import os
import sys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from clawmetry import detectors  # noqa: E402

SID = "claude_code:fuzzy-1"


def _ts(i: int) -> str:
    return f"2026-06-11T10:{i // 60:02d}:{i % 60:02d}"


def _call(name, args=None, i=0):
    return {"event_type": "tool_call", "ts": _ts(i),
            "data": {"tool": name, "args": args or {}}}


def _result(is_error=False, tool="", text="", i=0):
    d = {"is_error": is_error}
    if tool:
        d["tool"] = tool
    if text:
        d["output"] = text
    return {"event_type": "tool_result", "ts": _ts(i), "data": d}


def _run(chrono):
    return detectors.stuck_loop(list(reversed(chrono)), SID, "claude_code")


def _retry_series(arg_for, n=4, tool="Bash"):
    chrono = []
    for k in range(n):
        chrono.append(_call(tool, arg_for(k), 2 * k))
        chrono.append(_result(True, tool, "connection refused", 2 * k + 1))
    return chrono


def test_perturbed_loop_in_command_fires_as_similar():
    inc = _run(_retry_series(
        lambda k: {"command": f"curl -s https://api.example.com/health?attempt={k + 1}"}))
    assert inc is not None
    assert inc["evidence"]["pattern"] == "similar"
    assert inc["evidence"]["match_basis"] == "args_similarity"
    assert inc["evidence"]["repeats"] == 4


def test_perturbed_loop_volatile_field_fires_as_similar():
    inc = _run(_retry_series(
        lambda k: {"command": "deploy.sh --prod", "ts": 1735689600 + 60 * k}))
    assert inc is not None
    assert inc["evidence"]["pattern"] == "similar"
    assert inc["evidence"]["match_basis"] == "normalised_args"


def test_perturbed_loop_volatile_string_fields_fire():
    inc = _run(_retry_series(
        lambda k: {"command": "run-job", "request_id": f"req-{k}",
                   "nonce": f"n-{k}"}, tool="Bash"))
    assert inc is not None
    assert inc["evidence"]["pattern"] == "similar"


def test_exact_repeats_still_report_identical_not_similar():
    chrono = [_call("Bash", {"command": "git status"}, i) for i in range(5)]
    inc = _run(chrono)
    assert inc is not None
    assert inc["evidence"]["pattern"] == "identical"


def test_changing_search_queries_stay_quiet():
    chrono = [_call("WebSearch", {"query": f"boxes {k}"}, k) for k in range(6)]
    assert _run(chrono) is None


def test_varied_file_reads_stay_quiet():
    paths = ["/w/app.py", "/w/lib/util.py", "/w/tests/test_app.py",
             "/w/docs/guide.md"]
    chrono = [_call("Read", {"file_path": p}, k) for k, p in enumerate(paths)]
    assert _run(chrono) is None


def test_distinct_commands_stay_quiet():
    cmds = ["pytest tests/test_a.py -q", "pytest tests/test_b.py -q",
            "pytest tests/test_c.py -q", "pytest tests/test_d.py -q"]
    chrono = [_call("Bash", {"command": c}, k) for k, c in enumerate(cmds)]
    assert _run(chrono) is None


def test_two_similar_calls_are_below_threshold():
    inc = _run(_retry_series(
        lambda k: {"command": "deploy.sh --prod", "ts": 1735689600 + 60 * k},
        n=2))
    assert inc is None


def test_args_norm_collapses_only_volatile_values():
    a = detectors._args_norm({"command": "deploy.sh", "ts": 1735689600,
                              "attempt": 1, "offset": 100})
    b = detectors._args_norm({"command": "deploy.sh", "ts": 1735689999,
                              "attempt": 9, "offset": 100})
    assert a == b
    c = detectors._args_norm({"command": "deploy.sh", "ts": 1735689600,
                              "attempt": 1, "offset": 200})
    assert a != c, "a content number (offset) must stay distinguishing"
    q1 = detectors._args_norm({"query": "boxes 0"})
    q2 = detectors._args_norm({"query": "boxes 1"})
    assert q1 != q2, "changing query text is different work"
    u1 = detectors._args_norm({"id": "3f9c1e2a-1111-4222-8333-444455556666"})
    u2 = detectors._args_norm({"id": "9a8b7c6d-5555-4444-3333-222211110000"})
    assert u1 == u2


def test_fuzzy_threshold_is_configurable():
    chrono = _retry_series(
        lambda k: {"command": f"curl -s https://api.example.com/health?attempt={k + 1}"})
    steps = detectors.normalize_events(list(reversed(chrono)))
    th = detectors.resolve_thresholds("claude_code")
    th["fuzzy_similarity"] = 1.1  # nothing can reach it
    assert detectors.stuck_loop(list(reversed(chrono)), SID, "claude_code",
                                thresholds=th, steps=steps) is None


def test_otlp_unknown_args_marker_is_never_a_fuzzy_loop():
    """Ten calls whose arguments were never seen carry a unique marker id.
    Normalising volatile ids must not turn them into one repeated call."""
    from clawmetry import detectors

    events = [
        {"event_type": "tool_call", "timestamp": float(i),
         "data": {"tool": "Read",
                  "args": {"_otlp_args_unknown": "%032x" % (i + 1)}}}
        for i in range(10)
    ]
    assert detectors.stuck_loop(events, "s-unk", "claude_code") is None
    assert detectors._args_are_known({"_otlp_args_unknown": True}) is False
    assert detectors._args_are_known(None) is False
    assert detectors._args_are_known({"path": "a"}) is True
