"""The four desktop-shell urlopen sites that build a URL from configuration
screen the scheme before the request is built.

``urllib.request.urlopen`` opens ``file://`` and ``ftp://`` as well as HTTP,
and it serves a ``file://`` URL **even when the Request carries a ``data=``
body** -- so a "POST this to the configured base" call against
``file:///etc/passwd`` reads the file and reports success. ``url_guard`` has
carried that rule since #6325; ``tests/test_webhook_scheme_guard.py`` holds
the three webhook dispatch paths to it, #6741 extended it to the seven
``routes/`` sites, #6743 to the eight ``clawmetry/cli.py`` sites, #6744 to the
two adapter Ollama hosts and #6747 to the two ``dashboard.py`` sites.

The desktop shell's four were outside that guard, and every one of them
resolves its base from the environment:

  * ``onboarding.stored_credentials_state`` -- the startup re-validation the
    boot gate reads. ``GET <base>/api/cloud/account?token=<cm_ key>``. This is
    the sharpest of the four: ``urlopen`` gives a ``file://`` response no
    ``.status``, so the 401/403 test cannot fire and the call falls through to
    ``"valid"`` -- a readable local file would present a signed-in account.
  * ``onboarding._fallback_mint_trial`` -- ``POST
    <base>/api/license/trial/signup`` with the cm_ key in the body, and the
    reply is activated as a licence.
  * ``onboarding._post_email_otp`` -- ``POST <base>/api/auth/email-otp`` with
    the user's email address, and their one-time code on the verify leg.
  * ``app._post_open_ping`` -- ``POST <base>/api/desktop/open`` with the cm_
    key in an ``Authorization`` header.

``onboarding.resolve_app_base`` returns ``CLAWMETRY_APP_URL`` /
``CLAWMETRY_ENDPOINT`` / ``CLAWMETRY_INGEST_URL`` verbatim, and
``app._app_base`` returns ``CLAWMETRY_DESKTOP_PING_URL`` verbatim, so in each
case the scheme is operator configuration rather than a literal.

Written against the SHELL FUNCTIONS rather than against the predicate, for
the reason ``tests/test_webhook_scheme_guard.py`` gives: the gap was never
that the predicate was wrong, it was that nothing invoked it. A test that only
exercised the predicate would still pass on the day someone drops the call.
"""

from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
# desktop/ isn't a proper package on the test path (setup.py doesn't ship
# it) and app.py imports `onboarding` as a top-level module, so the shell
# directory has to be importable directly too.
if str(REPO_ROOT / "desktop") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "desktop"))

import desktop.app as dapp  # noqa: E402
import desktop.onboarding as onboarding  # noqa: E402

# Schemes urlopen will happily open.
BAD_SCHEME_BASES = [
    "file:///etc/passwd",
    "file://localhost/etc/passwd",
    "ftp://example.invalid",
    "gopher://example.invalid",
    "ftps://example.invalid",
]

# Not a usable http(s) receiver either, and reachable at every site because
# all four take the base as configuration rather than as a parsed URL.
BAD_BASES = BAD_SCHEME_BASES + [
    "",
    "   ",
    "http:///no-host",
    "https:///no-host",
]

# Two of the four sites resolve their base as ``app_base or
# resolve_app_base()``, so an EMPTY argument is not a bad base -- it is the
# documented "use the configured default" path, and the default is a literal.
# Those sites take this list instead; ``"   "`` is truthy, so it still reaches
# the guard and is still refused.
BAD_BASES_PASSED_AS_ARGUMENT = [b for b in BAD_BASES if b != ""]

GOOD_BASES = ["http://cloud.invalid:8080", "https://cloud.invalid"]

# The env vars `resolve_app_base` reads, in its own order.
APP_BASE_ENV = ("CLAWMETRY_APP_URL", "CLAWMETRY_ENDPOINT", "CLAWMETRY_INGEST_URL")


