"""Tests for clawmetry/efficiency.py (efficiency grade + measured savings)
and the GET /api/efficiency endpoint (routes/usage.py).

Pure-math unit tests with synthetic rows (acceptable for unit tests per
FLYWHEEL — these don't claim a user-facing feature works E2E). All expected
dollar values are recomputed IN the tests from clawmetry.providers_pricing
(``_get_rates`` / the cache multipliers / ``default_auto_downgrade_map``) so
the tests can't drift from the pricing table.

Acceptance criteria proven here (docs/acceptance_criteria.json, mirrored from
the "Cost and Efficiency Analytics" requirement in 8090 Software Factory):

* AC-OBS-CEA-001.1 -- cost/usage is presented with its runtime scope:
  ``test_by_runtime_scopes_each_runtime_to_its_own_rows``,
  ``test_endpoint_runtime_scoped``.
* AC-OBS-CEA-002.2 -- when the supporting activity is unavailable the signal
  says so rather than presenting a confident grade:
  ``test_empty_rows_yield_honest_empty_shape``,
  ``test_insufficient_data_under_10_calls``,
  ``test_endpoint_unknown_runtime_is_honest_empty``.
* AC-OBS-CEA-002.3 -- cache hit rate is surfaced with the amount already saved
  and a conservative estimate of what is left: ``test_cache_warm_math``,
  ``test_cache_saved_monthly_and_scaling``,
  ``test_savings_capped_at_90pct_of_projected_proportionally`` (the
  conservatism cap).
* AC-OBS-CEA-002.4 -- a cheaper same-provider sibling produces a routing
  recommendation, gated on suitability: ``test_model_downgrade_savings_exact``,
  ``test_model_downgrade_gates``.
* AC-OBS-CEA-002.5 -- already-realised savings are reported alongside, and not
  conflated with, potential savings: ``test_cache_saved_monthly_and_scaling``
  asserts ``cache_saved_monthly_usd`` (realised) separately from the
  ``actions[].savings_monthly_usd`` recommendations (potential).

Two criteria this file's subject matter touches are covered elsewhere, in the
modules that actually own the behaviour:

* AC-OBS-CEA-001.2 (an undeterminable cost must read as unavailable, never as
  zero) -- tests/test_runtime_records.py, where the "does this runtime record
  cost at all" verdict lives.
* AC-OBS-CEA-001.3 (one definition of a time scope across surfaces) --
  tests/test_day_bucket_local.py, which pins the day BUCKETS to the same
  node-local clock the window helpers use.
"""
from __future__ import annotations

import pytest
from flask import Flask

from clawmetry.efficiency import _grade_for_score, build_efficiency_slice
from clawmetry.providers_pricing import (
    _CACHE_READ_MULT,
    _CACHE_WRITE_MULT,
    _get_rates,
    default_auto_downgrade_map,
    downgrade_model_name,
    provider_for_model,
)


def _rates(model: str) -> tuple[float, float]:
    return _get_rates(provider_for_model(model), model)


def _row(**kw) -> dict:
    base = {
        "runtime": "openclaw",
        "model": "claude-sonnet-4",
        "tokens_in": 0,
        "tokens_out": 0,
        "cache_read": 0,
        "cache_write": 0,
        "cost_usd": 0.0,
        "calls": 0,
        "days_with_data": 30,
    }
    base.update(kw)
    return base


# ── grade boundaries ────────────────────────────────────────────────────────

@pytest.mark.parametrize("score,expected", [
    (100, "A"), (90, "A"),
    (89, "B"), (75, "B"),
    (74, "C"), (60, "C"),
    (59, "D"), (45, "D"),
    (44, "F"), (0, "F"),
])
def test_grade_boundaries(score, expected):
    assert _grade_for_score(score) == expected


def test_grade_none_passthrough():
    assert _grade_for_score(None) is None


