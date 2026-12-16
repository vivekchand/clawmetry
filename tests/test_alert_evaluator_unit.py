"""Pure-unit tests for ``clawmetry.alert_evaluator`` (PRD #779 PR-D pt2).

No DuckDB, no network, no daemon globals — exercises the evaluator's three
condition types + dedup memo + degenerate inputs. Runs in <1s.
"""
from __future__ import annotations

import os
import sys

import pytest


_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)


from clawmetry import alert_evaluator  # noqa: E402


# ── Helpers ────────────────────────────────────────────────────────────────────


def _rule(rid, **cond):
    """Build a DuckDB-shape rule row. ``cond`` is the condition_json body."""
    return {
        "id":             rid,
        "name":           cond.pop("name", f"rule {rid}"),
        "enabled":        cond.pop("enabled", True),
        "condition_json": cond,
    }


def _events(et, ts_offsets, *, base_ts="2026-05-13T04:00:00+00:00"):
    """Build a chronological list of events of type ``et``. ``ts_offsets`` is
    a list of integer second offsets (event[i].ts = base_ts + offsets[i]).
    Each event gets a unique id so dedup works."""
    from datetime import datetime, timedelta, timezone
    base = datetime.fromisoformat(base_ts)
    if base.tzinfo is None:
        base = base.replace(tzinfo=timezone.utc)
    out = []
    for i, off in enumerate(ts_offsets):
        ts = (base + timedelta(seconds=off)).isoformat()
        out.append({
            "id":         f"{et}-{i}-{off}",
            "event_type": et,
            "ts":         ts,
            "data":       {"i": i},
        })
    return out


# ── 1. count_over_threshold ───────────────────────────────────────────────────


def test_count_over_threshold_fires_when_above_threshold():
    rule = _rule(
        "r-count",
        type="count_over_threshold",
        event_type="error",
        threshold=5,
        window_sec=60,
        cooldown_sec=0,
    )
    events = _events("error", [0, 5, 10, 15, 20])  # 5 events in 20s
    memo = {}
    matches = alert_evaluator.evaluate([rule], events, memo)
    assert len(matches) == 1
    m = matches[0]
    assert m["rule"]["id"] == "r-count"
    assert m["event"]["id"] == "error-4-20"  # the 5th event crosses the line
    assert m["metadata"]["count"] == 5
    assert m["metadata"]["threshold"] == 5
    assert "5 'error' events" in m["summary"]


def test_count_over_threshold_no_fire_under_threshold():
    rule = _rule(
        "r-count",
        type="count_over_threshold",
        event_type="error",
        threshold=5,
        window_sec=60,
        cooldown_sec=0,
    )
    events = _events("error", [0, 5, 10])  # only 3 events
    memo = {}
    matches = alert_evaluator.evaluate([rule], events, memo)
    assert matches == []


def test_count_over_threshold_window_excludes_old_events():
    """Events outside the rolling window should NOT contribute to the count."""
    rule = _rule(
        "r-count",
        type="count_over_threshold",
        event_type="error",
        threshold=3,
        window_sec=10,  # tight 10s window
        cooldown_sec=0,
    )
    # 4 events spread across 60s — only 2 will fall inside any 10s window.
    events = _events("error", [0, 20, 40, 60])
    memo = {}
    matches = alert_evaluator.evaluate([rule], events, memo)
    assert matches == []


def test_count_over_threshold_filters_by_event_type():
    """Events of OTHER types must not contribute to the count."""
    rule = _rule(
        "r-count",
        type="count_over_threshold",
        event_type="error",
        threshold=3,
        window_sec=60,
        cooldown_sec=0,
    )
    # 2 errors + 5 non-errors in the same window — should not fire.
    events = (
        _events("error", [0, 5])
        + _events("info", [10, 15, 20, 25, 30])
    )
    memo = {}
    matches = alert_evaluator.evaluate([rule], events, memo)
    assert matches == []


# ── 2. dedup memo / cooldown ─────────────────────────────────────────────────


