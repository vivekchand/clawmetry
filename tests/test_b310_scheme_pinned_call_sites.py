"""The two `urlopen` sites whose scheme is pinned AT the call site.

Both were declared reviewed B310 true-negatives rather than wrapped in a
`clawmetry/url_guard.py` check, because at each one the scheme urlopen sees
cannot be operator configuration in the first place. That claim is only as
durable as the code that makes it, so this file pins it:

* `clawmetry/cursor_connector.py::_get` reads `API_BASE`, which IS
  configuration (`CLAWMETRY_CURSOR_API_BASE`) -- but it screens it against
  `_ALLOWED_API_SCHEME` ("https") AND `_ALLOWED_API_HOST`
  ("api.cursor.com") and returns `None` without building a request when
  either does not match. A future edit that drops or loosens that screen
  turns a comment-only declaration into a real `file://` / `ftp://` open
  that carries the caller's `Authorization: Bearer <cursor key>` header, so
  the screen is asserted here, not just read once in review.

* `clawmetry/doctor.py::run_doctor` builds its heartbeat URL from literal
  `"https://..."` format strings, and reduces the configured endpoint to
  `urlparse().hostname` / an int port before interpolating. No configured
  scheme survives that, whatever `clawmetry.endpoints.ingest_url()` returns.

Written against the functions rather than against the predicates, for the
reason `tests/test_webhook_scheme_guard.py` gives: the failure mode worth
catching is nothing CALLING the check, which a test of the check alone
would still pass on.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import clawmetry.cursor_connector as cursor_connector  # noqa: E402
import clawmetry.doctor as doctor  # noqa: E402

# Schemes urlopen will happily open, plus hosts that are not the one allowed.
REFUSED_BASES = [
    "file:///etc/passwd",
    "file://localhost/etc/passwd",
    "ftp://api.cursor.com",
    "ftps://api.cursor.com",
    "gopher://api.cursor.com",
    "http://api.cursor.com",            # right host, wrong scheme
    "https://api.cursor.com.evil.test",  # suffix, not the host
    "https://api.cursor.com@evil.test",  # userinfo trick
    "https://evil.test",
    "https:///no-host",
    "",
    "   ",
]


@pytest.fixture()
def urlopen_calls(monkeypatch):
    """Record every `urlopen` the connector reaches, and return the list.

    The claim under test is that the screen runs BEFORE the request is
    built, so reaching the transport at all is the failure. This RECORDS
    rather than raises on purpose: `_get` ends in a bare
    `except Exception: return None`, which swallows a sentinel exception and
    would let these cases pass with the screen deleted. Verified by
    replacing the screen's condition with `if False:` -- the recording form
    fails every parametrised case, the raising form failed only two.
    """
    import urllib.request

    calls: list = []

    def _record(req, timeout=None, context=None):
        calls.append(getattr(req, "full_url", req))
        raise AssertionError("urlopen was reached for a refused API_BASE")

    monkeypatch.setattr(urllib.request, "urlopen", _record)
    return calls


@pytest.mark.parametrize("base", REFUSED_BASES)
def test_cursor_get_refuses_base_before_opening_it(base, monkeypatch, urlopen_calls):
    monkeypatch.setattr(cursor_connector, "API_BASE", base)
    assert cursor_connector._get("/v1/me", "sk-test") is None
    assert urlopen_calls == [], "the screen did not run before the request"


def test_cursor_get_allows_the_one_pinned_base(monkeypatch):
    """The screen must still let the real endpoint through, or it is a
    different bug: a guard that refuses everything reads as 'no data'."""
    import urllib.request

    seen = {}

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"ok": true}'

    def _capture(req, timeout=None):
        seen["url"] = req.full_url
        return _Resp()

    monkeypatch.setattr(cursor_connector, "API_BASE", "https://api.cursor.com")
    monkeypatch.setattr(urllib.request, "urlopen", _capture)
    assert cursor_connector._get("/v1/me", "sk-test") == {"ok": True}
    assert seen["url"] == "https://api.cursor.com/v1/me"


def test_cursor_screen_constants_are_the_pinned_pair():
    """The declaration names these two values; a change to either is a
    change to what the declaration covers."""
    assert cursor_connector._ALLOWED_API_SCHEME == "https"
    assert cursor_connector._ALLOWED_API_HOST == "api.cursor.com"


@pytest.mark.parametrize(
    "endpoint",
    [
        "file:///etc/passwd",
        "ftp://ingest.example.invalid",
        "http://ingest.example.invalid",
        "https://ingest.example.invalid",
        "https://ingest.example.invalid:8443",
        "ingest.example.invalid",
    ],
)
def test_doctor_heartbeat_url_is_always_https(endpoint, monkeypatch):
    """Whatever the configured endpoint is, the URL doctor hands urlopen
    carries the literal https scheme."""
    import clawmetry.endpoints as endpoints

    monkeypatch.setattr(endpoints, "ingest_url", lambda: endpoint)

    urls = []

    def _capture(req, timeout=None):  # the transport is never really used
        urls.append(req.full_url)
        raise AssertionError("captured")

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", _capture)
    doctor.run_doctor(out=lambda *a, **k: None)

    # The TLS leg may refuse first and skip the POST; when the POST is
    # reached at all, its URL is https and nothing else.
    for url in urls:
        assert url.startswith("https://"), url
        assert url.endswith("/ingest/heartbeat"), url


def test_doctor_heartbeat_post_is_actually_reached_for_a_file_endpoint(monkeypatch):
    """The parametrised test above tolerates the TLS leg refusing first,
    which would let it pass while asserting nothing. This one pins the case
    that matters and is NOT vacuous: a `file://` endpoint resolves to no
    hostname, so `run_doctor` falls back to `INGEST_HOST_DEFAULT`, the TLS
    leg passes, and the POST is built -- as https, against the default host,
    with the configured `file://` scheme nowhere in it.
    """
    import urllib.request

    import clawmetry.endpoints as endpoints

    monkeypatch.setattr(endpoints, "ingest_url", lambda: "file:///etc/passwd")

    urls = []

    def _capture(req, timeout=None):
        urls.append(req.full_url)
        raise AssertionError("captured")

    monkeypatch.setattr(urllib.request, "urlopen", _capture)
    doctor.run_doctor(out=lambda *a, **k: None)

    assert urls == [
        "https://{0}/ingest/heartbeat".format(doctor.INGEST_HOST_DEFAULT)
    ]
