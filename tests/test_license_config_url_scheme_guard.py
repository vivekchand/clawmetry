"""Every ``clawmetry/license.py`` urlopen whose URL comes from configuration screens it.

``urllib.request.urlopen`` opens ``file://`` and ``ftp://`` as well as HTTP, and
it serves a ``file://`` URL **even when the ``Request`` carries a ``data=``
body**. ``clawmetry/url_guard.py`` has carried that rule since #6325;
``tests/test_webhook_scheme_guard.py`` holds the three webhook dispatch paths to
it, and the per-area legs beside it hold ``routes/`` (#6741),
``clawmetry/cli.py`` (#6743), ``clawmetry/adapters/`` (#6744), ``dashboard.py``
(#6747) and ``desktop/`` (#6773).

``clawmetry/license.py`` has three ``urlopen`` sites, and every one of them
builds its URL from ``_cloud_base()``:

  * ``_download_and_install_pro`` -- ``POST <base>/api/license/activate``,
    carrying the raw signed license token in the body, and then
    ``<base> + <download_url from the reply>`` for the wheel.
  * ``auto_provision_pro`` -- ``GET <base>/api/license/entitlement``, carrying
    the account's ``cm_`` key in an ``X-Api-Key`` header.
  * ``_download_wheel`` -- the wheel fetch itself. This one is NOT part of the
    gap: it carries its own, stricter rule (see the last test below).

``_cloud_base()`` returns ``CLAWMETRY_LICENSE_SERVER`` verbatim when set, else
``clawmetry.endpoints.ingest_url()`` (``CLAWMETRY_INGEST_URL``), else a literal
default. Repointing it is how a self-hosted or air-gapped license server works,
so the scheme it returns is configuration, not a constant.

Written against the CALL SITES rather than against ``is_http_url``, for the
reason ``tests/test_webhook_scheme_guard.py`` gives: the gap was never that the
predicate was wrong, it was that nothing invoked it. A test that only exercised
the predicate would still pass on the day someone drops the call. Each case
therefore replaces ``urlopen`` with a recorder that must NOT be reached, and
``test_good_base_still_reaches_urlopen`` is the control that keeps these from
passing by refusing everything.
"""

from __future__ import annotations

import urllib.request

import pytest

from clawmetry import license as _lic
from clawmetry import url_guard as _url_guard

# Schemes urlopen will happily open, plus the host-less case.
BAD_BASES = [
    "file:///etc/passwd",
    "ftp://example.invalid",
    "gopher://example.invalid",
    "http:///no-host",
]


class _Reached(Exception):
    """Raised by the recorder so a dropped guard cannot reach the network."""


@pytest.fixture
def urlopen_recorder(monkeypatch):
    """Replace ``urlopen`` with a recorder that raises when called.

    Both functions under test catch ``Exception`` broadly (their contract is
    "never raises"), so the assertion is on ``calls`` rather than on the
    exception escaping.
    """
    calls = []

    def _fake(req, *a, **kw):
        calls.append(getattr(req, "full_url", req))
        raise _Reached("urlopen reached")

    monkeypatch.setattr(urllib.request, "urlopen", _fake)
    return calls


@pytest.fixture(autouse=True)
def _not_offline(monkeypatch):
    """`_offline_mode()` short-circuits both functions before the base is read,
    so the guard would look like it fired when nothing had been screened."""
    monkeypatch.delenv("CLAWMETRY_OFFLINE", raising=False)


@pytest.fixture
def license_on_disk(tmp_path, monkeypatch):
    """`_download_and_install_pro` reads the raw token from disk and gives up
    before the POST when there is none -- which would mask the control."""
    p = tmp_path / "license.key"
    p.write_text("test-token-value", encoding="utf-8")
    monkeypatch.setattr(_lic, "LICENSE_PATH", str(p))
    return p


# --------------------------------------------------------------------------
# Site 1: _download_and_install_pro -- POST /api/license/activate
# --------------------------------------------------------------------------

@pytest.mark.parametrize("bad", BAD_BASES)
def test_activate_refuses_non_http_base(bad, monkeypatch, urlopen_recorder,
                                        license_on_disk):
    monkeypatch.setenv("CLAWMETRY_LICENSE_SERVER", bad)

    out = _lic._download_and_install_pro({})

    assert urlopen_recorder == [], f"urlopen was reached with base {bad!r}"
    assert "not an http:// or https:// URL" in out


# --------------------------------------------------------------------------
# Site 2: auto_provision_pro -- GET /api/license/entitlement
# --------------------------------------------------------------------------