def test_dedup_memo_prevents_re_firing_same_event():
    """Calling evaluate() twice with the same matching events should fire only
    once (the second call's match is suppressed by the dedup memo)."""
    rule = _rule(
        "r-dedup",
        type="count_over_threshold",
        event_type="error",
        threshold=3,
        window_sec=60,
        cooldown_sec=3600,  # 1h cooldown
    )
    events = _events("error", [0, 5, 10])
    memo = {}
    first = alert_evaluator.evaluate([rule], events, memo)
    second = alert_evaluator.evaluate([rule], events, memo)
    assert len(first) == 1
    assert second == []
    # Memo bookkeeping shape
    assert "r-dedup" in memo
    assert memo["r-dedup"].get("last_event_id") == first[0]["event"]["id"]
    assert memo["r-dedup"].get("last_fired_ts", 0) > 0


def test_independent_state_per_rule():
    """Two rules firing on the same events should have independent memos."""
    rule_a = _rule(
        "r-a",
        type="count_over_threshold",
        event_type="error",
        threshold=3,
        window_sec=60,
        cooldown_sec=3600,
    )
    rule_b = _rule(
        "r-b",
        type="count_over_threshold",
        event_type="error",
        threshold=2,
        window_sec=60,
        cooldown_sec=3600,
    )
    events = _events("error", [0, 5, 10])
    memo = {}
    matches = alert_evaluator.evaluate([rule_a, rule_b], events, memo)
    rids = sorted(m["rule"]["id"] for m in matches)
    assert rids == ["r-a", "r-b"]
    # Each got its own memo entry.
    assert "r-a" in memo and "r-b" in memo
    # Second pass: both deduped.
    assert alert_evaluator.evaluate([rule_a, rule_b], events, memo) == []


def test_disabled_rule_never_fires():
    rule = _rule(
        "r-off",
        enabled=False,
        type="count_over_threshold",
        event_type="error",
        threshold=1,
        window_sec=60,
        cooldown_sec=0,
    )
    events = _events("error", [0, 5, 10])
    assert alert_evaluator.evaluate([rule], events, {}) == []


# ── 3. degenerate inputs ─────────────────────────────────────────────────────


def test_empty_rules_returns_empty():
    assert alert_evaluator.evaluate([], _events("x", [0, 1, 2]), {}) == []
    assert alert_evaluator.evaluate(None, _events("x", [0, 1, 2]), {}) == []


def test_empty_events_returns_empty():
    rule = _rule(
        "r1", type="count_over_threshold", event_type="x", threshold=1,
        window_sec=60, cooldown_sec=0,
    )
    assert alert_evaluator.evaluate([rule], [], {}) == []
    assert alert_evaluator.evaluate([rule], None, {}) == []


def test_malformed_rule_does_not_raise():
    """No id, no condition — evaluator should skip, not crash."""
    bad = [
        {},                                # no id
        {"id": "bad", "condition_json": "not-a-dict"},
        {"id": "u", "condition_json": {"type": "no_such_type"}},
    ]
    events = _events("x", [0, 5, 10])
    assert alert_evaluator.evaluate(bad, events, {}) == []


def test_none_state_raises_typeerror():
    """Pass an empty dict — None is a programmer error."""
    rule = _rule(
        "r1", type="count_over_threshold", event_type="x", threshold=1,
        window_sec=60, cooldown_sec=0,
    )
    with pytest.raises(TypeError):
        alert_evaluator.evaluate([rule], _events("x", [0]), None)


# ── 4. error_rate ────────────────────────────────────────────────────────────


def test_error_rate_fires_above_threshold():
    rule = _rule(
        "r-err",
        type="error_rate",
        threshold=0.4,           # 40% errors
        window_sec=60,
        cooldown_sec=0,
    )
    # 5 events in window: 3 errors, 2 ok → 60% error rate.
    events = (
        _events("error", [0, 5, 10])
        + _events("ok", [12, 14])
    )
    matches = alert_evaluator.evaluate([rule], events, {})
    assert len(matches) == 1
    md = matches[0]["metadata"]
    assert md["errors"] == 3
    assert md["total"] == 5
    assert md["rate"] >= 0.6


def test_error_rate_under_min_sample_does_not_fire():
    """With <5 events in window, error_rate suppresses to avoid false positives
    on trivially small samples."""
    rule = _rule(
        "r-err", type="error_rate", threshold=0.4,
        window_sec=60, cooldown_sec=0,
    )
    # 3 events, all errors — would be 100% but sample too small.
    events = _events("error", [0, 5, 10])
    assert alert_evaluator.evaluate([rule], events, {}) == []


