"""REQ-OBS-CEA-025. Preserve evidence independently of prices and counts."""
import json
import shutil
import subprocess
from datetime import datetime
from types import SimpleNamespace

import pytest

from clawmetry import cost_origin as origin
from clawmetry import family_usage, sync


@pytest.mark.parametrize("status, expected", [
    ("exact", "runtime_reported"), ("derived", "estimated"),
    ("tokens_only", "estimated"), ("running", "unknown"),
    ("unavailable", "unknown"), (None, "unknown"),
])
def test_adapter_status(status, expected):
    assert origin.adapter_origin(status) == expected


@pytest.mark.parametrize("amount", [0, 0.75])
def test_reported_cost_wins_over_pricing(amount):
    usage = {"totalTokens": 20, "input_tokens": 20,
             "cost": {"total": amount, "total_usd": 8.0}}
    for event in ({"usage": usage}, {"message": {"usage": usage}}):
        event["model"] = "claude-opus-4-7"
        assert origin.openclaw_metrics(event) == (amount, 20, event["model"], "runtime_reported")
        assert sync._extract_cost_tokens_model(event)[0] == amount


def test_price_from_tokens():
    event = {"model": "claude-opus-4-7", "usage": {"input_tokens": 100000}}
    amount, _, _, source = origin.openclaw_metrics(event)
    assert amount > 0
    assert source == "estimated"


def test_native_and_allocated_sources():
    rows = [{"token_count": 1}, {"token_count": 3}]
    session = SimpleNamespace(cost_status="exact", cost_usd=1)
    family_usage.allocate_usage(rows, session)
    assert [r["cost_usd"] for r in rows] == [.25, .75]
    assert all(r["cost_origin"] == "estimated" for r in rows)
    rows[0]["data"] = {"extra": {"usageBasis": "per_call", "costUsd": 0}}
    family_usage.allocate_usage(rows, session)
    assert rows[0]["cost_origin"] == "runtime_reported"
    assert origin.row_counts(rows[1]) == [0]*6


@pytest.fixture
def store(tmp_path, monkeypatch):
    from clawmetry import local_store
    monkeypatch.setattr(local_store, "DB_PATH", tmp_path / "sources.duckdb")
    local_store.invalidate_aggregate_cache()
    db = local_store.LocalStore()
    monkeypatch.setattr(local_store, "get_store", lambda **kw: db)
    yield db
    db.stop(flush=True)
    local_store.invalidate_aggregate_cache()


def event(key, **fields):
    return dict(id=key, node_id="node", session_id=key, event_type="assistant",
                ts=datetime.now().isoformat(), model="claude-opus-4-7",
                data={"usage": {"input_tokens": 100000}}, **fields)


def test_store_usage_sessions_and_snapshot(store, monkeypatch):
    from routes import sessions, usage

    def query(name, **kwargs):
        if name in ("query_aggregates", "query_sessions", "query_daily_usage_splits"):
            return getattr(store, name)(**kwargs)
        return []

    for mod in (usage, sessions):
        monkeypatch.setattr(mod, "_ls_call", query)
    free = event("free", token_count=100000, cost_usd=0)
    free["data"]["usage"]["cost"] = {"total": 3}
    store.ingest(free)
    store._flush_now()
    assert store.backfill_event_costs() == 0
    official = usage._try_local_store_usage()
    assert official["todayCost"] == 0
    assert official["sessions"][0]["total_cost_usd"] == 0
    assert official["provenance"]["todayCost"]["origin"] == "runtime_reported"
    store.ingest(event("priced", token_count=100000))
    store._flush_now()
    from clawmetry import local_store
    local_store.invalidate_aggregate_cache()
    stored = {r["id"]: r for r in store.query_events()}
    assert stored["priced"]["cost_origin"] == "estimated"
    assert stored["free"]["cost_origin"] == "runtime_reported"
    payload = usage._try_local_store_usage()
    assert payload["todayCost"] == stored["priced"]["cost_usd"]
    for period in ("today", "week", "month"):
        entry = payload["provenance"][period + "Cost"]
        assert entry["origin"] == "mixed"
        assert entry["inputs"]["runtime_reported"] == entry["inputs"]["estimated"] == 1
        assert payload["provenance"][period]["origin"] == "runtime_reported"
    assert payload["days"][-1]["provenance"]["cost"]["origin"] == "mixed"
    breakdown = sessions._try_local_store_cost_breakdown()
    assert breakdown["provenance"]["total_cost_usd"]["origin"] == "mixed"
    assert [r["provenance"]["cost_usd"]["origin"] for r in breakdown["sessions"]] == [
        "estimated", "runtime_reported"]
    daily = sync._build_daily_usage()
    assert daily["periodsByRuntime"]["openclaw"]["provenance"]["todayCost"]["origin"] == "mixed"
    assert sync._resolve_spending(daily, {})["provenance"]["today"]["origin"] == "mixed"
    summary = sync._build_runtime_summary()["openclaw"]
    for key in ("cost_usd", "cost_24h_usd", "cost_7d_usd", "cost_30d_usd"):
        assert summary["provenance"][key]["origin"] == "mixed"


