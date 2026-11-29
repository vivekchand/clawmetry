"""Every ``clawmetry/cli.py`` urlopen whose URL comes from configuration screens it.

``urllib.request.urlopen`` opens ``file://`` and ``ftp://`` as well as HTTP,
and it serves a ``file://`` URL even when the ``Request`` carries a ``data=``
body. ``clawmetry/url_guard.py`` has carried that rule since #6325;
``tests/test_webhook_scheme_guard.py`` holds the three webhook dispatch paths
to it, and ``tests/test_routes_config_url_scheme_guard.py`` the seven
``routes/`` sites (#6741).

``clawmetry/cli.py`` has twelve ``urlopen`` sites. Three address loopback
through a literal ``http://`` prefix (``_ensure_local_dashboard``, the proxy
status read, the compliance-bundle POST) and one is the literal
``https://pypi.org/pypi/clawmetry/json`` update check -- their scheme is a
constant in the source and nothing configurable can move it. The other eight
resolve their base through ``clawmetry.endpoints`` or
``clawmetry.license._cloud_base()``:

  * ``_post_json`` -- the shared POST helper. All three callers
    (``connect``, the OTP round-trip, ``_claim_node``) pass
    ``endpoints.ingest_url()`` + a path.
  * ``_instant_register`` -- ``POST /api/register``.
  * ``_activate_signup_trial`` -- ``license._cloud_base()``
    (``CLAWMETRY_LICENSE_SERVER``, else the ingest URL).
  * ``_cmd_uninstall``'s background ``/api/unregister`` purge --
    ``endpoints.app_url()``.
  * ``_resolve_account_email`` -- ``endpoints.app_url()``.
  * ``_purge_cloud_data`` and ``_purge_cloud_node_fallback`` --
    ``endpoints.ingest_url()``.
  * ``_cmd_export`` -- ``endpoints.ingest_url()``.

Those resolvers are deliberately overridable -- repointing them is how a
self-hosted deployment works -- so the scheme they return is configuration,
not a constant, and nothing checked it before the request was built.

Written against the CALL SITES rather than against ``is_http_url``, for the
reason ``tests/test_webhook_scheme_guard.py`` gives: the gap was never that
the predicate was wrong, it was that nothing invoked it. A test that only
exercised the predicate would still pass on the day someone drops the call.
Each case therefore makes ``urlopen`` itself a hard failure, so a dropped
guard fails here rather than reaching the network.

``_cmd_uninstall``'s purge runs in a daemon thread inside a command that
deletes the install, so it is held to the rule structurally (its enclosing
function must screen the base) rather than by being called. Every other site
is exercised directly, and ``test_good_base_still_reaches_urlopen`` is the
control that keeps these from passing by refusing everything.
"""

from __future__ import annotations

import inspect
import json
import urllib.error
import urllib.request

import pytest

from clawmetry import cli as _cli

# Schemes urlopen will happily open, plus the host-less and empty cases.
BAD_URLS = [
    "file:///etc/passwd",
    "ftp://example.invalid/x",
    "gopher://example.invalid/1",
    "http:///no-host",
    "",
]

# `license._cloud_base()` treats an EMPTY `CLAWMETRY_LICENSE_SERVER` as
# "not set" and falls through to the ingest URL, so "" is not a bad base
# there -- it resolves to the https:// default, which must still be allowed.
# The empty case stays in BAD_URLS for the sites that use the configured
# value directly.
BAD_BASES = [u for u in BAD_URLS if u]


@pytest.fixture
def no_urlopen(monkeypatch):
    """Record every urlopen call, and refuse to perform one.

    The returned list is what each case asserts on. Raising alone is not
    enough: most of these call sites are best-effort by contract and sit
    under a blanket ``except Exception``, which swallows the failure and
    returns the very value the guard is supposed to produce. A test that
    only checked the return value would pass with no guard at all -- so the
    list is checked too, and that is what pins the request to never being
    built.
    """
    calls = []

    def _boom(req, *a, **k):
        calls.append(getattr(req, "full_url", req))
        raise AssertionError("urlopen was called for a rejected URL")

    monkeypatch.setattr(urllib.request, "urlopen", _boom)
    return calls


def _repoint(monkeypatch, base):
    """Point every endpoint resolver at `base`, as configuration would."""
    from clawmetry import endpoints as _ep

    monkeypatch.setattr(_ep, "ingest_url", lambda: base)
    monkeypatch.setattr(_ep, "app_url", lambda: base)


# --------------------------------------------------------------------------
# _post_json -- the shared POST helper behind connect / OTP / claim.
# --------------------------------------------------------------------------
@pytest.mark.parametrize("bad", BAD_URLS)
def test_post_json_refuses_non_http(bad, no_urlopen):
    payload, status = _cli._post_json(bad + "/auth", {"x": 1})
    assert no_urlopen == []
    assert status == 0
    assert "http(s)" in payload["error"]


# --------------------------------------------------------------------------
# _instant_register -- POST /api/register
# --------------------------------------------------------------------------
@pytest.mark.parametrize("bad", BAD_URLS)
def test_instant_register_refuses_non_http(bad, monkeypatch, no_urlopen):
    _repoint(monkeypatch, bad)
    plain = str
    assert _cli._instant_register(plain, plain, plain) is None
    assert no_urlopen == []