def test_error_rate_percentage_threshold_is_normalised():
    """Threshold > 1 should be treated as a percentage (cloud-form input)."""
    rule = _rule(
        "r-err", type="error_rate",
        threshold=50,  # i.e. 50% — should be normalised to 0.5
        window_sec=60, cooldown_sec=0,
    )
    events = (
        _events("error", [0, 5, 10, 15])
        + _events("ok", [12, 14, 16, 18])
    )
    # 4 errors / 8 total = 50%, equals threshold → fires.
    matches = alert_evaluator.evaluate([rule], events, {})
    assert len(matches) == 1


def test_count_over_threshold_and_error_rate_guard_window_sec_and_condition():
    events = _events("error", [0, 5, 10, 15, 20])
    for bad_window, expected_window in (
        (None, alert_evaluator.DEFAULT_WINDOW_SEC),
        (True, alert_evaluator.DEFAULT_WINDOW_SEC),
        ("bad", alert_evaluator.DEFAULT_WINDOW_SEC),
        ("60", 60),
    ):
        cot = alert_evaluator._eval_count_over_threshold(
            {"event_type": "error", "threshold": 3, "window_sec": bad_window},
            events,
        )
        assert cot is not None and cot["metadata"]["window_sec"] == expected_window

    cot_missing = alert_evaluator._eval_count_over_threshold(
        {"event_type": "error", "threshold": 3},
        events,
    )
    assert cot_missing is not None and cot_missing["metadata"]["window_sec"] == alert_evaluator.DEFAULT_WINDOW_SEC

    err_null_cond = alert_evaluator._eval_error_rate(
        {"threshold": 0.5, "condition": None, "window_sec": "60"},
        events,
    )
    assert err_null_cond is not None and err_null_cond["metadata"]["window_sec"] == 60

    err_missing = alert_evaluator._eval_error_rate(
        {"threshold": 0.5, "condition": None},
        events,
    )
    assert err_missing is not None and err_missing["metadata"]["window_sec"] == alert_evaluator.DEFAULT_WINDOW_SEC

    # Scalar error_event_types string must match the whole string, not split chars.
    probe_events = [
        {"id": f"e{i}", "event_type": "custom_timeout" if i < 3 else "ok",
         "ts": f"2026-05-13T04:00:{i:02d}Z", "data": {}}
        for i in range(5)
    ]
    char_only_events = [
        {"id": f"c{i}", "event_type": "c" if i < 3 else "ok",
         "ts": f"2026-05-13T04:00:{i:02d}Z", "data": {}}
        for i in range(5)
    ]
    rule_scalar = {
        "threshold": 0.5,
        "window_sec": 60,
        "condition": {"error_event_types": "custom_timeout"},
    }
    assert alert_evaluator._eval_error_rate(rule_scalar, probe_events) is not None
    assert alert_evaluator._eval_error_rate(rule_scalar, char_only_events) is None


# ── 5. tool_call_pattern ─────────────────────────────────────────────────────


def test_tool_call_pattern_matches_explicit_name():
    rule = _rule(
        "r-tool",
        type="tool_call_pattern",
        tool_name="exec",
        cooldown_sec=0,
    )
    events = [
        {"id": "e1", "event_type": "tool", "ts": "2026-05-13T04:00:00+00:00",
         "data": {"tool_name": "exec", "args": {"cmd": "ls"}}},
        {"id": "e2", "event_type": "tool", "ts": "2026-05-13T04:00:01+00:00",
         "data": {"tool_name": "browser", "args": {}}},
    ]
    matches = alert_evaluator.evaluate([rule], events, {})
    assert len(matches) == 1
    assert matches[0]["event"]["id"] == "e1"


def test_tool_call_pattern_with_arg_regex():
    rule = _rule(
        "r-tool",
        type="tool_call_pattern",
        tool_name="exec",
        arg_pattern=r"rm\s+-rf",
        cooldown_sec=0,
    )
    events = [
        {"id": "e1", "event_type": "tool", "ts": "2026-05-13T04:00:00+00:00",
         "data": {"tool_name": "exec", "args": {"cmd": "ls"}}},
        {"id": "e2", "event_type": "tool", "ts": "2026-05-13T04:00:01+00:00",
         "data": {"tool_name": "exec", "args": {"cmd": "rm -rf /"}}},
    ]
    matches = alert_evaluator.evaluate([rule], events, {})
    assert len(matches) == 1
    assert matches[0]["event"]["id"] == "e2"


