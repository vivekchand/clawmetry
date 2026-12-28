"""Tests for the fleet node_id stored-XSS fix.

The fleet page (dashboard FLEET_HTML) renders each node card with
innerHTML and interpolated node_id raw inside an onclick handler:

    onclick="location.href='/api/nodes/${n.node_id}'"

Registration accepted any non-empty node_id, so a caller who could
register a node (a fleet-key holder, or anyone when no fleet key is
configured and the caller is loopback) could store a node_id like
``x';alert(1);//`` and run script in the operator's dashboard origin
when the operator opened /fleet.

The fix is two layers:
  * registration rejects node_ids outside the identifier character
    set real nodes use (letters, digits, dot, dash, underscore, plus,
    at-sign), so the payload can never be stored;
  * the template URL-encodes node_id (encodeURIComponent), so an id
    stored before the validation existed still cannot break out of
    the attribute or the JS string.

Run with the fleet suites:
  python3 -m pytest tests/test_fleet_node_id_xss.py tests/test_fleet_auth_cwe306.py
"""
from __future__ import annotations

import re
import sqlite3
import threading

import pytest
from flask import Flask

REMOTE = {"REMOTE_ADDR": "203.0.113.7"}


class _NoClose:
    def __init__(self, conn):
        self._conn = conn

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def close(self):
        pass


@pytest.fixture
def fleet(monkeypatch):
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
    monkeypatch.setattr(_d, "FLEET_API_KEY", "test-fleet-key", raising=False)

    from routes.fleet_history import bp_fleet

    app = Flask(__name__)
    app.register_blueprint(bp_fleet)
    return app


def _register(client, node_id):
    return client.post(
        "/api/nodes/register",
        json={"node_id": node_id, "name": "n"},
        headers={"X-Fleet-Key": "test-fleet-key"},
        environ_overrides=REMOTE,
    )


@pytest.mark.parametrize(
    "payload",
    [
        "x';alert(1);//",
        'x"><img src=x onerror=alert(1)>',
        "a b",
        "a/b",
        "a\\b",
        "a<b",
        "a\nb",
    ],
)
def test_register_rejects_script_breaking_node_ids(fleet, payload):
    client = fleet.test_client()
    resp = _register(client, payload)
    assert resp.status_code == 400


@pytest.mark.parametrize(
    "node_id",
    [
        "vivek+htch-runtime",
        "host-1.example.local",
        "node_42",
        "my-node",
        "a@b",
    ],
)
def test_register_accepts_real_node_ids(fleet, node_id):
    client = fleet.test_client()
    resp = _register(client, node_id)
    assert resp.status_code == 200


def test_fleet_template_url_encodes_node_id():
    import dashboard as _d

    html = _d.FLEET_HTML
    assert "encodeURIComponent(n.node_id)" in html
    assert not re.search(r"location\.href='/api/nodes/\$\{n\.node_id\}'", html)