def test_perfect_scope_grades_a():
    # hit rate 70% (40 pts) + roi 3.5 (30 pts) + avg ctx 12k (30 pts) = 100.
    rows = [_row(tokens_in=30_000, cache_read=70_000, cache_write=20_000,
                 tokens_out=1_000, cost_usd=1.0, calls=10)]
    out = build_efficiency_slice(rows)
    assert out["score"] == 100
    assert out["grade"] == "A"
    assert out["insufficient_data"] is False
    assert out["metrics"]["cache_hit_rate_pct"] == 70.0
    assert out["metrics"]["cache_roi"] == 3.5
    assert out["metrics"]["avg_context_tokens"] == 12_000.0


def test_no_cache_write_is_neutral_not_punished():
    # hit 0 (0) + no cache writes (18 neutral) + avg ctx 20k (30) = 48 -> D.
    rows = [_row(tokens_in=400_000, tokens_out=5_000, cost_usd=2.0, calls=20)]
    out = build_efficiency_slice(rows)
    assert out["score"] == 48
    assert out["grade"] == "D"


# ── insufficient data: never a fake grade ───────────────────────────────────

def test_insufficient_data_under_10_calls():
    rows = [_row(tokens_in=100_000, tokens_out=500, cost_usd=1.0, calls=9)]
    out = build_efficiency_slice(rows)
    assert out["insufficient_data"] is True
    assert out["score"] is None
    assert out["grade"] is None


def test_empty_rows_yield_honest_empty_shape():
    out = build_efficiency_slice([])
    assert out["schema"] == 1
    assert out["insufficient_data"] is True
    assert out["score"] is None
    assert out["grade"] is None
    assert out["actions"] == []
    assert out["byRuntime"] == {}
    assert out["projected_monthly_cost_usd"] == 0.0
    assert out["cache_saved_monthly_usd"] == 0.0


# ── model_downgrade action ──────────────────────────────────────────────────

def test_model_downgrade_savings_exact():
    model = "claude-opus-4-5"
    target = downgrade_model_name(model, default_auto_downgrade_map())
    assert target, "downgrade map must yield a target for the test model"
    src_in, src_out = _rates(model)
    tgt_in, tgt_out = _rates(target)
    assert (tgt_in, tgt_out) != (src_in, src_out)

    tokens_in, tokens_out, calls = 400_000, 5_000, 20  # avg out 250 < 300
    actual_cost = (tokens_in * src_in + tokens_out * src_out) / 1e6
    assert actual_cost >= 1.0  # meets the min window-cost gate
    target_cost = (tokens_in * tgt_in + tokens_out * tgt_out) / 1e6
    expected = actual_cost - target_cost  # days_with_data=30 -> factor 1

    rows = [_row(model=model, tokens_in=tokens_in, tokens_out=tokens_out,
                 cost_usd=actual_cost, calls=calls)]
    out = build_efficiency_slice(rows)
    acts = [a for a in out["actions"] if a["id"] == "model_downgrade"]
    assert len(acts) == 1
    act = acts[0]
    assert act["model"] == model
    assert act["estimate"] is False
    assert act["data"]["target_model"] == target
    assert act["savings_monthly_usd"] == pytest.approx(expected, rel=1e-6)
    # No other action fires for this row (ctx 20k, no cache writes).
    assert len(out["actions"]) == 1


def test_model_downgrade_gates():
    model = "claude-opus-4-5"
    # calls < 20 -> no action.
    out = build_efficiency_slice(
        [_row(model=model, tokens_in=400_000, tokens_out=2_000,
              cost_usd=2.5, calls=19)])
    assert not [a for a in out["actions"] if a["id"] == "model_downgrade"]
    # avg tokens_out/call >= 300 -> no action.
    out = build_efficiency_slice(
        [_row(model=model, tokens_in=400_000, tokens_out=6_000,
              cost_usd=2.5, calls=20)])
    assert not [a for a in out["actions"] if a["id"] == "model_downgrade"]
    # window cost < $1 -> no action.
    out = build_efficiency_slice(
        [_row(model=model, tokens_in=400_000, tokens_out=2_000,
              cost_usd=0.5, calls=20)])
    assert not [a for a in out["actions"] if a["id"] == "model_downgrade"]