def test_tool_call_pattern_no_match():
    rule = _rule(
        "r-tool", type="tool_call_pattern",
        tool_name="never_called", cooldown_sec=0,
    )
    events = [
        {"id": "e1", "event_type": "tool", "ts": "2026-05-13T04:00:00+00:00",
         "data": {"tool_name": "exec", "args": {"cmd": "ls"}}},
    ]
    assert alert_evaluator.evaluate([rule], events, {}) == []


# ── 6. legacy alert_type aliasing ────────────────────────────────────────────


def test_legacy_alert_type_maps_to_count_evaluator():
    """A cloud rule with alert_type='token_velocity' (no explicit `type`) is
    treated as count_over_threshold so we at least get coverage instead of
    silently ignoring the rule."""
    rule = _rule(
        "r-legacy",
        alert_type="token_velocity",     # legacy field
        event_type="assistant",
        threshold_value=2,                # legacy field
        window_sec=60,
        cooldown_sec=0,
    )
    events = _events("assistant", [0, 5, 10])
    matches = alert_evaluator.evaluate([rule], events, {})
    assert len(matches) == 1


# ── 7. eval_score_below (eval->monitor loop) ─────────────────────────────────


def _quality(*, eval_count=0, eval_avg=None, eval_scores=None,
             classified_total=0, failed_count=0, outcome_counts=None,
             window_minutes=60, window_spend_usd=0.0):
    """Build a query_session_quality_window()-shaped dict."""
    failure_rate = (failed_count / classified_total) if classified_total else None
    return {
        "window_minutes":   window_minutes,
        "eval_count":       eval_count,
        "eval_avg":         eval_avg,
        "eval_scores":      eval_scores or [],
        "outcome_counts":   outcome_counts or {},
        "classified_total": classified_total,
        "failed_count":     failed_count,
        "failure_rate":     failure_rate,
        "window_spend_usd": window_spend_usd,
    }


def test_eval_score_below_fires_when_avg_below_threshold():
    rule = _rule(
        "r-eval",
        alert_type="eval_score_below",
        threshold_value=3,         # fire when avg < 3
        cooldown_sec=0,
    )
    q = _quality(eval_count=4, eval_avg=2.1, eval_scores=[1, 2, 2, 3.4])
    matches = alert_evaluator.evaluate([rule], [], {}, q)
    assert len(matches) == 1
    md = matches[0]["metadata"]
    assert md["avg_score"] == 2.1
    assert md["threshold"] == 3.0
    assert md["session_count"] == 4
    assert "avg eval score 2.10" in matches[0]["summary"]


def test_eval_score_below_no_fire_when_avg_at_or_above_threshold():
    rule = _rule("r-eval", alert_type="eval_score_below",
                 threshold_value=3, cooldown_sec=0)
    q = _quality(eval_count=5, eval_avg=3.0)  # exactly at threshold -> no fire
    assert alert_evaluator.evaluate([rule], [], {}, q) == []
    q2 = _quality(eval_count=5, eval_avg=4.2)
    assert alert_evaluator.evaluate([rule], [], {}, q2) == []


def test_eval_score_below_respects_min_sessions():
    """Below threshold but too few scored sessions -> no fire (single-sample
    noise guard). Default min_sessions is 3."""
    rule = _rule("r-eval", alert_type="eval_score_below",
                 threshold_value=3, cooldown_sec=0)
    q = _quality(eval_count=2, eval_avg=1.0)  # avg low, but only 2 sessions
    assert alert_evaluator.evaluate([rule], [], {}, q) == []
    # Custom min_sessions honoured.
    rule2 = _rule("r-eval2", alert_type="eval_score_below",
                  threshold_value=3, min_sessions=2, cooldown_sec=0)
    assert len(alert_evaluator.evaluate([rule2], [], {}, q)) == 1


def test_eval_score_below_no_fire_on_empty_quality():
    rule = _rule("r-eval", alert_type="eval_score_below",
                 threshold_value=3, cooldown_sec=0)
    # No quality slice fetched at all.
    assert alert_evaluator.evaluate([rule], [], {}, None) == []
    # Empty store (no scored sessions in window).
    assert alert_evaluator.evaluate([rule], [], {}, _quality()) == []


# ── 8. outcome_failure_rate (eval->monitor loop) ─────────────────────────────


