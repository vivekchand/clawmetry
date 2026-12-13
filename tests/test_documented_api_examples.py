"""The request bodies and URLs the published docs show must do what they say.

AC-DOC-EXAMPLES-001. Two defects are pinned here:

* ``PUT /api/agents/<id>/budget`` was documented with ``daily_usd`` /
  ``monthly_usd``. The route read only ``daily_limit_usd`` /
  ``monthly_limit_usd``, so the documented body stored "no limit on either
  side" and answered 200, removing a budget that was already there.
* ``GET /api/local/runtimes`` and ``GET /api/local/models`` are shown on six
  docs pages. The shapes were live in the query contract but had no GET
  route, so the documented call returned the 404 page.

Every case runs the real route over a real temporary DuckDB store.
"""
from __future__ import annotations

import importlib
import os
import sys

import pytest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAWMETRY_HOME", str(tmp_path))
    monkeypatch.setenv("CLAWMETRY_LOCAL_STORE_PATH", str(tmp_path / "events.duckdb"))
    monkeypatch.setenv("CLAWMETRY_LOCAL_FLUSH_SECS", "0.05")
    monkeypatch.setenv("CLAWMETRY_LOCAL_FLUSH_BATCH", "1")
    sys.modules.pop("clawmetry.local_store", None)
    import clawmetry.local_store as ls
    importlib.reload(ls)
    s = ls.get_store()
    yield s
    try:
        s.stop(flush=False)
    except Exception:
        pass


@pytest.fixture
def budget_client(store, tmp_path):
    sys.modules.pop("dashboard", None)
    sys.modules.pop("routes.alerts", None)
    import dashboard as _d
    import routes.alerts as ra
    importlib.reload(ra)
    _d.FLEET_DB_PATH = str(tmp_path / "fleet.db")
    try:
        _d._budget_init_db()
    except Exception:
        pass
    from flask import Flask
    app = Flask(__name__)
    app.register_blueprint(ra.bp_budget)
    return app.test_client()


URL = "/api/agents/agent-1/budget"


def _limits(client):
    body = client.get(URL).get_json()
    return body["daily_limit"], body["monthly_limit"], body["daily_limit_source"]


def test_the_documented_budget_body_stores_the_limits_it_names(budget_client):
    resp = budget_client.put(URL, json={"daily_usd": 5, "monthly_usd": 80})
    assert resp.status_code == 200, resp.data
    assert _limits(budget_client) == (5.0, 80.0, "agent")


def test_the_route_spelling_still_works(budget_client):
    resp = budget_client.put(URL, json={"daily_limit_usd": 3, "monthly_limit_usd": 75})
    assert resp.status_code == 200
    assert _limits(budget_client) == (3.0, 75.0, "agent")


@pytest.mark.parametrize("body", [
    {},
    {"daily": 5},
    {"limit_usd": 5, "note": "typo"},
])
def test_a_body_with_no_budget_field_is_refused_and_changes_nothing(budget_client, body):
    assert budget_client.put(URL, json={"daily_usd": 5, "monthly_usd": 80}).status_code == 200
    resp = budget_client.put(URL, json=body)
    assert resp.status_code == 400, resp.data
    assert resp.get_json()["ok"] is False
    assert _limits(budget_client) == (5.0, 80.0, "agent")


@pytest.mark.parametrize("raw", [b"", b"not json", b"[1, 2]", b'"five"', b"5"])
def test_a_body_that_is_not_an_object_is_refused_and_changes_nothing(budget_client, raw):
    assert budget_client.put(URL, json={"daily_usd": 5, "monthly_usd": 80}).status_code == 200
    resp = budget_client.put(URL, data=raw, content_type="application/json")
    assert resp.status_code == 400, resp.data
    assert _limits(budget_client) == (5.0, 80.0, "agent")


def test_an_explicit_null_still_clears_one_side(budget_client):
    assert budget_client.put(URL, json={"daily_usd": 5, "monthly_usd": 80}).status_code == 200
    resp = budget_client.put(URL, json={"daily_limit_usd": None, "monthly_limit_usd": 80})
    assert resp.status_code == 200, resp.data
    row = sys.modules["dashboard"]._get_agent_budget("agent-1")
    assert row["daily_limit_usd"] is None
    assert row["monthly_limit_usd"] == 80.0
    assert budget_client.get(URL).get_json()["daily_limit_source"] != "agent"


