"""The two assistant HTTP bases are screened before the request is built.

bandit's **B310** asks whether an ``urlopen`` could be handed a scheme it did
not expect. PR #6781 declared the sites whose scheme is a literal and said in
its own "Not in this batch" section that the rest "take the URL, or its base,
from a caller, a config value or an environment variable" and need "a
``url_guard`` scheme check of the kind #6741/#6743/#6747 added, or their own
read". This file is that read for the two assistant transports:

* ``clawmetry.assistant_relay._post`` -> ``<INGEST_URL>/ingest/assistant/exchange``.
  ``INGEST_URL`` is ``CLAWMETRY_ENDPOINT`` > ``CLAWMETRY_INGEST_URL`` > the
  ``"endpoint"`` key in ``~/.clawmetry/config.json`` > the managed-cloud
  literal. The daemon's own four callers of this same constant were screened by
  #6796 and #6826; this POST is the fifth and was left behind.
* ``clawmetry.assistant_managed._json_request`` -> ``<_base_url()><path>``.
  ``_base_url()`` is ``CLAWMETRY_BUILDER_BASE_URL``, else the
  ``DEFAULT_BUILDER_URL`` literal.

Why a body matters, and why this is not cosmetic: ``urlopen`` serves a
``file://`` URL **even when the Request carries a ``data=`` body**. So a
mistyped or hostile base does not fail -- it reads a local file and the caller
parses those bytes as the upstream reply, while the request itself carried a
credential (the node's ``X-Api-Key``; the Builder's ``cmak_`` bearer).

What the parsed bytes decide is the reason these two are guards rather than
``nosec`` declarations:

* ``_post``'s reply is a verdict, not just data. ``_relay_once`` reads
  ``reply['terminal']`` to decide whether a request is already finished, and
  feeds ``reply['controls']`` to ``_controls``, which can cancel a running job.
  An unscreened base means a local path's bytes can answer "is this done?".
* ``_json_request``'s reply is the Builder's capability advertisement and
  account balance (``status()`` reads ``managed_assistant`` and
  ``balance_cents`` out of it).

Each case asserts the refusal happens **before any socket is opened**, which is
the only property that makes the guard worth having, and that a correctly
configured ``http(s)`` base still takes the identical path.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from clawmetry.url_guard import ALLOWED_SCHEMES, is_http_url

# Schemes urlopen will actually act on, and which this guard must refuse.
# `file:` is the one that reads local state; `ftp:` opens a network
# connection to somewhere the operator did not mean.
REFUSED_BASES = [
    "file:///etc/passwd",
    "file://localhost/etc",
    "ftp://example.invalid",
    "ftps://example.invalid",
    "gopher://example.invalid",
    "",
    "   ",
    "not-a-url",
    "http:///no-host",
]


class _Recorder(BaseHTTPRequestHandler):
    """Records whether anything reached the wire, and echoes a valid reply."""

    def _respond(self):
        payload = json.dumps(self.server.reply).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler's spelling
        length = int(self.headers.get("Content-Length") or 0)
        self.server.received.append((self.path, dict(self.headers),
                                     self.rfile.read(length)))
        self._respond()

    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler's spelling
        self.server.received.append((self.path, dict(self.headers), b""))
        self._respond()

    def log_message(self, *a):  # keep the test output readable
        pass


@pytest.fixture
def server():
    srv = HTTPServer(("127.0.0.1", 0), _Recorder)
    srv.received = []
    srv.reply = {}
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()


def _base(srv):
    return f"http://127.0.0.1:{srv.server_port}"


def _trap(monkeypatch, module_with_urlopen, attr="urlopen"):
    """Record urlopen calls instead of only raising.

    A raised AssertionError can be swallowed by a broad ``except Exception`` in
    the code under test, so the test would pass for the wrong reason: the file
    WAS opened and the exception merely absorbed. Recording into a list and
    asserting on it afterwards cannot be swallowed.
    """
    calls = []

    def _fake(*a, **k):
        calls.append(a)
        raise AssertionError("urlopen must not be reached")

    monkeypatch.setattr(module_with_urlopen, attr, _fake)
    return calls


# --------------------------------------------------------------------------
# The predicate itself
# --------------------------------------------------------------------------

def test_allowed_schemes_are_only_http_and_https():
    assert tuple(ALLOWED_SCHEMES) == ("http", "https")


@pytest.mark.parametrize("url", REFUSED_BASES)
def test_predicate_refuses(url):
    assert is_http_url(url) is False


def test_predicate_admits_plain_http_and_https():
    assert is_http_url("http://127.0.0.1:8900/x") is True
    assert is_http_url("https://ingest.clawmetry.com/api") is True


# --------------------------------------------------------------------------
# assistant_relay._post -- the fifth caller of INGEST_URL
# --------------------------------------------------------------------------

def _relay_config():
    return {"api_key": "cm_test", "node_id": "node-1", "encryption_key": "k" * 32}


@pytest.mark.parametrize("base", REFUSED_BASES)
def test_relay_post_refuses_configured_non_http_base(monkeypatch, base):
    """A non-http ingest base raises and opens no connection."""
    import urllib.request

    from clawmetry import assistant_relay, sync

    monkeypatch.setattr(sync, "INGEST_URL", base)
    calls = _trap(monkeypatch, urllib.request)

    with pytest.raises(ValueError):
        assistant_relay._post(_relay_config(), {"node_id": "node-1"})

    assert calls == [], "the guard must refuse before any request is built"


def test_relay_post_happy_path_still_posts(monkeypatch, server):
    """A real http base takes the identical path, at the unrewritten URL."""
    from clawmetry import assistant_relay, sync

    server.reply = {"terminal": False, "controls": []}
    monkeypatch.setattr(sync, "INGEST_URL", _base(server))

    result = assistant_relay._post(_relay_config(), {"node_id": "node-1"})

    assert result == {"terminal": False, "controls": []}
    assert len(server.received) == 1, "the body must reach the receiver"
    path, headers, body = server.received[0]
    assert path == "/ingest/assistant/exchange", "the path must not be rewritten"
    assert headers.get("X-Api-Key") == "cm_test", "the credential still goes"
    assert json.loads(body) == {"node_id": "node-1"}


def test_relay_post_trailing_slash_base_is_still_screened(monkeypatch):
    """The rstrip('/') happens before the guard, so a slashed base is covered."""
    import urllib.request

    from clawmetry import assistant_relay, sync

    monkeypatch.setattr(sync, "INGEST_URL", "file:///tmp/")
    calls = _trap(monkeypatch, urllib.request)

    with pytest.raises(ValueError):
        assistant_relay._post(_relay_config(), {"node_id": "node-1"})

    assert calls == []


def test_relay_post_routes_through_the_shared_predicate(monkeypatch, server):
    """The site must use url_guard, not a private copy that can drift."""
    from clawmetry import assistant_relay, sync

    seen = []
    real = assistant_relay._url_guard.is_http_url

    def _spy(url):
        seen.append(url)
        return real(url)

    monkeypatch.setattr(assistant_relay._url_guard, "is_http_url", _spy)
    server.reply = {}
    monkeypatch.setattr(sync, "INGEST_URL", _base(server))

    assistant_relay._post(_relay_config(), {"node_id": "node-1"})

    assert seen == [_base(server) + "/ingest/assistant/exchange"], (
        "the exact URL that would have been fetched must reach the predicate"
    )


# --------------------------------------------------------------------------
# assistant_managed._json_request -- both transports, one guard
# --------------------------------------------------------------------------

@pytest.fixture
def builder_key(monkeypatch):
    monkeypatch.setenv("CLAWMETRY_BUILDER_API_KEY", "cmak_test")


@pytest.mark.parametrize("base", REFUSED_BASES)
def test_managed_refuses_configured_non_http_base(monkeypatch, builder_key, base):
    """A non-http Builder base raises the function's own unavailable value."""
    from clawmetry import assistant_managed

    monkeypatch.setenv("CLAWMETRY_BUILDER_BASE_URL", base)
    calls = _trap(monkeypatch, assistant_managed.request)

    with pytest.raises(assistant_managed.ManagedAssistantUnavailable):
        assistant_managed._json_request("/api/config")

    assert calls == [], "the guard must refuse before any request is built"


