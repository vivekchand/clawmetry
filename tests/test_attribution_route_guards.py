"""Guard tests for routes/attribution.py query bounds and response shapes."""
from __future__ import annotations

from flask import Flask
import pytest

import routes.attribution as attr_routes


@pytest.fixture()
def client():
    app = Flask(__name__)
    app.register_blueprint(attr_routes.bp_attribution)
    app.config["TESTING"] = True
    return app.test_client()


@pytest.mark.parametrize(
    ("raw_limit", "expected_limit"),
    [
        ("-5", 1),
        ("0", 1),
        ("9999", 500),
        ("abc", 100),
        ("", 100),
        ("25", 25),
    ],
)
def test_api_delivery_clamps_limit(client, monkeypatch, raw_limit, expected_limit):
    captured = {}

    def fake_via_daemon(method, **kwargs):
        captured["method"] = method
        captured.update(kwargs)
        return {"rows": [{"kind": "pr", "ref": "1"}], "totals": {}}

    monkeypatch.setattr(attr_routes, "_via_daemon", fake_via_daemon)
    resp = client.get(f"/api/delivery?limit={raw_limit}")
    assert resp.status_code == 200
    assert captured["method"] == "query_delivery"
    assert captured["limit"] == expected_limit


@pytest.mark.parametrize("bad_totals", ["bad", [1], 42])
def test_api_delivery_guards_non_dict_totals(client, monkeypatch, bad_totals):
    monkeypatch.setattr(
        attr_routes,
        "_via_daemon",
        lambda method, **kwargs: {"rows": [], "totals": bad_totals},
    )
    resp = client.get("/api/delivery?runtime=codex")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["totals"] == {}
    assert data["rows"] == []


@pytest.mark.parametrize("bad_rows", ["bad", {"a": 1}, 123])
def test_api_delivery_guards_non_list_rows(client, monkeypatch, bad_rows):
    monkeypatch.setattr(
        attr_routes,
        "_via_daemon",
        lambda method, **kwargs: {"rows": bad_rows, "totals": {}},
    )
    resp = client.get("/api/delivery")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["rows"] == []


@pytest.mark.parametrize("bad_usd", [True, "NaN", "inf", "-inf"])
def test_api_delivery_rejects_bool_and_nonfinite_attributed_usd(client, monkeypatch, bad_usd):
    monkeypatch.setattr(
        attr_routes,
        "_via_daemon",
        lambda method, **kwargs: {"rows": [], "totals": {"attributed_usd": bad_usd}},
    )
    resp = client.get("/api/delivery?runtime=codex")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["reason"].startswith("No pr delivery recorded for this runtime yet.")


@pytest.mark.parametrize(
    "bad_float",
    [float("nan"), float("inf"), float("-inf")],
)
def test_finite_float_rejects_nonfinite_floats(bad_float):
    assert attr_routes._finite_float(bad_float) == 0.0
    assert attr_routes._finite_float(True) == 0.0
    assert attr_routes._finite_float("12.5") == 12.5


@pytest.mark.parametrize("payload", [{"rows": "bad"}, {"rows": 123}, "bad", 42])
def test_api_delivery_session_guards_malformed_rows(client, monkeypatch, payload):
    monkeypatch.setattr(attr_routes, "_via_daemon", lambda method, **kwargs: payload)
    resp = client.get("/api/delivery/session/sess-1")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["artifacts"] == []
    assert data["available"] is True