@pytest.mark.parametrize("bad", BAD_BASES)
def test_entitlement_probe_refuses_non_http_base(bad, monkeypatch,
                                                 urlopen_recorder):
    monkeypatch.setenv("CLAWMETRY_LICENSE_SERVER", bad)

    installed, msg = _lic.auto_provision_pro("cm_testkey")

    assert urlopen_recorder == [], f"urlopen was reached with base {bad!r}"
    assert installed is False
    assert "not an http:// or https:// URL" in msg


def test_entitlement_refusal_never_claims_installed(monkeypatch,
                                                    urlopen_recorder):
    """The refusal must take the probe's own give-up path. `auto_provision_pro`
    must NEVER block `clawmetry connect`, so a misconfigured base returns
    ``(False, msg)`` -- not a raise, and not a truthy `installed`."""
    monkeypatch.setenv("CLAWMETRY_LICENSE_SERVER", "file:///etc/passwd")

    result = _lic.auto_provision_pro("cm_testkey")

    assert isinstance(result, tuple) and len(result) == 2
    assert result[0] is False


# --------------------------------------------------------------------------
# The control: a good base must still reach the network.
# --------------------------------------------------------------------------

@pytest.mark.parametrize("good", ["https://ingest.example.com",
                                  "http://127.0.0.1:8900"])
def test_good_base_still_reaches_urlopen(good, monkeypatch, urlopen_recorder,
                                         license_on_disk):
    """Without this, every test above would pass on a guard that refused
    everything."""
    monkeypatch.setenv("CLAWMETRY_LICENSE_SERVER", good)

    _lic._download_and_install_pro({})
    assert urlopen_recorder, f"activate POST did not reach urlopen for {good!r}"

    urlopen_recorder.clear()
    _lic.auto_provision_pro("cm_testkey")
    assert urlopen_recorder, f"entitlement probe did not reach urlopen for {good!r}"


# --------------------------------------------------------------------------
# The predicate wrapper.
# --------------------------------------------------------------------------

@pytest.mark.parametrize("url,expected", [
    ("https://ingest.example.com", True),
    ("http://127.0.0.1:8900", True),
    ("file:///etc/passwd", False),
    ("ftp://example.invalid", False),
    ("http:///no-host", False),
])
def test_is_http_base_agrees_with_url_guard(url, expected):
    assert _lic._is_http_base(url) is expected
    assert _url_guard.is_http_url(url) is expected


def test_is_http_base_fails_open_when_guard_unavailable(monkeypatch):
    """This module's contract is "never raises", and ``clawmetry activate`` must
    not be the thing a missing or broken guard breaks. An unavailable predicate
    restores the previous behaviour rather than refusing a working install.

    Exercised by making the predicate itself raise, which is the branch the
    ``except Exception`` in ``_is_http_base`` exists for -- an ImportError on a
    pure-stdlib module in this same package, and anything else going wrong
    inside it, both land there.
    """
    def _boom(_url):
        raise RuntimeError("simulated guard failure")

    monkeypatch.setattr(_url_guard, "is_http_url", _boom)
    assert _lic._is_http_base("file:///etc/passwd") is True


def test_refusal_is_the_only_new_outcome(monkeypatch, urlopen_recorder,
                                         license_on_disk):
    """With the guard unavailable, both sites behave exactly as before this
    change: the request is built and dispatched. This is what makes the change
    one-directional -- it can only ever refuse a base that was already
    unreachable."""
    monkeypatch.setattr(_url_guard, "is_http_url",
                        lambda _u: (_ for _ in ()).throw(RuntimeError("x")))
    monkeypatch.setenv("CLAWMETRY_LICENSE_SERVER", "https://ingest.example.com")

    _lic._download_and_install_pro({})
    assert urlopen_recorder


# --------------------------------------------------------------------------
# Site 3: _download_wheel keeps its own, STRICTER rule.
# --------------------------------------------------------------------------

@pytest.mark.parametrize("bad", [
    "file:///tmp/evil.whl",
    "ftp://example.invalid/evil.whl",
    # Stricter than url_guard: plaintext http:// to a REMOTE host is refused
    # here too, because the reply is installed as code.
    "http://example.invalid/evil.whl",
])
def test_download_wheel_refuses_non_https(bad, urlopen_recorder):
    assert _lic._download_wheel(bad) is None
    assert urlopen_recorder == [], f"wheel fetch reached urlopen for {bad!r}"


@pytest.mark.parametrize("ok", [
    "https://ingest.example.com/api/license/download",
    "http://127.0.0.1:8900/api/license/download",
])
def test_download_wheel_still_fetches_https_and_loopback(ok, urlopen_recorder):
    """The control for the stricter rule: HTTPS, and the explicit localhost
    test override, must still be fetched."""
    # The recorder raises, so the download still ends as None -- what is
    # asserted here is that it got as far as the network at all.
    assert _lic._download_wheel(ok) is None
    assert urlopen_recorder, f"wheel fetch did not reach urlopen for {ok!r}"
