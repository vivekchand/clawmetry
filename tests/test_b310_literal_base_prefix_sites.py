"""The two `urlopen` sites whose base is a LITERAL PREFIX in the source.

Both were declared reviewed B310 true-negatives rather than wrapped in a
`clawmetry/url_guard.py` check, because at each one the scheme urlopen sees
is written in the file and no input reaches it. A comment-only declaration
is worth exactly as much as the code that makes it true, so this file pins
the properties each claim rests on:

* `dashboard._auto_discover_gateway` builds `http://127.0.0.1:{port}` from
  an f-string, and every member of `common_ports` passes through `int()`
  before it is appended. Only the digits after the colon vary. The one
  configurable base the function has, `OPENCLAW_GATEWAY_URL`, is RETURNED
  before the scan loop and never opened here -- so a future edit that
  opened it instead, or that let a raw string into `common_ports`, would
  turn a comment into a real `file://` open. Both halves are asserted.

* `.claude/sf_client.call` builds `BASE + path`, where `BASE` is the module
  literal "https://api.factory.8090.dev/v2/external-api". The load-bearing
  detail is not that BASE starts with https, but that it carries a PATH
  component: that closes the authority, so an appended `path` of
  "@evil.test/x" or "//evil.test/x" lands in the path rather than moving
  the host. A BASE edited down to bare "https://api.factory.8090.dev"
  would still read as https while letting a caller's `path` take the
  request -- with the X-API-Key header on it -- somewhere else. The shape
  is asserted, not just the constant.

Written against the functions rather than against the constants, for the
reason `tests/test_b310_scheme_pinned_call_sites.py` gives: the failure
mode worth catching is the call site changing, which a test of the
constants alone would still pass on.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path
from urllib.parse import urlsplit

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import dashboard  # noqa: E402

# ---------------------------------------------------------------------------
# .claude/sf_client.py is a script beside the repo's agent config, not an
# importable package, so it is loaded by path.
# ---------------------------------------------------------------------------
SF_CLIENT_PATH = REPO_ROOT / ".claude" / "sf_client.py"


def _load_sf_client():
    spec = importlib.util.spec_from_file_location(
        "_sf_client_under_test", SF_CLIENT_PATH
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# Values a configurer or caller could supply that would move the request if
# the literal prefix were not doing the work the declarations claim.
HOSTILE_STRINGS = [
    "file:///etc/passwd",
    "ftp://evil.test",
    "gopher://evil.test",
    "//evil.test/x",
    "@evil.test/x",
    "evil.test",
    "0:0",
    "",
    "   ",
]


# ---------------------------------------------------------------------------
# dashboard._auto_discover_gateway
# ---------------------------------------------------------------------------
@pytest.fixture()
def discover_env(monkeypatch, tmp_path):
    """Make the scan hermetic and record every urlopen it reaches.

    The capture RECORDS and then raises: `_auto_discover_gateway` wraps the
    HTTP leg in `except Exception: continue`, so a raising-only capture
    would be swallowed and a test that asserted on the exception would pass
    with the f-string replaced by a configured URL. Verified by swapping
    `url = f"http://127.0.0.1:{port}"` for `url = os.environ["X"]` -- the
    recording form fails every case below, a raising form failed none.
    """
    calls: list = []

    # No real gateway, no websocket connection, no docker shell-out.
    ws_stub = types.ModuleType("websocket")

    def _no_ws(*a, **k):
        raise OSError("no gateway in this test")

    ws_stub.create_connection = _no_ws
    monkeypatch.setitem(sys.modules, "websocket", ws_stub)
    monkeypatch.setattr(dashboard, "_gw_invoke_docker", lambda *a, **k: None)

    def _record(req, timeout=None, context=None):
        calls.append(getattr(req, "full_url", req))
        raise OSError("connection refused (test)")

    monkeypatch.setattr(dashboard._urllib_req, "urlopen", _record)

    # Point config-file discovery at an empty HOME so the developer's own
    # ~/.openclaw cannot add ports and change what this test measures.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", lambda: tmp_path, raising=False)
    monkeypatch.delenv("OPENCLAW_GATEWAY_URL", raising=False)
    monkeypatch.delenv("OPENCLAW_GATEWAY_PORT", raising=False)
    return calls


@pytest.mark.parametrize("value", HOSTILE_STRINGS)
def test_discover_port_env_cannot_move_scheme_or_host(value, monkeypatch, discover_env):
    """OPENCLAW_GATEWAY_PORT is interpolated into the URL. Whatever it says,
    every URL the scan opens is loopback http with a numeric port."""
    monkeypatch.setenv("OPENCLAW_GATEWAY_PORT", value)
    assert dashboard._auto_discover_gateway("tok") is None
    assert discover_env, "the HTTP fallback was never reached; test is vacuous"
    for url in discover_env:
        _assert_loopback_http(url)


@pytest.mark.parametrize("value", HOSTILE_STRINGS)
def test_discover_config_port_cannot_move_scheme_or_host(
    value, monkeypatch, tmp_path, discover_env
):
    """The same for a port read out of ~/.openclaw/openclaw.json, which is a
    file on disk rather than an env var and is parsed by a different branch."""
    cfg_dir = tmp_path / ".openclaw"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "openclaw.json").write_text(json.dumps({"gateway": {"port": value}}))
    assert dashboard._auto_discover_gateway("tok") is None
    assert discover_env, "the HTTP fallback was never reached; test is vacuous"
    for url in discover_env:
        _assert_loopback_http(url)


def _assert_loopback_http(url: str) -> None:
    parts = urlsplit(url)
    assert parts.scheme == "http", url
    assert parts.hostname == "127.0.0.1", url
    assert parts.port is not None and 0 < parts.port < 65536, url
    assert url.startswith("http://127.0.0.1:"), url
    assert url.endswith("/tools/invoke"), url


def test_discover_scan_ports_are_all_ints(monkeypatch, discover_env):
    """The declaration says `int()` is what keeps strings out of the URL.
    Assert the numeric type of every port actually interpolated, so a future
    branch that appends a raw value is caught even if it happens to look
    numeric."""
    monkeypatch.setenv("OPENCLAW_GATEWAY_PORT", "18999")
    dashboard._auto_discover_gateway("tok")
    ports = [urlsplit(u).port for u in discover_env]
    assert ports, "no URL was opened; test is vacuous"
    assert 18999 in ports, "the configured port was not scanned"
    assert all(isinstance(p, int) for p in ports)


def test_discover_returns_configured_url_without_opening_it(monkeypatch, discover_env):
    """The other half of the declaration: the one configurable base returns
    early and is never handed to this urlopen. If a future edit probes it
    before returning, this fails -- which is the case the comment claims
    cannot happen."""
    monkeypatch.setenv("OPENCLAW_GATEWAY_URL", "file:///etc/passwd")
    assert dashboard._auto_discover_gateway("tok") == "file:///etc/passwd"
    assert discover_env == [], "a configured URL reached urlopen"


# ---------------------------------------------------------------------------
# .claude/sf_client.call
# ---------------------------------------------------------------------------
@pytest.fixture()
def sf_client(monkeypatch):
    mod = _load_sf_client()
    monkeypatch.setattr(mod, "_key", lambda: "sf-test-key")
    return mod


@pytest.fixture()
def sf_calls(sf_client, monkeypatch):
    calls: list = []

    def _record(req, timeout=None, context=None):
        calls.append(req.full_url)
        raise OSError("no network in this test")

    monkeypatch.setattr(sf_client.urllib.request, "urlopen", _record)
    return calls


@pytest.mark.parametrize("path", HOSTILE_STRINGS + ["/sessions", "/../../admin"])
def test_sf_client_path_cannot_move_scheme_or_host(path, sf_client, sf_calls):
    """`path` is caller-controlled. None of these moves the request off
    https://api.factory.8090.dev."""
    with pytest.raises(OSError):
        sf_client.call("GET", path)
    assert len(sf_calls) == 1
    parts = urlsplit(sf_calls[0])
    assert parts.scheme == "https", sf_calls[0]
    assert parts.hostname == "api.factory.8090.dev", sf_calls[0]
    assert parts.username is None and parts.password is None, sf_calls[0]


