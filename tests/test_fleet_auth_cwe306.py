"""Tests for fleet API authentication (CWE-306).

Before the fix, GET /api/nodes and GET /api/nodes/<node_id> ran with no
authentication at all, and the POST endpoints accepted anyone whenever
CLAWMETRY_FLEET_KEY was unset (the default), because _fleet_check_key
returned True for "no key configured". dashboard._check_auth also carved
/api/nodes* out of the gateway-token gate unconditionally.

These tests pin the fixed behaviour at the handler level:
  * a non-loopback caller with no credential gets 401 on all 4 endpoints
  * the fleet key fails closed when it is not configured
  * a valid X-Fleet-Key still registers nodes, pushes metrics, reads
  * a valid gateway token still reads the registry
  * direct loopback (the local dashboard UI) still works with no credential

Run with the rest of the fleet suites:
  python3 -m pytest tests/test_fleet_auth_cwe306.py tests/test_fleet_route_gates.py
"""
from __future__ import annotations

import json
import sqlite3
import threading

import pytest
from flask import Flask

REMOTE = {"REMOTE_ADDR": "203.0.113.7"}


class _NoClose:
    """Wrap a sqlite connection so handler db.close() calls are no-ops."""

    def __init__(self, conn):
        self._conn = conn

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def close(self):
        pass