# ── context_trim action ─────────────────────────────────────────────────────

def test_context_trim_math():
    model = "claude-sonnet-4"
    in_rate, _ = _rates(model)
    tokens_in, calls, dwd = 500_000, 10, 15  # avg ctx 50k > 40k; factor 2
    rows = [_row(model=model, tokens_in=tokens_in, tokens_out=1_000,
                 cost_usd=5.0, calls=calls, days_with_data=dwd)]
    out = build_efficiency_slice(rows)
    acts = [a for a in out["actions"] if a["id"] == "context_trim"]
    assert len(acts) == 1
    input_side = tokens_in * in_rate / 1e6
    expected = input_side * 0.4 * (30 / dwd)
    assert acts[0]["savings_monthly_usd"] == pytest.approx(expected, rel=1e-6)
    assert acts[0]["estimate"] is True
    assert out["projected_monthly_cost_usd"] == pytest.approx(5.0 * 30 / dwd)


def test_context_trim_not_emitted_below_threshold():
    rows = [_row(tokens_in=300_000, tokens_out=1_000, cost_usd=5.0, calls=10)]
    out = build_efficiency_slice(rows)  # avg ctx 30k <= 40k
    assert not [a for a in out["actions"] if a["id"] == "context_trim"]


# ── cache_warm action (re-read tax) ─────────────────────────────────────────

def test_cache_warm_math():
    model = "claude-sonnet-4"
    in_rate, _ = _rates(model)
    cache_write, cache_read = 200_000, 100_000  # roi 0.5 < 1
    rows = [_row(model=model, cache_read=cache_read, cache_write=cache_write,
                 tokens_out=500, cost_usd=10.0, calls=10)]
    out = build_efficiency_slice(rows)
    acts = [a for a in out["actions"] if a["id"] == "cache_warm"]
    assert len(acts) == 1
    roi = cache_read / cache_write
    expected = (cache_write * in_rate * _CACHE_WRITE_MULT / 1e6) * (1 - roi)
    assert acts[0]["savings_monthly_usd"] == pytest.approx(expected, rel=1e-6)
    assert acts[0]["estimate"] is True
    assert acts[0]["data"]["models"][0]["model"] == model


def test_cache_warm_not_emitted_with_healthy_roi():
    rows = [_row(cache_read=300_000, cache_write=100_000,
                 cost_usd=10.0, calls=10)]
    out = build_efficiency_slice(rows)  # roi 3 >= 1
    assert not [a for a in out["actions"] if a["id"] == "cache_warm"]


# ── cache_saved_monthly_usd + monthly scaling ───────────────────────────────

def test_cache_saved_monthly_and_scaling():
    model = "claude-sonnet-4"
    in_rate, _ = _rates(model)
    dwd = 10  # factor 3
    rows = [_row(model=model, tokens_in=50_000, cache_read=1_000_000,
                 cache_write=200_000, tokens_out=500, cost_usd=4.0,
                 calls=10, days_with_data=dwd)]
    out = build_efficiency_slice(rows)
    expected = (1_000_000 * in_rate * (1 - _CACHE_READ_MULT) / 1e6) * (30 / dwd)
    assert out["cache_saved_monthly_usd"] == pytest.approx(expected, rel=1e-6)
    assert out["projected_monthly_cost_usd"] == pytest.approx(4.0 * 3)


# ── the 0.9 savings cap (proportional scaling) ──────────────────────────────