def test_outcome_failure_rate_fires_above_threshold():
    rule = _rule(
        "r-out",
        alert_type="outcome_failure_rate",
        threshold_value=20,        # 20%
        cooldown_sec=0,
    )
    # 10 classified, 3 failed-ish -> 30% > 20% -> fires.
    q = _quality(classified_total=10, failed_count=3,
                 outcome_counts={"success": 7, "failed": 2, "cognitive_loop": 1})
    matches = alert_evaluator.evaluate([rule], [], {}, q)
    assert len(matches) == 1
    md = matches[0]["metadata"]
    assert md["failed_count"] == 3
    assert md["classified_total"] == 10
    assert md["failure_rate"] == 0.3
    assert md["threshold_pct"] == 20.0


def test_outcome_failure_rate_no_fire_at_or_below_threshold():
    rule = _rule("r-out", alert_type="outcome_failure_rate",
                 threshold_value=30, cooldown_sec=0)
    # 30% failure exactly equals 30% threshold -> no fire (strict exceed).
    q = _quality(classified_total=10, failed_count=3)
    assert alert_evaluator.evaluate([rule], [], {}, q) == []


def test_outcome_failure_rate_respects_min_sessions():
    rule = _rule("r-out", alert_type="outcome_failure_rate",
                 threshold_value=20, cooldown_sec=0)
    # 2 classified, both failed = 100% but below the 3-session floor.
    q = _quality(classified_total=2, failed_count=2)
    assert alert_evaluator.evaluate([rule], [], {}, q) == []


def test_outcome_failure_rate_accepts_fraction_threshold():
    """A threshold <= 1 is read as a fraction (0.2 == 20%)."""
    rule = _rule("r-out", alert_type="outcome_failure_rate",
                 threshold_value=0.2, cooldown_sec=0)
    q = _quality(classified_total=10, failed_count=3)  # 30% > 20%
    assert len(alert_evaluator.evaluate([rule], [], {}, q)) == 1


def test_outcome_failure_rate_no_fire_on_empty_quality():
    rule = _rule("r-out", alert_type="outcome_failure_rate",
                 threshold_value=20, cooldown_sec=0)
    assert alert_evaluator.evaluate([rule], [], {}, None) == []
    assert alert_evaluator.evaluate([rule], [], {}, _quality()) == []


def test_quality_rules_coexist_with_event_rules():
    """A quality rule and a count rule evaluated together both work — the
    quality rule reads ``quality``, the event rule reads ``events``."""
    qrule = _rule("r-eval", alert_type="eval_score_below",
                  threshold_value=3, cooldown_sec=0)
    erule = _rule("r-count", type="count_over_threshold", event_type="error",
                  threshold=3, window_sec=60, cooldown_sec=0)
    events = _events("error", [0, 5, 10])
    q = _quality(eval_count=4, eval_avg=2.0)
    matches = alert_evaluator.evaluate([qrule, erule], events, {}, q)
    rids = sorted(m["rule"]["id"] for m in matches)
    assert rids == ["r-count", "r-eval"]


# ── dollars_per_done_above (Harness Engineering "Watch $/done") ──────────────


def test_dollars_per_done_fires_above_threshold():
    rule = _rule("r-dpd", alert_type="dollars_per_done_above",
                 threshold_value=5, cooldown_sec=0)
    # $60 across 10 classified sessions, 6 finished -> $10/done > $5.
    q = _quality(classified_total=10,
                 outcome_counts={"success": 6, "failed": 4},
                 window_spend_usd=60.0)
    matches = alert_evaluator.evaluate([rule], [], {}, q)
    assert len(matches) == 1
    md = matches[0]["metadata"]
    assert md["dollars_per_done"] == 10.0
    assert md["basis"] == "classified_sessions"
    assert md["threshold_usd"] == 5.0


def test_dollars_per_done_no_fire_at_or_below_threshold():
    rule = _rule("r-dpd", alert_type="dollars_per_done_above",
                 threshold_value=10, cooldown_sec=0)
    q = _quality(classified_total=10,
                 outcome_counts={"success": 6, "failed": 4},
                 window_spend_usd=60.0)
    assert alert_evaluator.evaluate([rule], [], {}, q) == []


def test_dollars_per_done_underfires_with_zero_successes():
    """No finished jobs means no price; the rule must not divide by hope."""
    rule = _rule("r-dpd", alert_type="dollars_per_done_above",
                 threshold_value=1, cooldown_sec=0)
    q = _quality(classified_total=10,
                 outcome_counts={"failed": 10},
                 window_spend_usd=500.0)
    assert alert_evaluator.evaluate([rule], [], {}, q) == []