@pytest.fixture
def fleet(monkeypatch):
    """Standalone app with bp_fleet, fleet helpers stubbed onto in-memory
    sqlite. Returns (app, dashboard_module)."""
    import dashboard as _d

    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE nodes (
            node_id TEXT PRIMARY KEY, name TEXT NOT NULL, hostname TEXT,
            tags TEXT, api_key_hash TEXT, version TEXT,
            registered_at REAL, last_seen_at REAL,
            status TEXT DEFAULT 'unknown'
        );
        CREATE TABLE node_metrics (
            id INTEGER PRIMARY KEY AUTOINCREMENT, node_id TEXT NOT NULL,
            timestamp REAL NOT NULL, metrics_json TEXT NOT NULL
        );
        """
    )
    wrapped = _NoClose(conn)
    monkeypatch.setattr(_d, "_fleet_db", lambda: wrapped, raising=False)
    monkeypatch.setattr(_d, "_fleet_db_lock", threading.Lock(), raising=False)
    monkeypatch.setattr(_d, "_fleet_update_statuses", lambda: None, raising=False)
    monkeypatch.setattr(_d, "_ext_emit", lambda *a, **k: None, raising=False)

    from routes.fleet_history import bp_fleet

    app = Flask(__name__)
    app.register_blueprint(bp_fleet)
    return app, _d


def _post(c, path, payload, **kw):
    return c.post(
        path, data=json.dumps(payload), content_type="application/json", **kw
    )


def _keys(monkeypatch, _d, fleet_key="sekret", gw_token="gw-token"):
    monkeypatch.setattr(_d, "FLEET_API_KEY", fleet_key, raising=False)
    monkeypatch.setattr(_d, "GATEWAY_TOKEN", gw_token, raising=False)


# ── Anonymous non-loopback: 401 on every endpoint ────────────────────────


@pytest.mark.parametrize(
    "path,method",
    [
        ("/api/nodes/register", "POST"),
        ("/api/nodes/node-abc/metrics", "POST"),
        ("/api/nodes", "GET"),
        ("/api/nodes/node-abc", "GET"),
    ],
)
def test_remote_anonymous_gets_401(fleet, monkeypatch, path, method):
    app, _d = fleet
    _keys(monkeypatch, _d)
    with app.test_client() as c:
        r = c.open(
            path,
            method=method,
            data=json.dumps({}),
            content_type="application/json",
            environ_base=REMOTE,
        )
        assert r.status_code == 401, f"{method} {path} returned {r.status_code}"


def test_remote_wrong_fleet_key_gets_401(fleet, monkeypatch):
    app, _d = fleet
    _keys(monkeypatch, _d)
    with app.test_client() as c:
        r = _post(
            c,
            "/api/nodes/register",
            {"node_id": "rogue"},
            headers={"X-Fleet-Key": "wrong"},
            environ_base=REMOTE,
        )
        assert r.status_code == 401
        r = c.get(
            "/api/nodes",
            headers={"X-Fleet-Key": "wrong"},
            environ_base=REMOTE,
        )
        assert r.status_code == 401


# ── Fail closed when no fleet key is configured ──────────────────────────


@pytest.mark.parametrize(
    "path",
    ["/api/nodes/register", "/api/nodes/node-abc/metrics"],
)
def test_remote_post_fails_closed_when_no_fleet_key(fleet, monkeypatch, path):
    """The pre-fix bypass: with CLAWMETRY_FLEET_KEY unset, _fleet_check_key
    returned True for everyone, so any remote caller could register rogue
    nodes on a default install."""
    app, _d = fleet
    _keys(monkeypatch, _d, fleet_key="")
    with app.test_client() as c:
        r = _post(
            c,
            path,
            {"node_id": "rogue"},
            headers={"X-Fleet-Key": "anything"},
            environ_base=REMOTE,
        )
        assert r.status_code == 401


def test_remote_get_401_when_nothing_configured(fleet, monkeypatch):
    app, _d = fleet
    _keys(monkeypatch, _d, fleet_key="", gw_token="")
    with app.test_client() as c:
        r = c.get("/api/nodes", environ_base=REMOTE)
        assert r.status_code == 401


# ── Legitimate flows still work ──────────────────────────────────────────


def test_remote_node_with_valid_fleet_key_registers_and_pushes(fleet, monkeypatch):
    app, _d = fleet
    _keys(monkeypatch, _d)
    with app.test_client() as c:
        r = _post(
            c,
            "/api/nodes/register",
            {"node_id": "node-1", "name": "Node 1"},
            headers={"X-Fleet-Key": "sekret"},
            environ_base=REMOTE,
        )
        assert r.status_code == 200
        assert r.get_json()["ok"] is True
        r = _post(
            c,
            "/api/nodes/node-1/metrics",
            {"cost": {"today_usd": 1.5}},
            headers={"X-Fleet-Key": "sekret"},
            environ_base=REMOTE,
        )
        assert r.status_code == 200


def test_remote_read_with_valid_fleet_key(fleet, monkeypatch):
    app, _d = fleet
    _keys(monkeypatch, _d)
    with app.test_client() as c:
        r = c.get(
            "/api/nodes",
            headers={"X-Fleet-Key": "sekret"},
            environ_base=REMOTE,
        )
        assert r.status_code == 200


def test_remote_read_with_gateway_token(fleet, monkeypatch):
    app, _d = fleet
    _keys(monkeypatch, _d)
    with app.test_client() as c:
        r = c.get(
            "/api/nodes",
            headers={"Authorization": "Bearer gw-token"},
            environ_base=REMOTE,
        )
        assert r.status_code == 200


def test_loopback_ui_reads_without_credential(fleet, monkeypatch):
    """The dashboard fleet page fetches /api/nodes same-origin from the
    local browser with no token header; direct loopback must stay trusted,
    exactly like the rest of /api/* under dashboard._check_auth."""
    app, _d = fleet
    _keys(monkeypatch, _d, fleet_key="", gw_token="")
    with app.test_client() as c:
        r = c.get("/api/nodes")
        assert r.status_code == 200


def test_loopback_register_without_fleet_key_still_works(fleet, monkeypatch):
    """Documented local dev/testing mode: no fleet key configured, caller
    on the same machine. Preserved, but now loopback-only."""
    app, _d = fleet
    _keys(monkeypatch, _d, fleet_key="")
    with app.test_client() as c:
        r = _post(c, "/api/nodes/register", {"node_id": "local-dev"})
        assert r.status_code == 200
