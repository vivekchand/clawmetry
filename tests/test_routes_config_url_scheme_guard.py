"""Every ``routes/`` urlopen whose URL comes from configuration screens it.

``urllib.request.urlopen`` opens ``file://`` and ``ftp://`` as well as HTTP,
and it serves a ``file://`` URL even when the ``Request`` carries a ``data=``
body. ``clawmetry/url_guard.py`` has carried that rule since #6325, and
``tests/test_webhook_scheme_guard.py`` holds the three webhook dispatch
paths to it.

Seven ``urlopen`` sites in ``routes/`` were outside that guard, and each one
builds its URL from configuration rather than from a literal:

  * ``routes/channels.py`` reads ``channels.bluebubbles.serverUrl`` out of
    ``~/.openclaw/openclaw.json`` -- a file ClawMetry reads but never writes.
  * ``routes/overview.py`` resolves ``endpoints.app_url()``
    (``CLAWMETRY_APP_BASE`` / ``CLAWMETRY_ENDPOINT`` / ``CLAWMETRY_INGEST_URL``
    / ``~/.clawmetry/config.json``) for the cloud proxy and the two OTP
    round-trips.
  * ``routes/trial.py`` resolves ``license._cloud_base()``
    (``CLAWMETRY_LICENSE_SERVER``, else the ingest URL) for the trial redeem
    and the checkout-session mint.

Those resolvers are deliberately overridable -- repointing them is how a
self-hosted deployment works -- so the scheme they return is configuration,
not a constant, and nothing checked it before the request was built.

Written against the ROUTE HANDLERS rather than against ``is_http_url``, for
the reason ``tests/test_webhook_scheme_guard.py`` gives: the gap was never
that the predicate was wrong, it was that nothing invoked it. A test that
only exercised the predicate would still pass on the day someone drops the
call.
"""

from __future__ import annotations

import importlib
import json
import urllib.request
from typing import ClassVar

import pytest
from flask import Flask

# Schemes urlopen will happily open, plus the host-less and empty cases.
BAD_URLS = [
    "file:///etc/passwd",
    "ftp://example.invalid/x",
    "gopher://example.invalid/1",
    "http:///no-host",
    "",
]


@pytest.fixture
def no_urlopen(monkeypatch):
    """Record every urlopen call and make it a hard failure."""
    calls = []

    def _boom(req, *a, **k):
        calls.append(getattr(req, "full_url", req))
        raise AssertionError("urlopen was called for a rejected URL")

    monkeypatch.setattr(urllib.request, "urlopen", _boom)
    return calls


class _Resp:
    """Minimal urlopen response, enough for the handlers under test."""

    status = 200
    headers: ClassVar[dict] = {"Content-Type": "application/json"}

    def __init__(self, body=b"{}"):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _client(module, blueprint_name):
    mod = importlib.import_module(module)
    app = Flask(__name__)
    app.register_blueprint(getattr(mod, blueprint_name))
    app.config["TESTING"] = True
    return mod, app.test_client()


# ── routes/channels.py: bluebubbles serverUrl ──────────────────────────────


@pytest.mark.parametrize("url", [u for u in BAD_URLS if u])
def test_bluebubbles_server_url_scheme_screened(url, monkeypatch, tmp_path,
                                                no_urlopen):
    """A non-http(s) ``serverUrl`` must never reach the REST probe.

    The endpoint has log-parsing fallbacks, so it still answers 200 with an
    empty HOME; the assertion that matters is that urlopen was not reached.
    """
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg_dir = tmp_path / ".openclaw"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "openclaw.json").write_text(json.dumps(
        {"channels": {"bluebubbles": {"serverUrl": url, "password": "x"}}}
    ))
    monkeypatch.setenv("CLAWMETRY_LOCAL_STORE_READ", "0")

    _mod, client = _client("routes.channels", "bp_channels")
    client.get("/api/channel/bluebubbles")
    assert no_urlopen == []


def test_bluebubbles_http_server_url_still_probed(monkeypatch, tmp_path):
    """Positive control: an http(s) ``serverUrl`` still reaches urlopen."""
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg_dir = tmp_path / ".openclaw"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "openclaw.json").write_text(json.dumps(
        {"channels": {"bluebubbles": {"serverUrl": "http://127.0.0.1:1234",
                                      "password": "x"}}}
    ))
    monkeypatch.setenv("CLAWMETRY_LOCAL_STORE_READ", "0")

    seen = []

    def _ok(req, *a, **k):
        seen.append(getattr(req, "full_url", req))
        return _Resp(b'{"data": {"total": 3}}')

    monkeypatch.setattr(urllib.request, "urlopen", _ok)

    _mod, client = _client("routes.channels", "bp_channels")
    client.get("/api/channel/bluebubbles")
    assert seen, "an http:// serverUrl must still be probed"
    assert all(s.startswith("http://127.0.0.1:1234/") for s in seen), seen


# ── routes/overview.py: endpoints.app_url() ────────────────────────────────