def test_dollars_per_done_respects_min_sessions():
    rule = _rule("r-dpd", alert_type="dollars_per_done_above",
                 threshold_value=1, cooldown_sec=0)
    q = _quality(classified_total=2,
                 outcome_counts={"success": 1, "failed": 1},
                 window_spend_usd=100.0)
    assert alert_evaluator.evaluate([rule], [], {}, q) == []


# ── 9. cooldown=0, UTC ordering, malformed/non-finite guards ──────────────────


def test_zero_cooldown_fires_on_distinct_subsequent_event_while_deduping_same():
    """Explicit cooldown_sec=0 disables the time lockout instead of falling
    back to DEFAULT_COOLDOWN_SEC (3600s), while last_event_id dedup still
    suppresses repeats of the same triggering event."""
    rule = _rule(
        "r-zero-cd",
        type="count_over_threshold",
        event_type="error",
        threshold=2,
        window_sec=60,
        cooldown_sec=0,
    )
    memo = {}
    batch1 = _events("error", [0, 5])
    first = alert_evaluator.evaluate([rule], batch1, memo)
    assert len(first) == 1
    assert first[0]["event"]["id"] == "error-1-5"

    # Re-evaluating the same triggering event is still suppressed by event-id dedup.
    assert alert_evaluator.evaluate([rule], batch1, memo) == []

    # A distinct subsequent batch fires immediately when cooldown_sec is 0.
    batch2 = _events("error", [10, 15], base_ts="2026-05-13T04:01:00+00:00")
    for idx, ev in enumerate(batch2):
        ev["id"] = f"error-next-{idx}"
    second = alert_evaluator.evaluate([rule], batch2, memo)
    assert len(second) == 1
    assert second[0]["event"]["id"] == "error-next-1"


def test_malformed_non_dict_rules_and_events_do_not_crash_valid_siblings():
    valid_rule = _rule(
        "r-ok",
        type="count_over_threshold",
        event_type="error",
        threshold=1,
        window_sec=60,
        cooldown_sec=0,
    )
    valid_event = {
        "id": "e-ok",
        "event_type": "error",
        "ts": "2026-05-13T04:00:00+00:00",
        "data": {},
    }
    matches = alert_evaluator.evaluate(
        [None, "bad-rule", valid_rule],
        [None, "bad-event", valid_event],
        {},
    )
    assert len(matches) == 1
    assert matches[0]["rule"]["id"] == "r-ok"
    assert matches[0]["event"]["id"] == "e-ok"


def test_mixed_timezone_offsets_sort_in_utc_order_for_windows():
    """ISO timestamps with different offsets must sort by UTC instant, not
    lexicographically, so rolling windows neither mis-attribute nor include
    events from outside the window."""
    rule = _rule(
        "r-tz",
        type="count_over_threshold",
        event_type="error",
        threshold=3,
        window_sec=30,
        cooldown_sec=0,
    )
    # 04:00:00+02:00 is 02:00:00Z, five minutes before the two 02:05Z events.
    spread = [
        {"id": "early-offset", "event_type": "error",
         "ts": "2026-05-13T04:00:00+02:00", "data": {}},
        {"id": "later-1", "event_type": "error",
         "ts": "2026-05-13T02:05:00Z", "data": {}},
        {"id": "later-2", "event_type": "error",
         "ts": "2026-05-13T02:05:10Z", "data": {}},
    ]
    assert alert_evaluator.evaluate([rule], spread, {}) == []

    # When all three truly fall inside 30s UTC, the latest UTC event triggers.
    clustered = [
        {"id": "early-offset", "event_type": "error",
         "ts": "2026-05-13T04:00:00+02:00", "data": {}},
        {"id": "mid-utc", "event_type": "error",
         "ts": "2026-05-13T02:00:10Z", "data": {}},
        {"id": "late-utc", "event_type": "error",
         "ts": "2026-05-13T02:00:20Z", "data": {}},
    ]
    matches = alert_evaluator.evaluate([rule], clustered, {})
    assert len(matches) == 1
    assert matches[0]["event"]["id"] == "late-utc"