def test_savings_capped_at_90pct_of_projected_proportionally():
    model = "claude-sonnet-4"
    in_rate, _ = _rates(model)
    # Big token volumes but a tiny stored window cost -> raw estimated
    # savings vastly exceed 0.9 * projected monthly cost.
    rows = [_row(model=model, tokens_in=10_000_000, tokens_out=1_000,
                 cache_read=100_000, cache_write=2_000_000,
                 cost_usd=1.0, calls=100)]
    out = build_efficiency_slice(rows)
    cap = 0.9 * out["projected_monthly_cost_usd"]
    total = sum(a["savings_monthly_usd"] for a in out["actions"])
    assert total == pytest.approx(cap, rel=1e-6)
    # Proportional: ratios match the uncapped window math.
    trim = next(a for a in out["actions"] if a["id"] == "context_trim")
    warm = next(a for a in out["actions"] if a["id"] == "cache_warm")
    raw_trim = (10_000_000 * in_rate
                + 100_000 * in_rate * _CACHE_READ_MULT
                + 2_000_000 * in_rate * _CACHE_WRITE_MULT) / 1e6 * 0.4
    roi = 100_000 / 2_000_000
    raw_warm = (2_000_000 * in_rate * _CACHE_WRITE_MULT / 1e6) * (1 - roi)
    # rel=1e-4: savings are rounded to 6dp after scaling, which perturbs the
    # ratio of two sub-dollar values by a few 1e-6.
    assert (trim["savings_monthly_usd"] / warm["savings_monthly_usd"]
            == pytest.approx(raw_trim / raw_warm, rel=1e-4))
    # Ranked largest-first.
    savings = [a["savings_monthly_usd"] for a in out["actions"]]
    assert savings == sorted(savings, reverse=True)


# ── byRuntime scoping ───────────────────────────────────────────────────────

def test_by_runtime_scopes_each_runtime_to_its_own_rows():
    rows = [
        # claude_code: perfect (A).
        _row(runtime="claude_code", tokens_in=30_000, cache_read=70_000,
             cache_write=20_000, tokens_out=1_000, cost_usd=2.0, calls=10),
        # openclaw: thin window (insufficient).
        _row(runtime="openclaw", tokens_in=100_000, tokens_out=500,
             cost_usd=1.0, calls=5),
    ]
    out = build_efficiency_slice(rows)
    assert set(out["byRuntime"].keys()) == {"claude_code", "openclaw"}
    cc = out["byRuntime"]["claude_code"]
    oc = out["byRuntime"]["openclaw"]
    assert cc["grade"] == "A"
    assert cc["metrics"]["calls"] == 10
    assert cc["metrics"]["window_cost_usd"] == pytest.approx(2.0)
    assert oc["insufficient_data"] is True
    assert oc["grade"] is None
    assert oc["metrics"]["calls"] == 5
    # Per-runtime entries don't nest byRuntime; node-wide sums both.
    assert "byRuntime" not in cc
    assert out["metrics"]["calls"] == 15
    assert out["metrics"]["window_cost_usd"] == pytest.approx(3.0)


# ── never raise on garbage ──────────────────────────────────────────────────

def test_never_raises_on_garbage_rows():
    rows = [
        None,
        42,
        "not-a-row",
        {"runtime": None, "model": None, "tokens_in": "abc",
         "tokens_out": -50, "cache_read": float("nan"),
         "cache_write": float("inf"), "cost_usd": "zzz",
         "calls": "7", "days_with_data": "bad"},
    ]
    out = build_efficiency_slice(rows, days="banana")
    assert out["schema"] == 1
    assert out["window_days"] == 30  # bad days falls back
    # Strings/negatives/NaN coerced to 0; "7" parses -> 7 calls < 10.
    assert out["insufficient_data"] is True
    assert out["metrics"]["calls"] == 7
    assert out["metrics"]["tokens_in"] == 0
    assert out["metrics"]["cache_read"] == 0


def test_garbage_only_rows_equal_empty():
    out = build_efficiency_slice([None, "x", 3.14])
    assert out["insufficient_data"] is True
    assert out["byRuntime"] == {}


# ── GET /api/efficiency endpoint ────────────────────────────────────────────

