"""Every baseline the Anomaly Detection card reads must actually be served.

Founder screenshot 2026-09-07, hosted Home: the "🔍 Anomaly Detection" card
showed an **all clear** badge above the words *"Collecting baseline data..."*.
It was not collecting anything. It would have said that forever.

`/api/anomalies` has two paths. The fallback
(`dashboard.py::_detect_and_store_anomalies`) returns `baseline_cost_7d`,
`baseline_tokens_7d`, `baseline_sessions_per_day_7d` and friends — the names
`app.js` reads. The DuckDB fast path returned exactly one key,
`cost_7d_avg_usd`, which the frontend never looks at. Once the local store
became the default the fast path always won, every key the card checks was
`undefined`, and the card fell through to its placeholder:

    blEl.innerHTML = blHtml || '...Collecting baseline data...'

Measured on a real store after the fix: cost 4.877039, tokens 30226.43,
sessions/day 30.02 across 162 sessions — none of which the card could show.

This is the same class as the false-empty-tab burn: a store fast path that
returns a NARROWER shape than the fallback it replaced, where the missing part
renders as a plausible "still working on it" rather than as an error.

The guard is derived from the frontend, so a baseline key added to the card
later is covered without editing this test.
"""
from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
APP_JS = (REPO / "clawmetry" / "static" / "js" / "app.js").read_text(encoding="utf-8")
USAGE = (REPO / "routes" / "usage.py").read_text(encoding="utf-8")


def _keys_the_card_reads():
    """Every `baselines.<key>` the frontend dereferences."""
    return sorted(set(re.findall(r"\bbaselines\.(\w+)", APP_JS)))


def _fast_path_baselines_block():
    """The emitted dict only — `#` comments stripped.

    The block carries a comment naming the keys it deliberately does NOT emit,
    and an assertion matching raw text would fail on that explanation. (Third
    time this has bitten in one session: assert on code, not on the prose that
    describes it.)
    """
    i = USAGE.index("    baselines = {")
    j = USAGE.index("    }", i)
    return "\n".join(
        ln for ln in USAGE[i:j].splitlines() if not ln.lstrip().startswith("#")
    )


def test_the_card_reads_some_baselines():
    keys = _keys_the_card_reads()
    assert keys, "no baselines.<key> reads found in app.js — guard lost its subject"


def test_every_key_the_card_reads_is_served_by_the_fast_path():
    block = _fast_path_baselines_block()
    missing = [k for k in _keys_the_card_reads() if f'"{k}"' not in block]
    assert not missing, (
        f"the /api/anomalies local-store fast path does not emit {missing}, but "
        "app.js reads them. Every one that is absent is `undefined` in the "
        "browser, and the card renders 'Collecting baseline data...' — a "
        "placeholder that never resolves, on a node with plenty of data."
    )


def test_the_legacy_key_is_kept_as_an_alias():
    assert '"cost_7d_avg_usd"' in _fast_path_baselines_block(), (
        "cost_7d_avg_usd was the fast path's only key for a long time; keep it "
        "so anything written against it does not break"
    )


def test_error_rate_is_absent_rather_than_zero():
    """A gap must not be served as a measurement.

    The fallback derives error-rate baselines from stored error events. The
    fast path cannot read those, so it omits the keys. Emitting 0.0 would
    render as "0% errors" — a claim, not a gap.
    """
    block = _fast_path_baselines_block()
    for fabricated in ("baseline_error_rate_7d", "recent_error_rate_24h"):
        assert fabricated not in block, (
            f"{fabricated} is emitted by the fast path, which cannot measure "
            "it. Absent is honest; 0.0 is a fabricated reassurance."
        )


def test_ls_compute_anomalies_guards_malformed_and_nonfinite_session_rows(monkeypatch):
    import importlib
    import math
    from datetime import datetime, timedelta, timezone

    usage = importlib.import_module("routes.usage")
    now = datetime.now(timezone.utc)
    recent_iso = (now - timedelta(hours=2)).isoformat()
    old1_iso = (now - timedelta(days=2)).isoformat()
    old2_iso = (now - timedelta(days=3)).isoformat()

    class _FakeStore:
        def query_sessions(self, limit=500):
            return [
                None,
                "bad-row",
                {"session_id": "nan-row", "cost_usd": float("nan"),
                 "token_count": float("nan"), "started_at": recent_iso},
                {"session_id": "bool-row", "cost_usd": True,
                 "token_count": False, "started_at": recent_iso},
                {"session_id": "base-1", "cost_usd": 1.0,
                 "token_count": 100, "started_at": old2_iso},
                {"session_id": "base-2", "cost_usd": 1.0,
                 "token_count": 200, "started_at": old1_iso},
                {"session_id": "spike", "cost_usd": 5.0,
                 "token_count": 500, "started_at": recent_iso},
            ]

    monkeypatch.setattr(usage, "_ls_get_store", lambda: _FakeStore())

    anomalies, baselines = usage._ls_compute_anomalies()
    assert anomalies is not None and baselines is not None
    assert [a["session_id"] for a in anomalies] == ["spike"]
    assert math.isfinite(baselines["baseline_cost_7d"])
    assert math.isfinite(baselines["baseline_tokens_7d"])
    assert math.isfinite(baselines["baseline_sessions_per_day_7d"])
