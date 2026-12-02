"""The tray's status probe screens its configured base before `urlopen`.

`desktop/tray.py::Supervisor._probe_once` is the body of the tray's poll
loop. It builds both of its probe URLs from `DASHBOARD_URL`, which is
`CLAWMETRY_TRAY_URL` verbatim when that variable is set, so the SCHEME of
each probe is operator configuration rather than a literal -- and
`urllib.request.urlopen` opens `file://` and `ftp://` as well as HTTP.

This is the tray's half of the read that `tests/test_desktop_config_url_scheme_guard.py`
made for the shell's other four configured-base `urlopen` sites
(`onboarding.stored_credentials_state`, `onboarding._fallback_mint_trial`,
`onboarding._post_email_otp`, `app._post_open_ping`), which was in turn
preceded by #6741 (`routes/`), #6743 (`clawmetry/cli.py`), #6744 (adapter
Ollama hosts), #6747 (`dashboard.py`) and #6822 (the local-intake hooks).

What is and is NOT at stake here, stated precisely, because the two differ
from the sites above. A non-HTTP response carries no `.status`, so
`200 <= r.status < 300` raises `TypeError` into the `except Exception`
beside it: a `file://` base could never make this probe answer "running",
unlike `onboarding.stored_credentials_state`, where the missing `.status`
WAS the whole bug. What the guard removes is the open itself -- on a
`POLL_INTERVAL_SECS` loop, a configured `ftp://host/` made the status check
connect to that host every few seconds for the life of the tray, and a
`file:///...` one opened that path on the same cadence.

Written against `_probe_once` rather than against the predicate, for the
reason `tests/test_webhook_scheme_guard.py` gives: the gap was never that
the predicate was wrong, it was that nothing invoked it. A test that only
exercised `_is_http_url` would still pass on the day someone drops the call.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
# desktop/ isn't shipped by setup.py and app.py imports `onboarding` as a
# top-level module, so the shell directory has to be importable directly
# too -- same two-path insert tests/test_desktop_config_url_scheme_guard.py
# makes.
if str(REPO_ROOT / "desktop") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "desktop"))

import desktop.onboarding as onboarding  # noqa: E402
import desktop.tray as tray  # noqa: E402

# Schemes urlopen will happily open.
BAD_SCHEME_BASES = [
    "file:///etc/passwd",
    "file://localhost/etc/passwd",
    "ftp://example.invalid",
    "ftps://example.invalid",
    "gopher://example.invalid",
]

# Not a usable HTTP receiver either: whitespace-only, and an http URL that
# parses but names no host.
NON_RECEIVER_BASES = [
    "",
    "   ",
    "http:///no-host",
]

GOOD_BASES = [
    "http://localhost:8900",
    "http://127.0.0.1:8900",
    "https://dash.example.com",
]


class _Supervisor(tray.Supervisor):
    """A Supervisor with no child process, so `_probe_once`'s fallback is
    deterministic: `self.proc` is None, so a refused probe reports
    "stopped"."""

    def __init__(self) -> None:  # noqa: D107 - deliberately skips the base
        self.proc = None
        self.status = "stopped"


@pytest.fixture()
def no_urlopen(monkeypatch):
    """Make any `urlopen` from the tray a hard failure.

    The assertion is that the guard runs BEFORE the request is built, so
    reaching `urlopen` at all with a bad base is the bug under test.
    """
    calls = []

    def _boom(*a, **kw):
        calls.append((a, kw))
        raise AssertionError(f"urlopen reached with {a!r}")

    monkeypatch.setattr(tray.urllib.request, "urlopen", _boom)
    return calls


@pytest.mark.parametrize("base", BAD_SCHEME_BASES + NON_RECEIVER_BASES)
def test_probe_refuses_non_http_base_without_calling_urlopen(
    base, monkeypatch, no_urlopen
):
    monkeypatch.setattr(tray, "DASHBOARD_URL", base)
    sup = _Supervisor()
    # No child process, so the documented fallback is "stopped".
    assert sup._probe_once() == "stopped"
    assert no_urlopen == [], f"urlopen was called for {base!r}"


@pytest.mark.parametrize("base", BAD_SCHEME_BASES + NON_RECEIVER_BASES)
def test_probe_refusal_still_reports_a_live_child_as_starting(base, monkeypatch, no_urlopen):
    """A refused probe must not mask a child that IS running.

    The fallback reads process liveness, which is independent of the base,
    so a bad base degrades the probe to that signal rather than to
    "stopped".
    """
    monkeypatch.setattr(tray, "DASHBOARD_URL", base)
    sup = _Supervisor()

    class _Live:
        def poll(self):
            return None

    sup.proc = _Live()
    assert sup._probe_once() == "starting"
    assert no_urlopen == []


@pytest.mark.parametrize("base", GOOD_BASES)
def test_probe_still_reaches_http_base_at_the_unchanged_url(base, monkeypatch):
    """The guard must not change where a good base is probed."""
    seen = []

    class _Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def _fake(url, timeout=None, **kw):
        seen.append(url)
        return _Resp()

    monkeypatch.setattr(tray, "DASHBOARD_URL", base)
    monkeypatch.setattr(tray.urllib.request, "urlopen", _fake)

    sup = _Supervisor()
    assert sup._probe_once() == "running"
    assert seen == [base + "/api/version"]


@pytest.mark.parametrize("base", GOOD_BASES)
def test_probe_falls_back_to_the_bare_base_on_a_bad_version_status(base, monkeypatch):
    """The second probe is still reached, and still probes the bare base."""
    seen = []

    class _Resp:
        def __init__(self, status):
            self.status = status

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def _fake(url, timeout=None, **kw):
        seen.append(url)
        # /api/version answers 404 (an older build); the bare base answers.
        return _Resp(404 if url.endswith("/api/version") else 302)

    monkeypatch.setattr(tray, "DASHBOARD_URL", base)
    monkeypatch.setattr(tray.urllib.request, "urlopen", _fake)

    sup = _Supervisor()
    assert sup._probe_once() == "running"
    assert seen == [base + "/api/version", base]


def test_tray_predicate_is_the_shell_predicate():
    """`tray._is_http_url` delegates rather than carrying a third copy.

    `onboarding.py` documents the shell's one deliberate repeat of
    `clawmetry.url_guard.is_http_url`. A second repeat here would be a
    third copy to keep in step, so this asserts delegation directly --
    verdict-for-verdict agreement would also pass on a divergent copy that
    happened to agree on this corpus.
    """
    for base in BAD_SCHEME_BASES + NON_RECEIVER_BASES + GOOD_BASES:
        assert tray._is_http_url(base) == onboarding._is_http_url(base), base

    sentinel = object()
    calls = []

    def _spy(url):
        calls.append(url)
        return sentinel

    orig = onboarding._is_http_url
    onboarding._is_http_url = _spy
    try:
        assert tray._is_http_url("http://example.com") is sentinel
    finally:
        onboarding._is_http_url = orig
    assert calls == ["http://example.com"]


def test_tray_predicate_never_raises():
    """Same contract the shell's copy carries: anything in, a bool out."""
    for odd in [None, 0, 3.5, b"http://x", object(), ["http://x"], "http://[oops"]:
        assert tray._is_http_url(odd) in (True, False)