def test_old_rows_remain_unknown_and_backfill_labels_new_price(store):
    store.ingest_many([event("old", cost_usd=5), event("missing", token_count=100000)])
    store._flush_now()
    store._conn.execute("UPDATE events SET cost_origin=NULL, usage_origin=NULL")
    store._conn.execute("UPDATE events SET cost_usd=NULL WHERE id='missing'")
    assert store.backfill_event_costs() == 1
    rows = {r["session_id"]: r for r in store.query_sessions()}
    old = origin.figures(rows["old"], rows["old"]["origin_counts"])
    assert old["provenance"]["cost_usd"]["origin"] == "unknown"
    assert old["cost_usd"] == 5
    assert rows["missing"]["origin_counts"][:3] == [0, 1, 0]
    assert origin.with_origin({}, [1, 0, 1])["origin"] == "unknown"


def test_badges_keep_financial_basis_and_hide_missing_evidence():
    if not shutil.which("node"):
        pytest.skip("Node is unavailable")
    script = """
    global.window = {};
    require('./clawmetry/static/js/provenance.js');
    const entries = ['runtime_reported', 'estimated', 'mixed', 'unknown'].map(origin =>
      ({origin, basis:'derived', cost_basis:'published_rate', inputs:{runtime_reported:2,estimated:1}}));
    console.log(JSON.stringify(entries.map(e => window.cmProv.badge(e))));
    """
    html = json.loads(subprocess.check_output(["node", "-e", script], text=True))
    assert "Official" in html[0] and "invoice" in html[0] and "published" in html[0].lower()
    assert "Estimated" in html[1]
    assert "Mixed (2 reported, 1 estimated)" in html[2]
    assert "cm-origin" not in html[3]


def test_session_evidence_and_allocations_are_independent(store):
    sid = "goose:one"
    store.ingest_session({"agent_type": "goose", "session_id": sid,
                          "total_tokens": 4, "cost_usd": 1.0,
                          "metadata": {"cost_origin": "runtime_reported"}})
    rows = [event(sid, token_count=4)]
    rows[0].update(event_type="usage", data={"extra": {"inputTokens": 4}})
    family_usage.allocate_usage(rows, SimpleNamespace(cost_status="exact", cost_usd=1))
    store.ingest_many(rows)
    store._flush_now()
    assert store.query_sessions()[0]["origin_counts"][:3] == [0, 1, 0]
    assert store.query_model_rollup()["by_runtime"]["goose"]["origin_counts"][:3] == [1, 0, 0]
    before = store.query_rollup_model_daily()
    rows[0]["data"] = {"extra": {"usageBasis": "per_call", "costUsd": 1, "inputTokens": 4,
                                 "model": rows[0]["model"]}}
    family_usage.allocate_usage(rows, SimpleNamespace(cost_status="exact"))
    assert family_usage.reconcile(store, sid, rows) == 1
    assert store.query_rollup_model_daily() == before
    assert store.query_rollup_runtime_daily()[0]["origin_counts"][:3] == [1, 0, 0]
    assert store.query_sessions()[0]["cost_usd"] == 1


def test_detail_and_fleet_do_not_guess(monkeypatch):
    from routes import sessions
    monkeypatch.setattr(sessions, "_fetch_session_intent", lambda sid: {})
    row = event("one", token_count=10, usage_origin="runtime_reported",
                cost_usd=0, cost_origin="runtime_reported")
    row["data"] = {"role": "assistant", "content": "ok", "usage": {"total_tokens": 10}}
    detail = sessions._try_local_store_transcript("one", _events=[row])
    assert detail["totalTokens"] == 10
    assert detail["provenance"]["totalTokens"]["origin"] == "runtime_reported"
    assert detail["messages"][0]["cost_usd"] == 0
    nodes = [{"latest_metrics": {"cost": {"today_usd": 0, "cost_origin": "runtime_reported"}}},
             {"latest_metrics": {"cost": {"today_usd": 1}}}]
    values = origin.fleet_counts(nodes)
    assert values[:3] == [1, 0, 1]
    assert nodes[1]["latest_metrics"]["cost"]["provenance"]["today_usd"]["origin"] == "unknown"
    assert origin.with_origin({}, values[:3])["origin"] == "unknown"


def test_migration_keeps_existing_rows_unlabelled():
    import duckdb
    from clawmetry import local_store
    with duckdb.connect() as db:
        db.execute("CREATE TABLE events AS SELECT 0.0 AS cost_usd")
        local_store._apply_migrations(db)
        local_store._apply_migrations(db)
        assert db.execute("SELECT cost_usd, cost_origin, usage_origin FROM events").fetchone() == (0, None, None)


def test_otlp_replaces_only_the_larger_figure():
    original = origin.figures({"cost_usd": 1, "tokens": 50}, [1, 0, 0, 1, 0, 0])
    out = {"custom": original}
    store = SimpleNamespace(query_otlp_app_rollup=lambda **kw: [
        {"agent_type": "custom", "cost_usd": 2, "tokens": 20}])
    sync._merge_otlp_apps_into_summary(out, store)
    assert original["cost_usd"] == 2
    assert original["provenance"]["cost_usd"]["origin"] == "unknown"
    assert original["provenance"]["tokens"]["origin"] == "runtime_reported"