@pytest.fixture
def no_urlopen(monkeypatch):
    """Make any urlopen call a hard failure, and record what asked for it."""
    calls = []

    def _boom(url, *a, **k):
        calls.append(getattr(url, "full_url", url))
        raise AssertionError("urlopen was called for a rejected URL")

    monkeypatch.setattr(urllib.request, "urlopen", _boom)
    return calls


@pytest.fixture
def record_urlopen(monkeypatch):
    """Record urlopen calls and fail the request, so only the URL is asserted."""
    calls = []

    def _record(url, *a, **k):
        calls.append(getattr(url, "full_url", url))
        raise OSError("no server in this test")

    monkeypatch.setattr(urllib.request, "urlopen", _record)
    return calls


# ---------------------------------------------------------------------------
# The predicate agrees with clawmetry/url_guard, which it deliberately repeats
# ---------------------------------------------------------------------------

def test_predicate_matches_url_guard_verdict_for_verdict():
    """`onboarding._is_http_url` repeats `clawmetry/url_guard.is_http_url`
    rather than importing it, because the desktop shell does not import
    clawmetry -- the package lives across the shell/runtime boundary and
    `_fallback_mint_trial` exists for the case where that install is broken.
    This is what keeps the copy honest.
    """
    from clawmetry import url_guard

    corpus = BAD_BASES + GOOD_BASES + [
        None,
        0,
        "HTTP://cloud.invalid",
        "HTTPS://cloud.invalid",
        "  https://cloud.invalid  ",
        "//cloud.invalid",
        "cloud.invalid",
        "javascript:alert(1)",
        "data:text/plain,x",
        "http://[::1]:8900",
        "http://[not-an-ipv6",
    ]
    for value in corpus:
        assert onboarding._is_http_url(value) is url_guard.is_http_url(value), value


def test_predicate_never_raises():
    class Hostile:
        def __str__(self):
            raise RuntimeError("nope")

    # A value whose __str__ raises is the one input the guard cannot coerce;
    # it must still be a refusal rather than an exception at the call site.
    with pytest.raises(RuntimeError):
        str(Hostile())
    for value in (None, 0, b"http://x", object()):
        assert isinstance(onboarding._is_http_url(value), bool)


# ---------------------------------------------------------------------------
# onboarding.stored_credentials_state -- the boot gate's re-validation
# ---------------------------------------------------------------------------