@pytest.mark.parametrize("base", REFUSED_BASES)
def test_managed_refusal_also_covers_the_retained_socket_path(
    monkeypatch, builder_key, base,
):
    """The control transport is screened by the same check, not a second copy.

    The guard sits before the ``if control is None`` branch, so supplying a
    control must not route around it. Without that placement this test reaches
    ``assistant_stream.http_response`` with a ``file://`` URL.
    """
    from clawmetry import assistant_managed

    monkeypatch.setenv("CLAWMETRY_BUILDER_BASE_URL", base)
    reached = []

    import clawmetry.assistant_stream as stream

    def _fake(*a, **k):
        reached.append(a)
        raise AssertionError("http_response must not be reached")

    monkeypatch.setattr(stream, "http_response", _fake)

    with pytest.raises(assistant_managed.ManagedAssistantUnavailable):
        assistant_managed._json_request("/api/config", control=object())

    assert reached == [], "the control transport must be screened too"


def test_managed_missing_key_still_wins_over_the_guard(monkeypatch):
    """An unconfigured account keeps its own distinct error.

    The not-configured check runs before the guard, so a node with no Builder
    key reports "not configured" rather than being reclassified as a bad base.
    """
    from clawmetry import assistant_managed

    monkeypatch.delenv("CLAWMETRY_BUILDER_API_KEY", raising=False)
    monkeypatch.setenv("CLAWMETRY_BUILDER_BASE_URL", "file:///etc/passwd")

    with pytest.raises(assistant_managed.ManagedAssistantNotConfigured):
        assistant_managed._json_request("/api/config")


def test_managed_happy_path_still_requests(monkeypatch, builder_key, server):
    """A real http base takes the identical path, at the unrewritten URL."""
    from clawmetry import assistant_managed

    server.reply = {"managed_assistant": {"complete": "/api/assistant/complete"}}
    monkeypatch.setenv("CLAWMETRY_BUILDER_BASE_URL", _base(server))

    value = assistant_managed._json_request("/api/config")

    assert value == server.reply
    assert len(server.received) == 1
    path, headers, _ = server.received[0]
    assert path == "/api/config", "the path must not be rewritten"
    assert headers.get("Authorization") == "Bearer cmak_test"


def test_managed_default_base_is_admitted_by_the_guard():
    """The shipped default must not be refused by its own guard."""
    from clawmetry import assistant_managed

    assert is_http_url(assistant_managed.DEFAULT_BUILDER_URL) is True


def test_managed_routes_through_the_shared_predicate(monkeypatch, builder_key, server):
    """The site must use url_guard, not a private copy that can drift."""
    from clawmetry import assistant_managed

    seen = []
    real = assistant_managed._url_guard.is_http_url

    def _spy(url):
        seen.append(url)
        return real(url)

    monkeypatch.setattr(assistant_managed._url_guard, "is_http_url", _spy)
    monkeypatch.setenv("CLAWMETRY_BUILDER_BASE_URL", _base(server))

    assistant_managed._json_request("/api/config")

    assert seen == [_base(server) + "/api/config"], (
        "the exact URL that would have been fetched must reach the predicate"
    )