@pytest.fixture
def efficiency_app(monkeypatch):
    """Bare Flask app + bp_usage with the store call monkeypatched (pattern
    from tests/test_usage_local_store.py, minus the DuckDB seeding — the
    endpoint's store read is a single _ls_call, stubbed here)."""
    import routes.usage as usage_mod

    rows = [
        _row(runtime="claude_code", tokens_in=30_000, cache_read=70_000,
             cache_write=20_000, tokens_out=1_000, cost_usd=2.0, calls=10),
        _row(runtime="openclaw", tokens_in=100_000, tokens_out=500,
             cost_usd=1.0, calls=5),
    ]
    calls = []

    def fake_ls_call(method_name, **kwargs):
        calls.append((method_name, kwargs))
        if method_name == "query_efficiency_rollup":
            return rows
        return None

    monkeypatch.setattr(usage_mod, "_ls_call", fake_ls_call)
    app = Flask(__name__)
    app.register_blueprint(usage_mod.bp_usage)
    return app, calls


def test_endpoint_node_wide(efficiency_app):
    app, calls = efficiency_app
    resp = app.test_client().get("/api/efficiency")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["schema"] == 1
    assert body["window_days"] == 30
    assert set(body["byRuntime"].keys()) == {"claude_code", "openclaw"}
    assert calls and calls[0][0] == "query_efficiency_rollup"
    assert calls[0][1] == {"days": 30}


def test_endpoint_runtime_scoped(efficiency_app):
    app, _ = efficiency_app
    resp = app.test_client().get("/api/efficiency?runtime=claude_code")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["runtime"] == "claude_code"
    assert body["grade"] == "A"
    assert body["metrics"]["calls"] == 10  # ONLY claude_code's rows
    assert "byRuntime" not in body


def test_endpoint_unknown_runtime_is_honest_empty(efficiency_app):
    app, _ = efficiency_app
    resp = app.test_client().get("/api/efficiency?runtime=goose")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["runtime"] == "goose"
    assert body["insufficient_data"] is True
    assert body["grade"] is None
    # Never the node-wide numbers relabelled.
    assert body["metrics"]["calls"] == 0
    assert body["projected_monthly_cost_usd"] == 0.0


def test_endpoint_days_clamped(efficiency_app):
    app, calls = efficiency_app
    client = app.test_client()
    assert client.get("/api/efficiency?days=500").get_json()["window_days"] == 90
    assert client.get("/api/efficiency?days=1").get_json()["window_days"] == 7
    assert client.get("/api/efficiency?days=abc").get_json()["window_days"] == 30
    assert {c[1]["days"] for c in calls} == {90, 7, 30}


def test_endpoint_never_500s_on_store_failure(monkeypatch):
    import routes.usage as usage_mod

    def boom(method_name, **kwargs):
        raise RuntimeError("store exploded")

    monkeypatch.setattr(usage_mod, "_ls_call", boom)
    app = Flask(__name__)
    app.register_blueprint(usage_mod.bp_usage)
    resp = app.test_client().get("/api/efficiency")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["insufficient_data"] is True
    assert body["grade"] is None


# ── GET /api/efficiency/cache-hit-rate + /routing-advisor ───────────────────
# Uber-play companion endpoints (Aug 2026 earnings-call framing). The dashboard
# tab derives both cards CLIENT-SIDE from the shared /api/efficiency cache; the
# endpoints below are the public API surface (v1 consumers, mobile, benchmark
# report). Same monkeypatch pattern as the tests above.

def test_cache_hit_rate_endpoint_node_and_runtime(efficiency_app):
    app, calls = efficiency_app
    resp = app.test_client().get("/api/efficiency/cache-hit-rate")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["schema"] == 1
    assert body["window_days"] == 30
    node = body["node"]
    # Seeded rows: tokens_in=130k node-wide, cache_read=70k -> ~35% hit rate.
    assert node["cache_hit_rate_pct"] == pytest.approx(35.0, abs=0.01)
    assert node["insufficient_data"] is False
    assert node["left_on_table_estimate"] is True
    assert node["cacheable_fraction_used"] == 0.5
    assert node["left_on_table_monthly_usd"] >= 0
    assert node["cache_saved_monthly_usd"] > 0
    assert set(body["byRuntime"].keys()) == {"claude_code", "openclaw"}
    assert body["byRuntime"]["claude_code"]["cache_hit_rate_pct"] == pytest.approx(70.0, abs=0.01)
    assert body["byRuntime"]["openclaw"]["cache_hit_rate_pct"] == pytest.approx(0.0, abs=0.01)