def test_error_rate_and_tool_pattern_tolerate_non_string_fields():
    err_rule = _rule(
        "r-err-int-status",
        type="error_rate",
        threshold=0.5,
        window_sec=60,
        cooldown_sec=0,
    )
    events = [
        {"id": "e1", "event_type": "http", "ts": "2026-05-13T04:00:00Z",
         "data": {"status": 200}},
        {"id": "e2", "event_type": "http", "ts": "2026-05-13T04:00:01Z",
         "data": {"status": 201}},
        {"id": "e3", "event_type": "error", "ts": "2026-05-13T04:00:02Z",
         "data": {"status": 500}},
        {"id": "e4", "event_type": "error", "ts": "2026-05-13T04:00:03Z",
         "data": {}},
        {"id": "e5", "event_type": "error", "ts": "2026-05-13T04:00:04Z",
         "data": {}},
    ]
    matches = alert_evaluator.evaluate([err_rule], events, {})
    assert len(matches) == 1
    assert matches[0]["metadata"]["errors"] == 3
    assert matches[0]["metadata"]["total"] == 5

    tool_rule = _rule(
        "r-tool-int-name",
        type="tool_call_pattern",
        tool_name="exec",
        cooldown_sec=0,
    )
    tool_events = [
        {"id": "t1", "event_type": "tool", "ts": "2026-05-13T04:00:00Z",
         "data": {"tool_name": 123}},
        {"id": "t2", "event_type": "tool", "ts": "2026-05-13T04:00:01Z",
         "data": {"tool_name": "exec"}},
    ]
    tool_matches = alert_evaluator.evaluate([tool_rule], tool_events, {})
    assert len(tool_matches) == 1
    assert tool_matches[0]["event"]["id"] == "t2"


def test_non_finite_and_bool_thresholds_or_metrics_never_fail_open():
    q = _quality(
        eval_count=10,
        eval_avg=1.0,
        classified_total=10,
        failed_count=5,
        outcome_counts={"success": 5, "failed": 5},
        window_spend_usd=100.0,
    )
    q["session_duration_p95_sec"] = 600.0
    q["timed_sessions"] = 5
    sig_win = {"turns": 50, "matches": 25, "rate": 0.5, "window_minutes": 60}

    for bad_thr in (float("nan"), float("inf"), float("-inf"), "NaN", "inf", True, False):
        rules = [
            _rule("r-eval", alert_type="eval_score_below", threshold=bad_thr, cooldown_sec=0),
            _rule("r-fail", alert_type="outcome_failure_rate", threshold=bad_thr, cooldown_sec=0),
            _rule("r-dpd", alert_type="dollars_per_done_above", threshold=bad_thr, cooldown_sec=0),
            _rule("r-lat", alert_type="latency_p95_above", threshold=bad_thr, cooldown_sec=0),
            _rule("r-sig", alert_type="signal_rate_above", signal="frustration", threshold=bad_thr, cooldown_sec=0),
            _rule("r-cv", type="cost_velocity", threshold=bad_thr, window_sec=60, cooldown_sec=0),
        ]
        ev = [{"id": "c1", "event_type": "tool", "ts": "2026-05-13T04:00:00Z", "cost_usd": 10.0}]
        assert alert_evaluator.evaluate(
            rules, ev, {}, q, signals={"r-sig": sig_win}
        ) == []

    # Non-finite measured values in quality / signal slices must not fail open.
    nan_q = _quality(
        eval_count=10,
        eval_avg=float("nan"),
        classified_total=10,
        failed_count=5,
        outcome_counts={"success": 5, "failed": 5},
        window_spend_usd=float("nan"),
    )
    nan_q["failure_rate"] = float("nan")
    nan_q["session_duration_p95_sec"] = float("nan")
    nan_q["timed_sessions"] = 5
    nan_sig = {"turns": 50, "matches": 25, "rate": float("nan"), "window_minutes": 60}
    rules = [
        _rule("r-eval", alert_type="eval_score_below", threshold=3, cooldown_sec=0),
        _rule("r-fail", alert_type="outcome_failure_rate", threshold=20, cooldown_sec=0),
        _rule("r-dpd", alert_type="dollars_per_done_above", threshold=5, cooldown_sec=0),
        _rule("r-lat", alert_type="latency_p95_above", threshold=5, cooldown_sec=0),
        _rule("r-sig", alert_type="signal_rate_above", signal="frustration", threshold=0.1, cooldown_sec=0),
    ]
    assert alert_evaluator.evaluate(
        rules, [], {}, nan_q, signals={"r-sig": nan_sig}
    ) == []