@pytest.mark.parametrize("body, expected", [
    ({"daily_usd": 7}, (7.0, 80.0)),
    ({"monthly_limit_usd": 90}, (5.0, 90.0)),
    ({"daily_usd": 7, "weekly_usd": 3}, (7.0, 80.0)),
    ({"daily_limit_usd": "6.5"}, (6.5, 80.0)),
])
def test_a_side_the_body_does_not_name_keeps_its_stored_limit(budget_client, body, expected):
    assert budget_client.put(URL, json={"daily_usd": 5, "monthly_usd": 80}).status_code == 200
    assert budget_client.put(URL, json=body).status_code == 200
    assert _limits(budget_client)[:2] == expected


def test_an_integer_too_large_for_a_float_is_refused_not_a_server_error(budget_client):
    assert budget_client.put(URL, json={"daily_usd": 5, "monthly_usd": 80}).status_code == 200
    raw = b'{"daily_usd": 1' + b"0" * 400 + b"}"
    resp = budget_client.put(URL, data=raw, content_type="application/json")
    assert resp.status_code == 400, resp.data
    assert _limits(budget_client) == (5.0, 80.0, "agent")


def test_two_spellings_that_disagree_are_refused(budget_client):
    resp = budget_client.put(URL, json={"daily_usd": 5, "daily_limit_usd": 9})
    assert resp.status_code == 400
    assert "disagree" in resp.get_json()["error"]
    same = budget_client.put(URL, json={"daily_usd": 5, "daily_limit_usd": 5})
    assert same.status_code == 200


@pytest.mark.parametrize("value", ["NaN", "inf", "-inf", True, False, "abc", -1, [5], {"usd": 5}])
def test_a_value_that_is_not_a_usable_amount_is_refused(budget_client, value):
    assert budget_client.put(URL, json={"daily_usd": 5, "monthly_usd": 80}).status_code == 200
    resp = budget_client.put(URL, json={"daily_usd": value})
    assert resp.status_code == 400, resp.data
    assert _limits(budget_client) == (5.0, 80.0, "agent")


# -- GET /api/local/runtimes and /api/local/models ---------------------------


@pytest.fixture
def query_client(store):
    import time
    for i, (day, model) in enumerate([("2026-07-01", "model-a"), ("2026-12-10", "model-b")]):
        store.ingest({
            "id": "evt-%d" % i, "node_id": "n", "session_id": "s%d" % i,
            "agent_type": "openclaw", "event_type": "model_response",
            "ts": day + "T10:00:00+00:00", "model": model,
            "token_count": 100, "cost_usd": 0.25,
            "data": {"model": model, "usage": {"input_tokens": 60, "output_tokens": 40}},
        })
    store.flush()
    time.sleep(0.2)
    # Imported, never reloaded: other test files patch attributes on this
    # module object, and a reload here would leave them holding a stale one.
    import routes.local_query as lq
    from flask import Flask
    app = Flask(__name__)
    app.register_blueprint(lq.bp_local_query)
    return app.test_client()


@pytest.mark.parametrize("shape", ["runtimes", "models"])
def test_the_documented_rollup_urls_answer_json_rows(query_client, shape):
    resp = query_client.get("/api/local/" + shape)
    assert resp.status_code == 200, resp.data
    assert resp.is_json
    rows = resp.get_json()["rows"]
    assert len(rows) == 2, rows
    assert {str(r["day"])[:10] for r in rows} == {"2026-07-01", "2026-12-10"}
    post = query_client.post("/api/local/query", json={"shape": shape, "args": {}})
    assert post.get_json()["rows"] == rows


@pytest.mark.parametrize("shape", ["runtimes", "models"])
def test_since_narrows_the_rows_as_the_docs_show(query_client, shape):
    resp = query_client.get("/api/local/%s?since=2026-08-01" % shape)
    assert resp.status_code == 200
    rows = resp.get_json()["rows"]
    assert [str(r["day"])[:10] for r in rows] == ["2026-12-10"]


@pytest.mark.parametrize("shape", ["runtimes", "models"])
def test_the_rollup_urls_are_read_only(query_client, shape):
    for method in ("post", "put", "delete"):
        assert getattr(query_client, method)("/api/local/" + shape).status_code == 405