def test_cache_hit_rate_endpoint_days_clamped_and_never_500(monkeypatch):
    import routes.usage as usage_mod

    def boom(method_name, **kwargs):
        raise RuntimeError("store exploded")

    monkeypatch.setattr(usage_mod, "_ls_call", boom)
    app = Flask(__name__)
    app.register_blueprint(usage_mod.bp_usage)
    client = app.test_client()
    resp = client.get("/api/efficiency/cache-hit-rate?days=500")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["window_days"] == 90
    assert body["node"]["insufficient_data"] is True
    assert body["byRuntime"] == {}


def test_routing_advisor_endpoint_shape_and_swap_math(efficiency_app):
    app, calls = efficiency_app
    resp = app.test_client().get("/api/efficiency/routing-advisor")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["schema"] == 1
    node = body["node"]
    assert "realised" in node
    # No auto_downgraded events seeded -> realised totals are zero, honestly.
    assert node["realised"]["total_savings_usd"] == 0.0
    assert node["realised"]["total_substitutions"] == 0
    # Any surviving suggestion must resolve to a KNOWN safe downgrade target.
    for s in node["suggestions"]:
        assert s["current_model"]
        assert s["suggested_model"]
        assert s["potential_savings_monthly_usd"] > 0
        target = downgrade_model_name(s["current_model"], default_auto_downgrade_map())
        assert s["suggested_model"] == target or target == ""
    assert set(body["byRuntime"].keys()) == {"claude_code", "openclaw"}


def test_routing_advisor_realised_pulled_from_store(monkeypatch):
    import routes.usage as usage_mod

    seen: list = []

    def fake_ls_call(method_name, **kwargs):
        seen.append(method_name)
        if method_name == "query_efficiency_rollup":
            return [
                _row(runtime="claude_code", tokens_in=1_000, tokens_out=1_000,
                     cost_usd=0.01, calls=1),
            ]
        if method_name == "query_routing_savings":
            return {
                "total_savings_usd": 4.2,
                "total_substitutions": 17,
                "by_pair": [{"from": "gpt-4o", "to": "gpt-4o-mini",
                             "savings_usd": 4.2, "count": 17}],
            }
        return None

    monkeypatch.setattr(usage_mod, "_ls_call", fake_ls_call)
    app = Flask(__name__)
    app.register_blueprint(usage_mod.bp_usage)
    resp = app.test_client().get("/api/efficiency/routing-advisor")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["node"]["realised"]["total_savings_usd"] == 4.2
    assert body["node"]["realised"]["total_substitutions"] == 17
    assert len(body["node"]["realised"]["by_pair"]) == 1
    assert "query_routing_savings" in seen
    assert "query_efficiency_rollup" in seen


def test_routing_advisor_never_500s_on_store_failure(monkeypatch):
    import routes.usage as usage_mod

    def boom(method_name, **kwargs):
        raise RuntimeError("store exploded")

    monkeypatch.setattr(usage_mod, "_ls_call", boom)
    app = Flask(__name__)
    app.register_blueprint(usage_mod.bp_usage)
    resp = app.test_client().get("/api/efficiency/routing-advisor")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["node"]["insufficient_data"] is True
    assert body["node"]["suggestions"] == []
    assert body["node"]["potential_monthly_usd"] == 0.0
    assert body["byRuntime"] == {}


def test_days_handles_infinity_nan_and_bool_without_raising():
    for bad in (float("inf"), float("-inf"), float("nan"), True, False, 0, -7):
        out = build_efficiency_slice([], days=bad)  # type: ignore[arg-type]
        assert out["window_days"] == 30
        assert out["insufficient_data"] is True


