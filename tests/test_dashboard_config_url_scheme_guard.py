"""Every ``dashboard.py`` urlopen whose URL comes from configuration screens it.

``urllib.request.urlopen`` opens ``file://`` and ``ftp://`` as well as HTTP,
and it serves a ``file://`` URL even when the ``Request`` carries a ``data=``
body. ``clawmetry/url_guard.py`` has carried that rule since #6325;
``tests/test_webhook_scheme_guard.py`` holds the three webhook dispatch paths
to it, ``tests/test_routes_config_url_scheme_guard.py`` the seven ``routes/``
sites (#6741), ``tests/test_cli_config_url_scheme_guard.py`` the eight
``clawmetry/cli.py`` sites (#6743) and
``tests/test_adapter_ollama_host_scheme_guard.py`` the two adapter sites
(#6744).

``dashboard.py`` has nine ``urlopen`` sites. **Seven are left alone**, because
their scheme is a literal in the source and nothing configurable can move it:

  * ``_send_telegram_alert`` and the ``getMe`` probe in the channel summary --
    both prefix the literal ``https://api.telegram.org/bot``; only the bot
    token is interpolated, and it lands in the path.
  * ``get_public_ip`` -- the literal ``https://api.ipify.org``.
  * the gateway discovery scan's HTTP fallback -- ``f"http://127.0.0.1:{port}"``,
    a literal scheme and a literal loopback host; ``port`` is an int.
  * the Ollama liveness ping -- the literal
    ``http://localhost:11434/api/version``.
  * ``_send_webhook_alert`` -- already screened, since #6325.

The **other two** resolve their base through ``clawmetry.endpoints.app_url()``
or ``clawmetry.license._cloud_base()``, which read ``CLAWMETRY_APP_BASE`` /
``CLAWMETRY_ENDPOINT`` / ``CLAWMETRY_INGEST_URL`` /
``CLAWMETRY_LICENSE_SERVER`` or the ``endpoint`` key in
``~/.clawmetry/config.json``:

  * ``_account_email_for_token`` -- ``GET /api/cloud/account``, via
    ``endpoints.app_url()``. The same lookup as ``cli._resolve_account_email``,
    which #6743 screened; this copy was not.
  * ``_activate_trial_for_key`` -- ``POST /api/license/trial/signup``, via
    ``license._cloud_base()``. The same call as
    ``cli._activate_signup_trial``, which #6743 screened; this copy was not.

Repointing those resolvers is how a self-hosted deployment works, so the
scheme they return is configuration, not a constant, and nothing checked it
before the request was built.

Written against the CALL SITES rather than against ``is_http_url``, for the
reason ``tests/test_webhook_scheme_guard.py`` gives: the gap was never that
the predicate was wrong, it was that nothing invoked it. A test that only
exercised the predicate would still pass on the day someone drops the call.
Each case therefore makes ``urlopen`` itself a hard failure, so a dropped
guard fails here rather than reaching the network.

Both of these helpers are best-effort by contract and sit under a blanket
``except Exception``, which swallows a failure and returns the very value the
guard is supposed to produce -- so asserting the return value alone would pass
with no guard at all. Every case also asserts that ``urlopen`` was never
reached, and ``test_good_base_still_reaches_urlopen`` is the control that
keeps these from passing by refusing everything.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

import dashboard as _d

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
BAD_BASES = [u for u in BAD_URLS if u]

TOKEN = "cm_" + "a" * 20


@pytest.fixture
def no_urlopen(monkeypatch):
    """Record every urlopen call, and refuse to perform one."""
    calls = []

    def _boom(req, *a, **k):
        calls.append(getattr(req, "full_url", req))
        raise AssertionError("urlopen was called for a rejected URL")

    monkeypatch.setattr(urllib.request, "urlopen", _boom)
    return calls


@pytest.fixture
def clean_account_cache(monkeypatch, tmp_path):
    """Defeat the two short-circuits in front of the account lookup.

    ``_account_email_for_token`` answers from ``_ACCOUNT_EMAIL_CACHE`` and
    from ``~/.clawmetry/config.json`` before it ever reaches the network, so
    without this the request path is never entered and the test would pass
    whatever the guard does.
    """
    monkeypatch.setattr(
        _d, "_ACCOUNT_EMAIL_CACHE", {"token": "", "email": "", "fail_at": 0.0}
    )
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))


def _repoint_app_url(monkeypatch, base):
    """Point `endpoints.app_url()` at `base`, as configuration would."""
    from clawmetry import endpoints as _ep

    monkeypatch.setattr(_ep, "app_url", lambda: base)


# --------------------------------------------------------------------------
# _account_email_for_token -- endpoints.app_url()
# --------------------------------------------------------------------------
@pytest.mark.parametrize("bad", BAD_URLS)
def test_account_email_refuses_non_http(bad, monkeypatch, no_urlopen, clean_account_cache):
    _repoint_app_url(monkeypatch, bad)
    assert _d._account_email_for_token(TOKEN) == ""
    assert no_urlopen == []


# --------------------------------------------------------------------------
# _activate_trial_for_key -- license._cloud_base()
# --------------------------------------------------------------------------
@pytest.mark.parametrize("bad", BAD_BASES)
def test_activate_trial_refuses_non_http(bad, monkeypatch, no_urlopen):
    monkeypatch.setenv("CLAWMETRY_LICENSE_SERVER", bad)
    assert _d._activate_trial_for_key(TOKEN) == "unavailable"
    assert no_urlopen == []


# --------------------------------------------------------------------------
# Control: the guards must not refuse a legitimate configured base.
#
# Without this, both cases above would still pass if a guard rejected
# everything -- including the https:// endpoint a real install uses.
# --------------------------------------------------------------------------
def test_good_base_still_reaches_urlopen(monkeypatch, clean_account_cache):
    reached = []

    class _Resp:
        def read(self):
            return b'{"email": "person@example.com"}'

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def _record(req, *a, **k):
        reached.append(getattr(req, "full_url", req))
        return _Resp()

    monkeypatch.setattr(urllib.request, "urlopen", _record)
    _repoint_app_url(monkeypatch, "https://app.example.com")

    assert _d._account_email_for_token(TOKEN) == "person@example.com"
    assert reached == ["https://app.example.com/api/cloud/account?token=" + TOKEN]


def test_good_trial_base_still_reaches_urlopen(monkeypatch):
    reached = []

    def _record(req, *a, **k):
        reached.append(getattr(req, "full_url", req))
        raise urllib.error.URLError("no listener")

    monkeypatch.setattr(urllib.request, "urlopen", _record)
    monkeypatch.setenv("CLAWMETRY_LICENSE_SERVER", "https://licence.example.com")

    assert _d._activate_trial_for_key(TOKEN) == "unavailable"
    assert reached == ["https://licence.example.com/api/license/trial/signup"]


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
        monkeypatch.setenv("CLAWMETRY_LICENSE_SERVER", base)
        assert _d._activate_trial_for_key(TOKEN) == "unavailable"
        assert reached == [base + "/api/license/trial/signup"], base
