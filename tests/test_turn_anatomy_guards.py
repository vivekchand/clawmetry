"""Regression tests for defensive parsing in routes/turn_anatomy.py."""

from __future__ import annotations

import math

import pytest

import routes.turn_anatomy as ta


@pytest.mark.parametrize("bad_ts", [None, True, False, float("nan"), float("inf"), float("-inf"), "not-a-ts", ""])
def test_ts_ms_rejects_bool_nonfinite_and_invalid_values(bad_ts):
    assert ta._ts_ms(bad_ts) is None


def test_ts_ms_normalizes_iso_variants_and_numeric_epochs():
    expected_ms = 1_700_000_000_123
    assert ta._ts_ms("2023-11-14T22:13:20.12345z") == expected_ms
    assert ta._ts_ms(" 2023-11-14T22:13:20.12345+0000 ") == expected_ms
    assert ta._ts_ms("2023-11-14T22:13:20.12345") == expected_ms
    assert ta._ts_ms(0) == 0
    assert ta._ts_ms(1_700_000_000) == 1_700_000_000_000
    assert ta._ts_ms(1_700_000_000_000) == 1_700_000_000_000


def test_build_turns_guards_malformed_rows_and_metrics():
    assert ta._build_turns(None) == []
    assert ta._build_turns("bad") == []

    t = 1_700_000_000_000
    rows = [
        None,
        "bad-row",
        {"event_type": "prompt.submitted", "ts": "2023-11-14T22:13:20z", "data": {"finalPromptText": "hello"}},
        {
            "event_type": "waiting_on_user",
            "ts": t + 100,
            "data": {"tool": "Bash", "duration_ms": float("nan")},
        },
        {
            "event_type": "waiting_on_user",
            "ts": t + 200,
            "data": {"tool": "Read", "duration_ms": True},
        },
        {
            "event_type": "waiting_on_user",
            "ts": t + 300,
            "data": {"tool": "Edit", "duration_ms": -50},
        },
        {
            "event_type": "model.completed",
            "ts": t + 400,
            "cost_usd": float("nan"),
            "token_count": True,
            "data": {"role": "assistant"},
        },
        {
            "event_type": "model.completed",
            "ts": t + 500,
            "cost_usd": "bad-float",
            "token_count": -10,
            "model": "claude",
            "data": {"role": "assistant"},
        },
    ]
    turns = ta._build_turns(rows)
    assert len(turns) == 1
    turn = turns[0]
    assert math.isfinite(turn["total_cost"])
    assert turn["total_cost"] == 0.0
    assert turn["total_tokens"] == 0
    assert turn["waiting_on_you_ms"] == 0

    # Non-finite ts values fall back without raising during sorting/turn build.
    nan_turns = ta._build_turns([
        {"event_type": "prompt.submitted", "ts": float("nan"), "data": {"finalPromptText": "nan"}},
        {"event_type": "model.completed", "ts": float("inf"), "cost_usd": 1.5, "token_count": 10, "data": {"role": "assistant"}},
    ])
    assert len(nan_turns) == 1
    assert nan_turns[0]["total_cost"] == 1.5
    assert nan_turns[0]["total_tokens"] == 10


def test_api_turn_anatomy_stalled_skips_nondict_rows_and_non_str_session_id(monkeypatch):
    from flask import Flask

    app = Flask(__name__)
    app.register_blueprint(ta.bp_turn_anatomy)
    old_ms = 1_600_000_000_000
    now_ms = old_ms + 30 * 60 * 1000
    monkeypatch.setattr(ta, "_now_ms", lambda: now_ms)
    monkeypatch.setattr(
        ta,
        "_events_for",
        lambda limit=6000: [
            None,
            123,
            {"session_id": 456, "event_type": "prompt.submitted", "ts": old_ms},
            {"session_id": "sess-ok", "event_type": "prompt.submitted", "ts": old_ms, "data": {}},
        ],
    )
    client = app.test_client()
    resp = client.get("/api/turn-anatomy/stalled?min=5")
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["available"] is True
    assert [s["session_id"] for s in payload["stalled"]] == ["sess-ok"]