def test_quality_window_minutes_clamps_positive_and_flattens_config_fields():
    seen_windows = []

    def quality_for(window_minutes, runtime):
        seen_windows.append(window_minutes)
        return _quality(eval_count=4, eval_avg=2.0, window_minutes=window_minutes)

    r_zero = _rule("r-w0", alert_type="eval_score_below", threshold=3, window_minutes=0, cooldown_sec=0)
    r_neg = _rule("r-wn", alert_type="eval_score_below", threshold=3, window_minutes=-15, cooldown_sec=0)
    matches = alert_evaluator.evaluate([r_zero, r_neg], [], {}, quality_for=quality_for)
    assert seen_windows == [1]
    assert len(matches) == 2
    assert all(m["metadata"]["window_minutes"] == 1 for m in matches)

    flattened = alert_evaluator.flatten_condition({
        "type": "tool_call_pattern",
        "cooldown_sec": 30,
        "config": {
            "tool_name": "exec",
            "arg_pattern": "deploy",
            "min_severity": "critical",
            "cooldown_sec": 999,
            "error_event_types": ["tool_timeout"],
        },
    })
    assert flattened["tool_name"] == "exec"
    assert flattened["arg_pattern"] == "deploy"
    assert flattened["min_severity"] == "critical"
    assert flattened["error_event_types"] == ["tool_timeout"]
    assert flattened["cooldown_sec"] == 30


def test_parse_iso_ts_accepts_compact_offsets_fractions_and_numeric_epochs():
    from datetime import datetime, timezone

    expected = datetime(2026, 5, 13, 4, 28, 43, tzinfo=timezone.utc).timestamp()
    assert alert_evaluator._parse_iso_ts("2026-05-13T06:28:43+0200") == pytest.approx(expected)
    assert alert_evaluator._parse_iso_ts("2026-05-12T23:28:43-0500") == pytest.approx(expected)
    assert alert_evaluator._parse_iso_ts("2026-05-13T04:28:43.5Z") == pytest.approx(expected + 0.5)
    assert alert_evaluator._parse_iso_ts("2026-05-13T04:28:43.123456789+00:00") == pytest.approx(
        expected + 0.123456
    )

    assert alert_evaluator._parse_iso_ts(int(expected)) == pytest.approx(expected)
    assert alert_evaluator._parse_iso_ts(expected + 0.25) == pytest.approx(expected + 0.25)
    assert alert_evaluator._parse_iso_ts(int(expected * 1000)) == pytest.approx(expected)

    for bad in (None, "", "   ", True, False, float("nan"), float("inf"), float("-inf"), -10, -10.5):
        assert alert_evaluator._parse_iso_ts(bad) is None


def test_numeric_epoch_and_compact_offset_timestamps_drive_rolling_windows_and_signals():
    import time as _time
    from datetime import datetime, timezone

    rule = _rule(
        "r-epoch",
        type="count_over_threshold",
        event_type="error",
        threshold=3,
        window_sec=30,
        cooldown_sec=0,
    )
    base = datetime(2026, 5, 13, 4, 0, 0, tzinfo=timezone.utc).timestamp()
    events = [
        {"id": "compact-early", "event_type": "error", "ts": "2026-05-13T06:00:00+0200", "data": {}},
        {"id": "epoch-sec", "event_type": "error", "ts": base + 10.0, "data": {}},
        {"id": "epoch-ms", "event_type": "error", "ts": int((base + 20) * 1000), "data": {}},
    ]
    matches = alert_evaluator.evaluate([rule], events, {})
    assert len(matches) == 1
    assert matches[0]["event"]["id"] == "epoch-ms"

    now = _time.time()
    sig_rule = _rule(
        "r-sig-epoch",
        type="stuck_session",
        threshold=1,
        window_minutes=30,
        cooldown_sec=0,
    )
    stale_sig = {
        "session_id": "s-stale",
        "signature": "daemon_stuck",
        "severity": "warning",
        "last_seen": now - 7200,
    }
    fresh_sig = {
        "session_id": "s-fresh",
        "signature": "daemon_stuck",
        "severity": "warning",
        "last_seen": int((now - 60) * 1000),
    }
    assert alert_evaluator.evaluate([sig_rule], [], {}, loop_signals=[stale_sig]) == []
    sig_matches = alert_evaluator.evaluate([sig_rule], [], {}, loop_signals=[stale_sig, fresh_sig])
    assert len(sig_matches) == 1
    assert sig_matches[0]["event"]["session_id"] == "s-fresh"
