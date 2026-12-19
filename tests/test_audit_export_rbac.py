"""Audit export, RBAC role check, and the new audit producers.

Pins:
- GET /api/audit-log/export serves JSONL and CSV behind the audit_logs
  entitlement, redacts secret-looking detail values, and records the
  export itself.
- When an upstream auth layer names a principal, audit routes require
  admin or owner; a viewer gets 403. No principal keeps the local
  single-operator path.
- Entitlement denials and Muse external actions land audit rows with no
  secrets or content in them.
"""
from __future__ import annotations

import csv
import importlib
import io
import json
import sys
import types

import pytest
from flask import Flask


@pytest.fixture
def audit(monkeypatch, tmp_path):
    monkeypatch.setenv("CLAWMETRY_AUDIT_DB", str(tmp_path / "audit.db"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CLAWMETRY_ENFORCE", raising=False)
    sys.modules.pop("clawmetry.audit", None)
    import clawmetry.audit as A

    importlib.reload(A)
    import clawmetry.entitlements as e

    importlib.reload(e)
    e.invalidate()
    yield A
    e.invalidate()


def _client():
    from routes.audit import bp_audit

    app = Flask(__name__)
    app.register_blueprint(bp_audit)
    return app.test_client()


def _seed(audit):
    audit.audit_event(
        "approval.decision", actor="local", target="exec",
        result="denied", source="test",
        metadata={"policy": "rm-guard", "api_key": "should-not-export",
                  "nested": {"password": "also-secret", "keep": "yes"}},
    )
    audit.audit_event(
        "muse.external_action", actor="muse", target="send_message",
        result="observed", source="test",
        metadata={"runtime": "muse", "flags": ["external_action"]},
    )


# ── export ────────────────────────────────────────────────────────────────


def test_export_jsonl_redacts_and_records_itself(audit):
    _seed(audit)
    with _client() as c:
        r = c.get("/api/audit-log/export")
        assert r.status_code == 200
        assert "attachment" in r.headers["Content-Disposition"]
        rows = [json.loads(line) for line in r.get_data(as_text=True).splitlines()]
    assert {row["event_type"] for row in rows} == {
        "approval.decision", "muse.external_action"}
    body = r.get_data(as_text=True)
    assert "should-not-export" not in body
    assert "also-secret" not in body
    assert "[REDACTED]" in body
    # The export recorded itself for the next export to show.
    types = {t["event_type"] for t in audit.event_types()}
    assert "audit_log.export" in types
    export_row = next(
        row for row in audit.read_audit_log()
        if row["event_type"] == "audit_log.export")
    assert export_row["details"]["format"] == "jsonl"
    assert export_row["details"]["count"] == 2


def test_export_csv_and_filters(audit):
    _seed(audit)
    with _client() as c:
        r = c.get("/api/audit-log/export?format=csv"
                  "&event_type=muse.external_action")
        assert r.status_code == 200
        assert r.mimetype == "text/csv"
        rows = list(csv.DictReader(io.StringIO(r.get_data(as_text=True))))
    assert len(rows) == 1
    assert rows[0]["event_type"] == "muse.external_action"
    assert rows[0]["actor"] == "muse"
    assert json.loads(rows[0]["details"])["runtime"] == "muse"


def test_export_rejects_bad_format(audit):
    with _client() as c:
        r = c.get("/api/audit-log/export?format=xml")
        assert r.status_code == 400
        assert r.get_json()["error"] == "bad_format"


def test_export_402_when_enforced(audit, monkeypatch):
    monkeypatch.setenv("CLAWMETRY_ENFORCE", "1")
    import clawmetry.entitlements as e

    importlib.reload(e)
    e.invalidate()
    try:
        with _client() as c:
            r = c.get("/api/audit-log/export")
            assert r.status_code == 402
            body = r.get_json()
            assert body["error"] == "upgrade_required"
            assert body["feature"] == "audit_logs"
    finally:
        monkeypatch.delenv("CLAWMETRY_ENFORCE", raising=False)
        importlib.reload(e)
        e.invalidate()


# ── RBAC ──────────────────────────────────────────────────────────────────


def test_rbac_role_hierarchy():
    from clawmetry.rbac import has_role, normalize_role, role_denied

    assert has_role("owner", "admin") is True
    assert has_role("admin", "admin") is True
    assert has_role("operator", "admin") is False
    assert has_role("viewer", "viewer") is True
    assert has_role("superuser", "viewer") is False
    assert has_role(None, "admin") is False
    assert normalize_role(" Admin ") == "admin"
    assert normalize_role("root") is None
    # No principal: single-operator path, not denied by the role check.
    assert role_denied(None, "admin") is False
    assert role_denied({"id": "a", "role": None}, "admin") is True


def test_viewer_principal_gets_403_admin_passes(audit):
    _seed(audit)
    viewer = {"X-ClawMetry-Principal": "vera", "X-ClawMetry-Role": "viewer"}
    admin = {"X-ClawMetry-Principal": "ada", "X-ClawMetry-Role": "admin"}
    with _client() as c:
        assert c.get("/api/audit-log", headers=viewer).status_code == 403
        r = c.get("/api/audit-log/export", headers=viewer)
        assert r.status_code == 403
        assert r.get_json()["required_role"] == "admin"
        assert c.get("/api/audit-log", headers=admin).status_code == 200
        assert c.get("/api/audit-log/export",
                     headers=admin).status_code == 200
        # No principal: local single-operator path unchanged.
        assert c.get("/api/audit-log").status_code == 200
    types = {t["event_type"] for t in audit.event_types()}
    assert "audit_log.access_denied" in types


def test_unknown_role_principal_fails_closed(audit):
    headers = {"X-ClawMetry-Principal": "mallory",
               "X-ClawMetry-Role": "superuser"}
    with _client() as c:
        assert c.get("/api/audit-log/export", headers=headers).status_code == 403


# ── producers ─────────────────────────────────────────────────────────────


def test_gate_denial_records_audit(audit, monkeypatch):
    monkeypatch.setenv("CLAWMETRY_ENFORCE", "1")
    import clawmetry.entitlements as e

    importlib.reload(e)
    e.invalidate()
    try:
        from clawmetry._gate import gate

        app = Flask(__name__)

        @app.route("/paid")
        @gate("audit_logs")
        def _paid():
            return {"ok": True}

        with app.test_client() as c:
            assert c.get("/paid").status_code == 402
    finally:
        monkeypatch.delenv("CLAWMETRY_ENFORCE", raising=False)
        importlib.reload(e)
        e.invalidate()
    rows = [r for r in audit.read_audit_log()
            if r["event_type"] == "entitlement.feature_denied"]
    assert len(rows) == 1
    assert rows[0]["target"] == "audit_logs"
    assert rows[0]["details"]["result"] == "denied"


def test_sync_runtime_access_producer_dedupes(audit):
    import clawmetry.sync as sync

    state: dict = {}
    sync._audit_runtime_access(state, "muse", False, "cloud_starter")
    sync._audit_runtime_access(state, "muse", False, "cloud_starter")
    sync._audit_runtime_access(state, "muse", True, "trial")
    rows = audit.read_audit_log()
    assert [r["event_type"] for r in rows] == [
        "runtime.access_granted", "runtime.access_denied"]
    assert all(r["target"] == "muse" for r in rows)


def test_sync_muse_external_action_producer(audit):
    import clawmetry.sync as sync

    def ev(eid, tool, flags, content=""):
        return types.SimpleNamespace(
            id=eid, tool_name=tool, content=content,
            extra={"flags": flags})

    events = [
        ev("e1", "send_message", ["external_action"], content="secret body"),
        ev("e2", "exec", ["shell_exec"]),
        ev("e3", "gmail_send", ["external_action", "network"]),
    ]
    state: dict = {}
    assert sync._audit_muse_external_actions(state, "muse:s1", events) == 2
    # Re-ingest records nothing twice.
    assert sync._audit_muse_external_actions(state, "muse:s1", events) == 0
    rows = [r for r in audit.read_audit_log()
            if r["event_type"] == "muse.external_action"]
    assert {r["target"] for r in rows} == {"send_message", "gmail_send"}
    assert all("secret body" not in json.dumps(r) for r in rows)
    assert all(r["details"]["session_id"] == "muse:s1" for r in rows)
