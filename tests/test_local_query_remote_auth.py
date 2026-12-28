"""Tests for dashboard-port authentication of /__local_query__/<method>.

The daemon's internal store RPC lives on two apps: the daemon's own
local server (loopback-only, global Bearer-token check in
clawmetry/local_server.py) and the dashboard app, via the shared
bp_local_query blueprint. On the dashboard port the route used to sit
outside every prefix dashboard._check_auth gates (/api/, /v1/), so the
gate returned early and any remote caller could dispatch the ~235
allowlisted LocalStore methods that the handler does not individually
token-check: bulk reads (query_events, raw_select_safe), writes and
deletes (delete_events_by_type, delete_brief, ...) and
update_approval_decision, which approves or denies a parked agent
action. The handler comment already stated the intent: the route "must
not bypass route authentication or local-origin/CSRF checks".

These tests pin the fixed behaviour at the gate level, using the real
dashboard._check_auth as the app's before_request (the same wiring the
OTLP compat app uses):

  * a non-loopback caller with no credential gets 401 and the store
    method is never dispatched
  * a cross-origin browser POST is refused by the CSRF guard (403)
  * a valid gateway token dispatches, as the dashboard's root credential
  * direct loopback (local tools, tests) still dispatches with no
    credential
  * the handler's own daemon-token subset check is unchanged
"""
from __future__ import annotations

import pytest
from flask import Flask

REMOTE = {"REMOTE_ADDR": "203.0.113.7"}
LOOPBACK = {"REMOTE_ADDR": "127.0.0.1"}


class _StubStore:
    """Records dispatches instead of touching a real store."""

    def __init__(self):
        self.calls = []

    def query_crons(self, **kwargs):
        self.calls.append(("query_crons", kwargs))
        return []

    def update_approval_decision(self, **kwargs):
        self.calls.append(("update_approval_decision", kwargs))
        return True

    def delete_events_by_type(self, **kwargs):
        self.calls.append(("delete_events_by_type", kwargs))
        return 0


@pytest.fixture
def rpc(monkeypatch):
    """Standalone app: bp_local_query behind the real dashboard gate."""
    import dashboard as _d
    from routes import local_query

    store = _StubStore()
    monkeypatch.setattr(local_query, "_store", lambda: store, raising=False)
    monkeypatch.setattr(_d, "GATEWAY_TOKEN", "test-gateway-token", raising=False)

    app = Flask(__name__)
    app.before_request(_d._check_auth)
    app.register_blueprint(local_query.bp_local_query)
    return app, store


def test_remote_no_credential_cannot_read(rpc):
    app, store = rpc
    client = app.test_client()
    resp = client.post(
        "/__local_query__/query_crons",
        json={"kwargs": {}},
        environ_overrides=REMOTE,
    )
    assert resp.status_code == 401
    assert store.calls == []


def test_remote_no_credential_cannot_decide_approval(rpc):
    app, store = rpc
    client = app.test_client()
    resp = client.post(
        "/__local_query__/update_approval_decision",
        json={"kwargs": {"approval_id": "a1", "decision": "approved"}},
        environ_overrides=REMOTE,
    )
    assert resp.status_code == 401
    assert store.calls == []


def test_remote_no_credential_cannot_delete(rpc):
    app, store = rpc
    client = app.test_client()
    resp = client.post(
        "/__local_query__/delete_events_by_type",
        json={"kwargs": {"event_type": "x"}},
        environ_overrides=REMOTE,
    )
    assert resp.status_code == 401
    assert store.calls == []


def test_remote_cross_origin_post_blocked_by_csrf_guard(rpc):
    app, store = rpc
    client = app.test_client()
    resp = client.post(
        "/__local_query__/query_crons",
        json={"kwargs": {}},
        headers={"Origin": "https://evil.example"},
        environ_overrides=REMOTE,
    )
    assert resp.status_code == 403
    assert store.calls == []


def test_remote_with_gateway_token_dispatches(rpc):
    app, store = rpc
    client = app.test_client()
    resp = client.post(
        "/__local_query__/query_crons",
        json={"kwargs": {}},
        headers={"Authorization": "Bearer " + "test-gateway-token"},
        environ_overrides=REMOTE,
    )
    assert resp.status_code == 200
    assert store.calls == [("query_crons", {})]


def test_loopback_no_credential_dispatches(rpc):
    app, store = rpc
    client = app.test_client()
    resp = client.post(
        "/__local_query__/query_crons",
        json={"kwargs": {}},
        environ_overrides=LOOPBACK,
    )
    assert resp.status_code == 200
    assert store.calls == [("query_crons", {})]


@pytest.fixture
def reports(monkeypatch):
    """Standalone app: bp_reports behind the real dashboard gate."""
    import dashboard as _d
    from routes.reports import bp_reports

    monkeypatch.setattr(_d, "GATEWAY_TOKEN", "test-gateway-token", raising=False)
    app = Flask(__name__)
    app.before_request(_d._check_auth)
    app.register_blueprint(bp_reports)
    return app


def test_remote_no_credential_cannot_read_reports_index(reports):
    client = reports.test_client()
    resp = client.get("/reports/", environ_overrides=REMOTE)
    assert resp.status_code == 401


def test_remote_no_credential_cannot_export_report_csv(reports, tmp_path, monkeypatch):
    from routes import reports as reports_mod

    monkeypatch.setattr(
        reports_mod, "_reports_dir", lambda: str(tmp_path), raising=False
    )
    (tmp_path / "ops.md").write_text(
        "# Ops\n<!-- duckdb: SELECT 1 AS n -->\n", encoding="utf-8"
    )
    client = reports.test_client()
    resp = client.get("/reports/ops/export.csv", environ_overrides=REMOTE)
    assert resp.status_code == 401


def test_loopback_can_read_reports_index(reports):
    client = reports.test_client()
    resp = client.get("/reports/", environ_overrides=LOOPBACK)
    assert resp.status_code == 200


def test_remote_with_gateway_token_can_read_reports_index(reports):
    client = reports.test_client()
    resp = client.get(
        "/reports/?token=" + "test-gateway-token",
        environ_overrides=REMOTE,
    )
    assert resp.status_code == 200


def test_handler_daemon_token_subset_still_enforced(rpc):
    """The handler's own daemon-token check for the extra-sensitive
    methods stays in force even for a caller the gate lets through."""
    app, store = rpc
    client = app.test_client()
    resp = client.post(
        "/__local_query__/custom_run_get",
        json={"kwargs": {"run_id": "r"}},
        environ_overrides=LOOPBACK,
    )
    assert resp.status_code == 401
    assert store.calls == []