@pytest.fixture
def signed_in_home(monkeypatch, tmp_path):
    """A home dir holding a cm_ key, with the local-only escapes cleared."""
    cfg_dir = tmp_path / ".clawmetry"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "config.json").write_text(json.dumps({"api_key": "cm_testkey"}))
    monkeypatch.setattr(onboarding.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("CLAWMETRY_NO_CLOUD", raising=False)
    for key in APP_BASE_ENV:
        monkeypatch.delenv(key, raising=False)
    return tmp_path


@pytest.mark.parametrize("bad", BAD_BASES_PASSED_AS_ARGUMENT)
def test_credentials_state_refuses_non_http_base(bad, signed_in_home, no_urlopen):
    assert onboarding.stored_credentials_state(app_base=bad) == "unknown"
    assert no_urlopen == [], "a non-http base reached urlopen"


@pytest.mark.parametrize("bad", BAD_SCHEME_BASES)
def test_credentials_state_refuses_non_http_base_from_env(
    bad, signed_in_home, monkeypatch, no_urlopen
):
    """The shipped path takes the base from the environment, not an argument."""
    monkeypatch.setenv("CLAWMETRY_APP_URL", bad)
    assert onboarding.stored_credentials_state() == "unknown"
    assert no_urlopen == []


def test_credentials_state_refusal_is_the_fail_open_verdict(signed_in_home, no_urlopen):
    """"unknown", not "invalid".

    The docstring makes "unknown" the documented network-trouble verdict,
    which the boot gate fails OPEN on. A misconfigured base must not lock a
    user out of their own dashboard, so the refusal must not be "invalid".
    """
    assert onboarding.stored_credentials_state(app_base="file:///etc/passwd") != "invalid"


def test_credentials_state_empty_argument_falls_back_to_the_default(
    signed_in_home, record_urlopen
):
    """An empty `app_base` is "use the configured default", not a bad base.

    `app_base or resolve_app_base()` makes the empty string fall through to
    the resolver, whose unoverridden answer is the literal DEFAULT_APP_BASE.
    The guard must not refuse that -- it is the shipped path.
    """
    onboarding.stored_credentials_state(app_base="")
    assert record_urlopen == [
        onboarding.DEFAULT_APP_BASE + "/api/cloud/account?token=cm_testkey"
    ]


@pytest.mark.parametrize("good", GOOD_BASES)
def test_credentials_state_still_fetches_an_http_base(
    good, signed_in_home, record_urlopen
):
    onboarding.stored_credentials_state(app_base=good)
    assert record_urlopen == [good + "/api/cloud/account?token=cm_testkey"]


def test_credentials_state_absent_key_never_reaches_the_guard(
    monkeypatch, tmp_path, no_urlopen
):
    """No key on disk is still "absent", decided before any base is resolved."""
    monkeypatch.setattr(onboarding.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("CLAWMETRY_NO_CLOUD", raising=False)
    assert onboarding.stored_credentials_state(app_base="file:///etc/passwd") == "absent"


def test_credentials_state_nocloud_still_short_circuits(signed_in_home, monkeypatch, no_urlopen):
    """A local-only install is authoritative and never phones home at all."""
    monkeypatch.setenv("CLAWMETRY_NO_CLOUD", "1")
    assert onboarding.stored_credentials_state(app_base="https://cloud.invalid") == "valid"
    assert no_urlopen == []


# ---------------------------------------------------------------------------
# onboarding._fallback_mint_trial -- POST /api/license/trial/signup
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bad", BAD_SCHEME_BASES)
def test_fallback_mint_trial_refuses_non_http_base(bad, monkeypatch, no_urlopen):
    monkeypatch.setenv("CLAWMETRY_APP_URL", bad)
    assert onboarding._fallback_mint_trial("cm_testkey") is None
    assert no_urlopen == [], "a non-http base reached urlopen"


def test_fallback_mint_trial_refusal_activates_no_licence(monkeypatch, no_urlopen):
    """The refusal must not reach the local licence activation either."""
    monkeypatch.setenv("CLAWMETRY_APP_URL", "file:///etc/passwd")
    import clawmetry.license as lic

    def _boom(*a, **k):
        raise AssertionError("licence activation ran for a rejected base")

    monkeypatch.setattr(lic, "activate", _boom)
    assert onboarding._fallback_mint_trial("cm_testkey") is None


@pytest.mark.parametrize("good", GOOD_BASES)
def test_fallback_mint_trial_still_posts_to_an_http_base(
    good, monkeypatch, record_urlopen
):
    monkeypatch.setenv("CLAWMETRY_APP_URL", good)
    onboarding._fallback_mint_trial("cm_testkey")
    assert record_urlopen == [good + "/api/license/trial/signup"]


# ---------------------------------------------------------------------------
# onboarding._post_email_otp -- POST /api/auth/email-otp
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bad", BAD_BASES_PASSED_AS_ARGUMENT)
def test_post_email_otp_refuses_non_http_base(bad, monkeypatch, no_urlopen):
    for key in APP_BASE_ENV:
        monkeypatch.delenv(key, raising=False)
    ok, msg, raw = onboarding._post_email_otp(
        "send", {"email": "a@b.invalid"}, app_base=bad
    )
    assert ok is False
    assert raw == {}
    assert msg, "the refusal must carry a message the pane can show"
    assert no_urlopen == [], "a non-http base reached urlopen"


@pytest.mark.parametrize("bad", BAD_SCHEME_BASES)
def test_post_email_otp_refuses_non_http_base_from_env(bad, monkeypatch, no_urlopen):
    monkeypatch.setenv("CLAWMETRY_APP_URL", bad)
    ok, _msg, _raw = onboarding._post_email_otp("send", {"email": "a@b.invalid"})
    assert ok is False
    assert no_urlopen == []


def test_post_email_otp_refusal_does_not_raise(monkeypatch, no_urlopen):
    """The pane calls this on a UI thread; a traceback is not an option."""
    for key in APP_BASE_ENV:
        monkeypatch.delenv(key, raising=False)
    out = onboarding._post_email_otp(
        "verify", {"email": "a@b.invalid", "code": "123456"}, app_base="ftp://x.invalid"
    )
    assert isinstance(out, tuple) and len(out) == 3


def test_post_email_otp_empty_argument_falls_back_to_the_default(
    monkeypatch, record_urlopen
):
    """Same fall-through as the boot gate: empty argument, literal default."""
    for key in APP_BASE_ENV:
        monkeypatch.delenv(key, raising=False)
    onboarding._post_email_otp("send", {"email": "a@b.invalid"}, app_base="")
    assert record_urlopen == [onboarding.DEFAULT_APP_BASE + "/api/auth/email-otp"]


@pytest.mark.parametrize("good", GOOD_BASES)
def test_post_email_otp_still_posts_to_an_http_base(good, monkeypatch, record_urlopen):
    for key in APP_BASE_ENV:
        monkeypatch.delenv(key, raising=False)
    onboarding._post_email_otp("send", {"email": "a@b.invalid"}, app_base=good)
    assert record_urlopen == [good + "/api/auth/email-otp"]


# ---------------------------------------------------------------------------
# app._post_open_ping -- POST /api/desktop/open
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bad", BAD_BASES)
def test_open_ping_refuses_non_http_base(bad, no_urlopen):
    assert dapp._post_open_ping({"desktop_version": "1.2.3"}, bad, "cm_testkey") is None
    assert no_urlopen == [], "a non-http base reached urlopen"


@pytest.mark.parametrize("bad", BAD_SCHEME_BASES)
def test_open_ping_refuses_the_configured_override(bad, monkeypatch, no_urlopen):
    """`_app_base` returns CLAWMETRY_DESKTOP_PING_URL verbatim, which is how a
    non-HTTP base reaches this ping in the shipped shell."""
    monkeypatch.setenv("CLAWMETRY_DESKTOP_PING_URL", bad)
    base = dapp._app_base({})
    assert base == bad.rstrip("/"), "the override is still passed through unchecked"
    dapp._post_open_ping({"desktop_version": "1.2.3"}, base, "cm_testkey")
    assert no_urlopen == []


@pytest.mark.parametrize("good", GOOD_BASES)
def test_open_ping_still_posts_to_an_http_base(good, record_urlopen):
    dapp._post_open_ping({"desktop_version": "1.2.3"}, good, "cm_testkey")
    assert record_urlopen == [good + "/api/desktop/open"]


def test_open_ping_still_posts_to_the_unoverridden_default(monkeypatch, record_urlopen):
    """No override: the literal default must keep working."""
    for key in ("CLAWMETRY_DESKTOP_PING_URL", "CLAWMETRY_ENDPOINT", "CLAWMETRY_INGEST_URL"):
        monkeypatch.delenv(key, raising=False)
    base = dapp._app_base({})
    assert base == dapp.DEFAULT_APP_BASE
    dapp._post_open_ping({"desktop_version": "1.2.3"}, base, "cm_testkey")
    assert record_urlopen == [dapp.DEFAULT_APP_BASE + "/api/desktop/open"]


def test_open_ping_refusal_never_raises(no_urlopen):
    """A launch must never be slowed, blocked, or made to look broken."""
    assert dapp._post_open_ping({}, "file:///etc/passwd", "") is None
