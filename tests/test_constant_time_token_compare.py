"""Constant-time token comparisons (CWE-208 hardening).

Two credential checks compared secrets with == / != while every other
auth path in the codebase uses hmac.compare_digest:

  * routes/meta.py /api/auth/check compared the presented token with
    the gateway token using ==. That endpoint is exempt from the
    gateway gate by design (it is how the UI learns whether a token
    is needed), so it is the one unauthenticated timing oracle for
    the gateway token.
  * clawmetry/local_server.py compared the daemon's local-query
    Bearer <redacted> with !=.

Timing attacks against a local tool are hard to exploit in practice;
these tests pin the behaviour (right token accepted, wrong token
rejected) and the constant-time comparison so the pattern does not
regress.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from flask import Flask, jsonify

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def local_server_app(monkeypatch):
    from clawmetry import local_server

    monkeypatch.setattr(local_server, "_token", "s3cret-daemon-token")
    app = local_server._make_app()

    @app.route("/ping")
    def ping():
        return jsonify({"ok": True})

    return app


def test_local_server_accepts_correct_token(local_server_app):
    client = local_server_app.test_client()
    resp = client.get(
        "/ping", headers={"Authorization": "Bearer " + "s3cret-daemon-token"}
    )
    assert resp.status_code == 200


def test_local_server_rejects_wrong_token(local_server_app):
    client = local_server_app.test_client()
    resp = client.get("/ping", headers={"Authorization": "Bearer wrong"})
    assert resp.status_code == 401


def test_local_server_rejects_missing_token(local_server_app):
    client = local_server_app.test_client()
    resp = client.get("/ping")
    assert resp.status_code == 401


def test_auth_check_uses_compare_digest():
    src = (REPO / "routes" / "meta.py").read_text(encoding="utf-8")
    assert "hmac.compare_digest(token, gateway_token)" in src
    assert not re.search(r"token == gateway_token", src)


def test_local_server_uses_compare_digest():
    src = (REPO / "clawmetry" / "local_server.py").read_text(encoding="utf-8")
    assert "hmac.compare_digest" in src
    assert "!= _token" not in src