@pytest.fixture
def overview(monkeypatch):
    mod, client = _client("routes.overview", "bp_overview")
    import dashboard as _d

    monkeypatch.setattr(_d, "_read_cloud_token", lambda: "cm_test")
    return mod, client


def _point_app_url(monkeypatch, value):
    """Repoint every env source endpoints.app_url() reads."""
    from clawmetry import endpoints as _ep

    monkeypatch.setattr(_ep, "app_url", lambda: value)
    return _ep


@pytest.mark.parametrize("url", BAD_URLS)
def test_cloud_proxy_rejects_non_http_endpoint(url, monkeypatch, overview,
                                               no_urlopen):
    _point_app_url(monkeypatch, url)
    _mod, client = overview
    resp = client.get("/api/cloud-proxy/api/alerts")
    assert resp.status_code == 502, resp.status_code
    assert no_urlopen == []


@pytest.mark.parametrize("url", BAD_URLS)
def test_send_otp_rejects_non_http_endpoint(url, monkeypatch, overview,
                                            no_urlopen):
    _point_app_url(monkeypatch, url)
    _mod, client = overview
    resp = client.post("/api/cloud-cta/send-otp", json={"email": "a@b.co"})
    assert resp.status_code == 502, resp.status_code
    assert no_urlopen == []


@pytest.mark.parametrize("url", BAD_URLS)
def test_verify_otp_rejects_non_http_endpoint(url, monkeypatch, overview,
                                              no_urlopen):
    _point_app_url(monkeypatch, url)
    _mod, client = overview
    resp = client.post("/api/cloud-cta/verify-otp",
                       json={"email": "a@b.co", "code": "123456"})
    assert resp.status_code == 502, resp.status_code
    assert no_urlopen == []


def test_cloud_proxy_http_endpoint_still_reaches_urlopen(monkeypatch,
                                                         overview):
    """Positive control: a normal https endpoint is still proxied."""
    _point_app_url(monkeypatch, "https://app.example.com")
    seen = []

    def _ok(req, *a, **k):
        seen.append(getattr(req, "full_url", req))
        return _Resp(b'{"ok": true}')

    monkeypatch.setattr(urllib.request, "urlopen", _ok)
    _mod, client = overview
    resp = client.get("/api/cloud-proxy/api/alerts")
    assert resp.status_code == 200, resp.status_code
    assert seen == ["https://app.example.com/api/alerts"], seen


# ── routes/trial.py: license._cloud_base() ─────────────────────────────────


def _point_cloud_base(monkeypatch, value):
    from clawmetry import license as _lic

    monkeypatch.setattr(_lic, "_cloud_base", lambda: value)
    return _lic


@pytest.mark.parametrize("url", BAD_URLS)
def test_trial_activate_rejects_non_http_license_server(url, monkeypatch,
                                                        no_urlopen):
    _point_cloud_base(monkeypatch, url)
    monkeypatch.delenv("CLOUD_MODE", raising=False)
    _mod, client = _client("routes.trial", "bp_trial")
    resp = client.post("/api/trial/activate",
                       json={"email": "a@b.co", "code": "123456"})
    assert resp.status_code == 502, (resp.status_code, resp.data[:200])
    assert no_urlopen == []


@pytest.mark.parametrize("url", BAD_URLS)
def test_trial_checkout_rejects_non_http_license_server(url, monkeypatch,
                                                        no_urlopen):
    """The checkout mint is best-effort: it must fall through, not fetch.

    A non-http(s) base makes the mint raise before the request is built, so
    the handler still answers 200 from the cached / generic upgrade URL.
    """
    _point_cloud_base(monkeypatch, url)
    monkeypatch.delenv("CLOUD_MODE", raising=False)
    mod, client = _client("routes.trial", "bp_trial")
    # The mint is gated on this node having a local api_key; without one the
    # handler never reaches the request and the test would prove nothing.
    monkeypatch.setattr(mod, "_local_api_key", lambda: "cm_test")
    resp = client.post("/api/trial/checkout", json={})
    assert resp.status_code == 200, resp.status_code
    assert no_urlopen == []


def test_trial_checkout_http_license_server_still_mints(monkeypatch):
    """Positive control: an https base still reaches the mint request."""
    _point_cloud_base(monkeypatch, "https://ingest.example.com")
    monkeypatch.delenv("CLOUD_MODE", raising=False)
    seen = []

    def _ok(req, *a, **k):
        seen.append(getattr(req, "full_url", req))
        return _Resp(b'{"ok": true, "url": "https://checkout.example.com/s/1"}')

    monkeypatch.setattr(urllib.request, "urlopen", _ok)
    mod, client = _client("routes.trial", "bp_trial")
    monkeypatch.setattr(mod, "_local_api_key", lambda: "cm_test")
    resp = client.post("/api/trial/checkout", json={})
    assert resp.status_code == 200, resp.status_code
    assert seen and seen[0].startswith("https://ingest.example.com/"), seen