def test_bool_fields_are_rejected_and_not_coerced_to_one():
    rows = [{
        "runtime": "claude_code",
        "model": "claude-sonnet-4",
        "tokens_in": True,
        "tokens_out": True,
        "cache_read": True,
        "cache_write": True,
        "cost_usd": True,
        "calls": True,
        "days_with_data": True,
    }]
    out = build_efficiency_slice(rows, days=30)
    m = out["metrics"]
    assert m["tokens_in"] == 0
    assert m["tokens_out"] == 0
    assert m["cache_read"] == 0
    assert m["cache_write"] == 0
    assert m["calls"] == 0
    assert m["window_cost_usd"] == 0.0
    assert m["days_with_data"] == 0
    assert out["projected_monthly_cost_usd"] == 0.0


def test_whitespace_runtime_and_padded_model_are_normalized():
    model = "claude-opus-4-5"
    rows = [
        _row(runtime="   ", model=f" {model} ", tokens_in=200_000,
             tokens_out=2_500, cost_usd=3.5, calls=10),
        _row(runtime="openclaw", model=model, tokens_in=200_000,
             tokens_out=2_500, cost_usd=3.5, calls=10),
    ]
    out = build_efficiency_slice(rows, days=30)
    assert set(out["byRuntime"]) == {"openclaw"}
    acts = [a for a in out["actions"] if a["id"] == "model_downgrade"]
    assert len(acts) == 1
    assert acts[0]["model"] == model
    assert acts[0]["data"]["calls"] == 20


def test_days_with_data_is_clamped_to_window_days():
    rows = [_row(tokens_in=50_000, tokens_out=1_000, cost_usd=7.0,
                 calls=15, days_with_data=999)]
    out = build_efficiency_slice(rows, days=7)
    assert out["metrics"]["days_with_data"] == 7
    assert out["projected_monthly_cost_usd"] == pytest.approx(7.0 * 30.0 / 7.0, rel=1e-6)


def test_zero_rounded_actions_unpriced_downgrade_and_warm_model_order(monkeypatch):
    # Tiny window cost scaled by the 0.9 cap rounds to $0.000000 at 6dp
    # and must not emit a $0 action.
    tiny = [_row(model="claude-sonnet-4", cache_write=100_000, cache_read=0,
                 cost_usd=1e-7, calls=10, days_with_data=30)]
    out_tiny = build_efficiency_slice(tiny, days=30)
    assert out_tiny["actions"] == []

    # Unpriced downgrade target returning (0.0, 0.0) must not claim 100% savings.
    import clawmetry.efficiency as eff_mod
    real_rates = eff_mod._rates_for
    model = "claude-opus-4-5"
    target = downgrade_model_name(model, default_auto_downgrade_map())
    assert target
    monkeypatch.setattr(
        eff_mod, "_rates_for",
        lambda m: (0.0, 0.0) if m == target else real_rates(m),
    )
    out_unpriced = build_efficiency_slice(
        [_row(model=model, tokens_in=400_000, tokens_out=2_000,
              cost_usd=5.0, calls=25)],
        days=30,
    )
    assert not [a for a in out_unpriced["actions"] if a["id"] == "model_downgrade"]
    monkeypatch.setattr(eff_mod, "_rates_for", real_rates)

    # cache_warm models list is sorted largest waste first.
    rows_warm = [
        _row(model="claude-sonnet-4", cache_write=50_000, cache_read=0,
             cost_usd=5.0, calls=10),
        _row(model="claude-opus-4-5", cache_write=200_000, cache_read=0,
             cost_usd=15.0, calls=10),
    ]
    out_warm = build_efficiency_slice(rows_warm, days=30)
    warm = next(a for a in out_warm["actions"] if a["id"] == "cache_warm")
    wastes = [m["wasted_window_usd"] for m in warm["data"]["models"]]
    assert wastes == sorted(wastes, reverse=True)
    assert warm["data"]["models"][0]["model"] == "claude-opus-4-5"
