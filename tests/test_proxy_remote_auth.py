"""Tests for enforcement-proxy authentication (OSS-3).

Before the fix, clawmetry/proxy.py had no authentication on any route:
anyone who could reach the port could read /proxy/status|events|usage,
PATCH /proxy/config (rewriting the proxy's own protections), and relay
/v1/* requests that are forwarded with the server's own provider keys.
The default bind is loopback, but CLAWMETRY_PROXY_HOST / --host can widen
it, and then nothing gated any of it.

These tests pin the fixed behaviour, mirroring dashboard._check_auth:
  * a direct loopback caller is trusted (local use is unchanged)
  * a non-loopback caller must present the proxy token
    (Authorization: Bearer <token> or ?token=<token>)
  * when no token is configured, non-loopback callers fail closed (401)
  * a proxied caller (forwarded headers) is not treated as loopback
  * /health stays open: it is a liveness probe and discloses nothing

Run with the rest of the proxy suites:
  python3 -m pytest tests/test_proxy_remote_auth.py tests/test_proxy.py
"""
from __future__ import annotations

import pytest

REMOTE = {"REMOTE_ADDR": "203.0.113.7"}
TOKEN = "test-proxy-token-0123456789"


def _app(monkeypatch, auth_token=""):
    from clawmetry import proxy as _proxy

    cfg = _proxy.ProxyConfig()
    cfg.auth_token = auth_token
    cfg.providers = {
        "anthropic": _proxy.ProviderConfig(
            api_key_env="ANTHROPIC_API_KEY", base_url="https://api.anthropic.com"
        ),
    }
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    return _proxy.create_proxy_app(cfg)


# ── Fail closed when no token is configured ─────────────────────────────


def test_remote_status_refused_when_no_token_configured(monkeypatch):
    client = _app(monkeypatch).test_client()
    resp = client.get("/proxy/status", environ_base=REMOTE)
    assert resp.status_code == 401
    assert resp.get_json().get("needsSetup") is True


def test_remote_config_patch_refused_when_no_token_configured(monkeypatch):
    client = _app(monkeypatch).test_client()
    resp = client.patch(
        "/proxy/config", json={"budget": {"daily_usd": 0}}, environ_base=REMOTE
    )
    assert resp.status_code == 401


def test_remote_relay_refused_when_no_token_configured(monkeypatch):
    client = _app(monkeypatch).test_client()
    resp = client.post(
        "/v1/messages",
        json={"model": "claude-3-5-sonnet", "messages": [], "stream": False},
        headers={"x-api-key": "sk-ant-test"},
        environ_base=REMOTE,
    )
    assert resp.status_code == 401


# ── Token configured: credential required, wrong fails, right passes ────


def test_remote_status_refused_without_credential(monkeypatch):
    client = _app(monkeypatch, auth_token=TOKEN).test_client()
    assert client.get("/proxy/status", environ_base=REMOTE).status_code == 401


def test_remote_status_refused_with_wrong_token(monkeypatch):
    client = _app(monkeypatch, auth_token=TOKEN).test_client()
    resp = client.get(
        "/proxy/status",
        headers={"Authorization": "Bearer wrong-token"},
        environ_base=REMOTE,
    )
    assert resp.status_code == 401


def test_remote_status_ok_with_bearer_token(monkeypatch):
    client = _app(monkeypatch, auth_token=TOKEN).test_client()
    resp = client.get(
        "/proxy/status",
        headers={"Authorization": f"Bearer {TOKEN}"},
        environ_base=REMOTE,
    )
    assert resp.status_code == 200


def test_remote_status_ok_with_query_token(monkeypatch):
    client = _app(monkeypatch, auth_token=TOKEN).test_client()
    resp = client.get(f"/proxy/status?token={TOKEN}", environ_base=REMOTE)
    assert resp.status_code == 200