# --------------------------------------------------------------------------
# _activate_signup_trial -- license._cloud_base()
# --------------------------------------------------------------------------
@pytest.mark.parametrize("bad", BAD_BASES)
def test_activate_signup_trial_refuses_non_http(bad, tmp_path, monkeypatch, no_urlopen):
    home = tmp_path / "home"
    (home / ".clawmetry").mkdir(parents=True)
    (home / ".clawmetry" / "config.json").write_text(
        json.dumps({"api_key": "cm_" + "a" * 20}), encoding="utf-8"
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("CLAWMETRY_LICENSE_SERVER", bad)
    assert _cli._activate_signup_trial("test") is False
    assert no_urlopen == []


# --------------------------------------------------------------------------
# _resolve_account_email -- endpoints.app_url()
# --------------------------------------------------------------------------
@pytest.mark.parametrize("bad", BAD_URLS)
def test_resolve_account_email_refuses_non_http(bad, monkeypatch, no_urlopen):
    _repoint(monkeypatch, bad)
    assert _cli._resolve_account_email("cm_" + "a" * 20) == (None, None)
    assert no_urlopen == []


# --------------------------------------------------------------------------
# _purge_cloud_data / _purge_cloud_node_fallback -- endpoints.ingest_url()
#
# Both sit behind `_purge_cloud_data`'s `is_custom_endpoint()` early return,
# which answers True (and skips the purge) for any repointed endpoint -- so
# in the shipped flow a non-HTTP base never reaches either request. These
# guards are defence in depth: they hold the invariant "no ingest_url()
# urlopen in this module runs unscreened" regardless of what that early
# return does next. `is_custom_endpoint` is pinned False here so the request
# path is actually entered.
# --------------------------------------------------------------------------
@pytest.mark.parametrize("bad", BAD_URLS)
def test_purge_cloud_data_refuses_non_http(bad, monkeypatch, no_urlopen):
    from clawmetry import endpoints as _ep

    _repoint(monkeypatch, bad)
    monkeypatch.setattr(_ep, "is_custom_endpoint", lambda: False)
    ok, detail = _cli._purge_cloud_data("cm_" + "a" * 20)
    assert no_urlopen == []
    assert ok is False
    assert "http(s)" in detail


@pytest.mark.parametrize("bad", BAD_URLS)
def test_purge_cloud_node_fallback_refuses_non_http(
    bad, tmp_path, monkeypatch, no_urlopen
):
    from clawmetry import sync as _sync

    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"node_id": "node-1"}), encoding="utf-8")
    monkeypatch.setattr(_sync, "CONFIG_FILE", str(cfg))
    _repoint(monkeypatch, bad)
    ok, detail = _cli._purge_cloud_node_fallback("cm_" + "a" * 20)
    assert no_urlopen == []
    assert ok is False
    assert "http(s)" in detail


# --------------------------------------------------------------------------
# _cmd_export -- endpoints.ingest_url()
# --------------------------------------------------------------------------
@pytest.mark.parametrize("bad", BAD_URLS)
def test_cmd_export_refuses_non_http(bad, monkeypatch, no_urlopen):
    _repoint(monkeypatch, bad)
    monkeypatch.setenv("CLAWMETRY_API_KEY", "cm_" + "a" * 20)

    class _Args:
        date_from = None
        date_to = None
        format = "jsonl"
        out = None

    with pytest.raises(SystemExit) as exc:
        _cli._cmd_export(_Args())
    assert exc.value.code == 1
    assert no_urlopen == []


# --------------------------------------------------------------------------
# The uninstall purge thread, held structurally.
# --------------------------------------------------------------------------
def test_uninstall_purge_screens_configured_base():
    src = inspect.getsource(_cli._cmd_uninstall)
    assert "/api/unregister" in src, (
        "the uninstall purge moved; re-point this guard at its new home"
    )
    assert "is_http_url" in src, (
        "clawmetry/cli.py's /api/unregister purge builds its URL from "
        "endpoints.app_url(), which is configuration -- screen it with "
        "clawmetry.url_guard.is_http_url before the request is built"
    )


# --------------------------------------------------------------------------
# Control: the guards must not refuse a legitimate configured base.
#
# Without this, every test above would still pass if a guard rejected
# everything -- including the https:// endpoint a real install uses.
# --------------------------------------------------------------------------
def test_good_base_still_reaches_urlopen(monkeypatch):
    reached = []

    class _Resp:
        def read(self):
            return b"{}"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def _record(req, *a, **k):
        reached.append(getattr(req, "full_url", req))
        return _Resp()

    monkeypatch.setattr(urllib.request, "urlopen", _record)

    payload, status = _cli._post_json("https://ingest.example.com/auth", {"x": 1})
    assert status == 200, payload
    assert reached == ["https://ingest.example.com/auth"]

    _repoint(monkeypatch, "https://app.example.com")
    assert _cli._resolve_account_email("cm_" + "a" * 20) == (None, None)
    assert reached[-1] == "https://app.example.com/api/cloud/account"


def test_localhost_override_still_allowed(monkeypatch):
    """`http://localhost` / `http://127.0.0.1` stay usable.

    `license._cloud_base()` documents these as its only non-HTTPS values, and
    ClawMetry is local-first -- the scheme half of the policy must not take
    them out. (`url_guard` carries the scheme half only, deliberately; see
    its module docstring on why the address half is not safe to switch on.)
    """
    reached = []

    def _record(req, *a, **k):
        reached.append(getattr(req, "full_url", req))
        raise urllib.error.URLError("no listener")

    monkeypatch.setattr(urllib.request, "urlopen", _record)
    for base in ("http://localhost:8787", "http://127.0.0.1:8787"):
        reached.clear()
        payload, status = _cli._post_json(base + "/auth", {"x": 1})
        assert reached == [base + "/auth"], base
        assert status == 0
        assert "http(s)" not in payload["error"]