@pytest.mark.parametrize("path", HOSTILE_STRINGS)
def test_sf_client_params_cannot_move_scheme_or_host(path, sf_client, sf_calls):
    """The query string is urlencoded, so it is a weaker vector than `path`
    -- asserted anyway, because it is appended to the same URL and a future
    edit that dropped the encoding would land here."""
    with pytest.raises(OSError):
        sf_client.call("GET", "/sessions", params={"q": path})
    parts = urlsplit(sf_calls[0])
    assert parts.scheme == "https"
    assert parts.hostname == "api.factory.8090.dev"


def test_sf_client_base_carries_a_path_component(sf_client):
    """The load-bearing property, stated as its own assertion.

    A BASE of "https://api.factory.8090.dev" (no path) would still be
    https, so a scheme-only check would pass -- but then `BASE + "@evil.test/x"`
    puts the real host in the userinfo and `evil.test` in the authority, and
    the X-API-Key header goes with it. The declaration depends on this
    trailing path, not just on the scheme.
    """
    parts = urlsplit(sf_client.BASE)
    assert parts.scheme == "https"
    assert parts.hostname == "api.factory.8090.dev"
    assert parts.path and parts.path != "/", sf_client.BASE
    assert not sf_client.BASE.endswith("/"), (
        "a trailing slash is fine for the host claim but changes every "
        "built path; kept out so the asserted URLs above stay exact"
    )


def test_sf_client_sends_the_key_as_a_header_not_in_the_url(sf_client, monkeypatch):
    """Why this site is worth a declaration rather than a shrug: the request
    carries a credential. Pinned so that a future edit moving the key into
    the query string (where it would reach any host the URL named) is a test
    failure here, in the file that explains the risk."""
    seen = {}

    def _record(req, timeout=None, context=None):
        seen["url"] = req.full_url
        seen["key"] = req.get_header("X-api-key")
        raise OSError("no network in this test")

    monkeypatch.setattr(sf_client.urllib.request, "urlopen", _record)
    with pytest.raises(OSError):
        sf_client.call("GET", "/sessions")
    assert seen["key"] == "sf-test-key"
    assert "sf-test-key" not in seen["url"]