def test_remote_config_patch_ok_with_bearer_token(monkeypatch):
    client = _app(monkeypatch, auth_token=TOKEN).test_client()
    resp = client.patch(
        "/proxy/config",
        json={"budget": {"daily_usd": 42.0}},
        headers={"Authorization": f"Bearer {TOKEN}"},
        environ_base=REMOTE,
    )
    assert resp.status_code == 200


def test_remote_relay_passes_gate_with_bearer_token(monkeypatch):
    """With a valid token the /v1 relay gets past the auth gate (and on
    to the upstream forward, which we trap so nothing leaves the box)."""
    from clawmetry import proxy as _proxy

    calls = []

    def _fake(*a, **k):
        calls.append(a)
        raise AssertionError("reached urlopen: gate passed, as expected")

    monkeypatch.setattr(_proxy, "urlopen", _fake)
    client = _app(monkeypatch, auth_token=TOKEN).test_client()
    resp = client.post(
        "/v1/messages",
        json={"model": "claude-3-5-sonnet", "messages": [], "stream": False},
        headers={"x-api-key": "sk-ant-test", "Authorization": f"Bearer {TOKEN}"},
        environ_base=REMOTE,
    )
    assert resp.status_code != 401
    assert calls, "request never reached the upstream forward"


# ── Loopback behaviour is unchanged ──────────────────────────────────────


def test_loopback_status_ok_without_token(monkeypatch):
    client = _app(monkeypatch).test_client()
    assert client.get("/proxy/status").status_code == 200


def test_loopback_config_patch_ok_without_token(monkeypatch):
    client = _app(monkeypatch).test_client()
    resp = client.patch("/proxy/config", json={"budget": {"daily_usd": 42.0}})
    assert resp.status_code == 200


def test_proxied_loopback_is_not_trusted(monkeypatch):
    """A request that arrives over loopback but carries forwarded headers
    came through a proxy: it must authenticate like any remote caller."""
    client = _app(monkeypatch).test_client()
    resp = client.get(
        "/proxy/status", headers={"X-Forwarded-For": "198.51.100.23"}
    )
    assert resp.status_code == 401


def test_health_open_for_remote(monkeypatch):
    client = _app(monkeypatch).test_client()
    resp = client.get("/health", environ_base=REMOTE)
    assert resp.status_code == 200


# ── Token resolution in ProxyConfig.load ─────────────────────────────────


def test_load_reads_proxy_token_env(monkeypatch, tmp_path):
    from clawmetry import proxy as _proxy

    monkeypatch.setattr(_proxy, "PROXY_CONFIG_FILE", tmp_path / "proxy.json")
    monkeypatch.setenv("CLAWMETRY_PROXY_TOKEN", TOKEN)
    monkeypatch.delenv("OPENCLAW_GATEWAY_TOKEN", raising=False)
    assert _proxy.ProxyConfig.load().auth_token == TOKEN


def test_load_falls_back_to_gateway_token_env(monkeypatch, tmp_path):
    from clawmetry import proxy as _proxy

    monkeypatch.setattr(_proxy, "PROXY_CONFIG_FILE", tmp_path / "proxy.json")
    monkeypatch.delenv("CLAWMETRY_PROXY_TOKEN", raising=False)
    monkeypatch.setenv("OPENCLAW_GATEWAY_TOKEN", TOKEN)
    assert _proxy.ProxyConfig.load().auth_token == TOKEN


def test_load_reads_auth_token_from_config_file(monkeypatch, tmp_path):
    import json

    from clawmetry import proxy as _proxy

    cfg_file = tmp_path / "proxy.json"
    cfg_file.write_text(json.dumps({"auth_token": TOKEN}))
    monkeypatch.setattr(_proxy, "PROXY_CONFIG_FILE", cfg_file)
    monkeypatch.delenv("CLAWMETRY_PROXY_TOKEN", raising=False)
    monkeypatch.delenv("OPENCLAW_GATEWAY_TOKEN", raising=False)
    assert _proxy.ProxyConfig.load().auth_token == TOKEN
