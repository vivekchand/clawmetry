"""The two config-sourced urlopen sites that POST a body: scheme is screened.

bandit's **B310** asks whether an ``urlopen`` could be handed a scheme it did
not expect. PR #6781 declared the sites whose scheme is a literal and said in
its own "Not in this batch" section that the rest "take the URL, or its base,
from a caller, a config value or an environment variable" and need "a
``url_guard`` scheme check of the kind #6741/#6743/#6747 added, or their own
read". This file is that read for the two remaining sites that POST a request
**body** to a configured base:

* ``clawmetry.insights._synthesize_via_relay`` -> ``RELAY_SYNTHESIZE_URL``,
  built from ``INGEST_URL`` (``CLAWMETRY_ENDPOINT`` > ``CLAWMETRY_INGEST_URL``
  > config ``endpoint`` > managed cloud).
* ``clawmetry.providers.turso.TursoDataProvider._query`` -> ``TURSO_URL``
  (constructor argument, else the environment).

Why a body matters, and why this is not cosmetic: ``urlopen`` serves a
``file://`` URL **even when the Request carries a ``data=`` body**. So a
mistyped or hostile endpoint does not fail -- it reads a local file and the
caller parses that file as the upstream response, while the request itself
carried a credential (the user's ``cm_`` bearer; the Turso token).

Each case asserts the refusal happens **before any socket is opened**, which
is the only property that makes the guard worth having, and that a correctly
configured ``http(s)`` endpoint still takes the identical path.
"""

import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from clawmetry.url_guard import ALLOWED_SCHEMES, is_http_url


# Schemes urlopen will actually act on, and which this guard must refuse.
# `file:` is the one that reads local state; `ftp:` opens a network
# connection to somewhere the operator did not mean.
REFUSED_URLS = [
    "file:///etc/passwd",
    "file://localhost/etc/passwd",
    "ftp://example.invalid/x",
    "",
    "not-a-url",
    "http:///no-host",
]


class _Recorder(BaseHTTPRequestHandler):
    """Records whether anything reached the wire, and echoes a valid reply."""

    def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler's spelling
        length = int(self.headers.get("Content-Length") or 0)
        self.server.received.append(self.rfile.read(length))
        payload = json.dumps(self.server.reply).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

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


def _trap(monkeypatch, module):
    """Record urlopen calls instead of raising.

    A raised AssertionError would be swallowed by a broad ``except
    Exception`` in the code under test (``turso._query`` has one), so the
    test would pass for the wrong reason: the file WAS opened and the
    exception merely absorbed. Recording into a list and asserting on it
    afterwards cannot be swallowed.
    """
    calls = []

    def _fake(*a, **k):
        calls.append(a)
        raise AssertionError("urlopen must not be reached")

    monkeypatch.setattr(module.urllib.request, "urlopen", _fake)
    return calls


# --------------------------------------------------------------------------
# The predicate itself
# --------------------------------------------------------------------------

def test_allowed_schemes_are_only_http_and_https():
    assert tuple(ALLOWED_SCHEMES) == ("http", "https")


@pytest.mark.parametrize("url", REFUSED_URLS)
def test_predicate_refuses(url):
    assert is_http_url(url) is False


def test_predicate_admits_plain_http_and_https():
    assert is_http_url("http://127.0.0.1:8900/x") is True
    assert is_http_url("https://ingest.clawmetry.com/api") is True


# --------------------------------------------------------------------------
# insights relay: refusal raises into the caller's documented fallback
# --------------------------------------------------------------------------

@pytest.mark.parametrize("url", REFUSED_URLS)
def test_relay_refuses_configured_non_http_endpoint(monkeypatch, url):
    """A non-http endpoint raises ValueError and opens no connection."""
    from clawmetry import insights

    monkeypatch.setattr(insights, "RELAY_SYNTHESIZE_URL", url)
    calls = _trap(monkeypatch, insights)

    with pytest.raises(ValueError):
        insights._synthesize_via_relay("cm_tok", "t", "h", [{"a": 1}])

    assert calls == [], "the guard must refuse before any request is built"


def test_relay_refusal_is_caught_by_the_documented_fallback(monkeypatch):
    """ValueError is in the caller's caught set, so the stub narrative wins.

    This is the behavioural contract: a misconfigured endpoint degrades to
    the same "<n> rows" stub a 404 already produced -- it does not surface a
    traceback to the digest path.
    """
    from clawmetry import insights

    monkeypatch.setattr(insights, "RELAY_SYNTHESIZE_URL", "file:///etc/passwd")
    calls = _trap(monkeypatch, insights)

    text, tokens = insights._synthesize_narrative(
        "cm_tok", "Title", "hint", [{"a": 1}], mode="relay",
        fallback=lambda n: f"{n} rows",
    )

    assert tokens == 0
    assert text == "1 rows", "a refused endpoint must land on the stub narrative"
    assert calls == [], "nothing may reach the wire on the refused path"


def test_relay_happy_path_still_posts(monkeypatch, server):
    """A real http endpoint takes the identical path it did before."""
    from clawmetry import insights

    server.reply = {"text": "a summary of 1 rows", "tokens": 7}
    monkeypatch.setattr(
        insights, "RELAY_SYNTHESIZE_URL", _base(server) + "/api/insights/synthesize",
    )

    text, tokens = insights._synthesize_via_relay("cm_tok", "T", "h", [{"a": 1}])

    assert tokens == 7
    assert text == "a summary of 1 rows"
    assert len(server.received) == 1, "the body must reach the receiver"
    assert json.loads(server.received[0])["title"] == "T"


# --------------------------------------------------------------------------
# turso: refusal takes the documented "no rows" path
# --------------------------------------------------------------------------

@pytest.mark.parametrize("url", REFUSED_URLS)
def test_turso_refuses_configured_non_http_url(monkeypatch, url):
    """A non-http TURSO_URL yields no rows and opens no connection."""
    from clawmetry.providers import turso

    calls = _trap(monkeypatch, turso)
    provider = turso.TursoDataProvider(turso_url=url, turso_token="tok")

    assert provider._query("SELECT 1") == []
    # The load-bearing assertion. `_query` swallows every exception and
    # returns [], so "no rows" alone does NOT prove the fetch was refused --
    # on an unguarded tree a `file://` URL is opened, read, and the rows are
    # empty only because the file did not parse as JSON.
    assert calls == [], "the guard must refuse before any request is built"


def test_turso_happy_path_still_queries(server):
    """A real http base still executes and parses the pipeline response."""
    from clawmetry.providers import turso

    server.reply = {
        "results": [
            {
                "type": "ok",
                "response": {
                    "result": {
                        "cols": [{"name": "n"}],
                        "rows": [[{"type": "integer", "value": "1"}]],
                    }
                },
            }
        ]
    }
    provider = turso.TursoDataProvider(turso_url=_base(server), turso_token="tok")

    assert provider._query("SELECT 1") == [{"n": "1"}]
    assert len(server.received) == 1, "the body must reach the receiver"


def test_turso_missing_credentials_still_short_circuits(monkeypatch):
    """The pre-existing credential precondition is unchanged by the guard."""
    from clawmetry.providers import turso

    calls = _trap(monkeypatch, turso)

    # Valid scheme, missing token: still refused, by the older check.
    provider = turso.TursoDataProvider(turso_url="https://db.invalid", turso_token="")
    assert provider._query("SELECT 1") == []
    assert calls == []
