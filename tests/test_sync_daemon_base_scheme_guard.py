"""The sync daemon's own three configured-base fetches screen the scheme.

``urllib.request.urlopen`` opens ``file://`` and ``ftp://`` as well as HTTP,
and -- the part that matters here -- it serves a ``file://`` URL even when the
``Request`` carries a ``data=`` body. ``clawmetry/url_guard.py`` has carried
that rule since #6325; #6741 (``routes/``), #6743 (``cli.py``), #6744
(adapter Ollama hosts), #6747 (``dashboard.py``), #6773 (``desktop/``),
#6774 (the license server), #6791 (OTLP export), #6794 (relay/turso), #6796
(the ingest-base callers in ``approvals``/``incident_alerts``/the Claude Code
hook) and #6822 (local intake) applied it area by area.

``clawmetry/sync.py`` -- the daemon itself -- still had three of its own
outside the guard, and not one of them takes its base from a literal:

  * ``_post`` POSTs every cloud payload to ``INGEST_URL + path``.
    ``clawmetry.endpoints.ingest_url()`` resolves that base from
    ``CLAWMETRY_ENDPOINT``, then ``CLAWMETRY_INGEST_URL``, then the
    ``"endpoint"`` key in ``~/.clawmetry/config.json``, then the managed-cloud
    literal. Repointing it is how a self-hosted node works, so the scheme is
    configuration.
  * ``_wake_wait`` long-polls ``GET INGEST_URL/ingest/wake`` from the same
    base and ``json.loads`` the reply.
  * ``_cloud_get_json`` GETs ``_APP_BASE + path``, which
    ``clawmetry.endpoints.app_url()`` resolves through the same chain
    (``CLAWMETRY_APP_BASE`` first, then the endpoint keys).

Each request carries the account's ``X-Api-Key``, and each reply is parsed as
the cloud's answer -- ``_post``'s is handed to ``_update_trial_state`` /
``_record_server_caps``, so an unscreened base is both an outbound credential
on a local path read and an attacker-chosen answer to "may this node sync?".

Each refusal takes the shape the function already has: ``_post`` raises
``RuntimeError`` (what it already raises for a client error and for exhausted
retries), and ``_wake_wait`` / ``_cloud_get_json`` return ``None`` (the value
each already documents for any failure). So no caller sees a new failure mode
and no operator switch is needed -- which is the distinction ``url_guard.py``
draws: the scheme half is safe to enforce by default, the address half is not.

Written against the THREE FUNCTIONS rather than against ``is_http_url``, for
the reason ``tests/test_webhook_scheme_guard.py`` gives: the gap was never
that the predicate was wrong, it was that nothing invoked it. A test that only
exercised the predicate would still pass on the day someone drops the call.
"""

from __future__ import annotations

import urllib.request

import pytest

from clawmetry import sync

# Schemes urlopen will happily open, each reachable because all three bases
# are configuration rather than a fixed host.
BAD_SCHEME_BASES = [
    "file:///etc/passwd",
    "file://localhost/etc/passwd",
    "ftp://example.invalid",
    "ftps://example.invalid",
    "gopher://example.invalid",
]

# Not a usable http(s) receiver either.
BAD_BASES = BAD_SCHEME_BASES + [
    "",
    "   ",
    "http:///no-host",
    "https:///no-host",
]

GOOD_BASES = ["http://127.0.0.1:8900", "https://ingest.example.invalid"]

WAKE_CONFIG = {"node_id": "n1", "api_key": "k1"}


@pytest.fixture(autouse=True)
def cloud_enabled(monkeypatch, tmp_path):
    """Neither opt-out path is active, and the wake poll is not muted.

    Without this the functions short-circuit before the guard and every
    refusal test below would pass on a daemon that never checked anything.
    """
    monkeypatch.delenv("CLAWMETRY_NO_CLOUD", raising=False)
    monkeypatch.setenv("CLAWMETRY_WAKE_POLL", "1")
    monkeypatch.setattr(
        "clawmetry.config.NOCLOUD_MARKER_PATH", str(tmp_path / "absent")
    )
    monkeypatch.setattr(sync, "_WAKE_POLL_MUTED_UNTIL", 0.0)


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


@pytest.fixture
def no_sleep(monkeypatch):
    """_post retries with backoff; nothing here should wait on a real clock."""
    monkeypatch.setattr(sync.time, "sleep", lambda *_a, **_k: None)


# ---------------------------------------------------------------------------
# sync._post -- POST INGEST_URL + path (every cloud payload)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bad", BAD_BASES)
def test_post_refuses_non_http_endpoint(bad, monkeypatch, no_urlopen, no_sleep):
    monkeypatch.setattr(sync, "INGEST_URL", bad)
    with pytest.raises(RuntimeError):
        sync._post("/ingest/cache", {"node_id": "n1"}, "k1")
    assert no_urlopen == [], "a non-http endpoint reached urlopen"


@pytest.mark.parametrize("bad", BAD_BASES)
def test_post_refusal_does_not_touch_trial_state(bad, monkeypatch, no_urlopen,
                                                 no_sleep):
    """A refused base must not be able to rewrite the sync verdict cache."""
    before = dict(sync._TRIAL_STATE)
    monkeypatch.setattr(sync, "INGEST_URL", bad)
    with pytest.raises(RuntimeError):
        sync._post("/auth", {"node_id": "n1"}, "k1")
    assert dict(sync._TRIAL_STATE) == before


@pytest.mark.parametrize("good", GOOD_BASES)
def test_post_still_posts_to_an_http_endpoint(good, monkeypatch, record_urlopen,
                                              no_sleep):
    """The control: without this, a guard that refused everything would pass."""
    monkeypatch.setattr(sync, "INGEST_URL", good)
    with pytest.raises(RuntimeError):
        sync._post("/ingest/cache", {"node_id": "n1"}, "k1")
    assert record_urlopen, "a good endpoint never reached urlopen"
    assert set(record_urlopen) == {good + "/ingest/cache"}, "URL was rewritten"


def test_post_still_short_circuits_without_an_api_key(monkeypatch, no_urlopen):
    """The opt-in gate stays ahead of the guard: no account, no exception."""
    monkeypatch.setattr(sync, "INGEST_URL", "file:///etc/passwd")
    assert sync._post("/ingest/cache", {"node_id": "n1"}, "") == {
        "_no_account": True, "sync_allowed": False,
    }
    assert no_urlopen == []


def test_post_still_short_circuits_when_cloud_is_disabled(monkeypatch, no_urlopen):
    """Local-only mode stays ahead of the guard, so it returns its sentinel."""
    monkeypatch.setenv("CLAWMETRY_NO_CLOUD", "1")
    monkeypatch.setattr(sync, "INGEST_URL", "file:///etc/passwd")
    assert sync._post("/ingest/cache", {"node_id": "n1"}, "k1") == {
        "_cloud_disabled": True, "sync_allowed": False,
    }
    assert no_urlopen == []


# ---------------------------------------------------------------------------
# sync._wake_wait -- GET INGEST_URL/ingest/wake
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bad", BAD_BASES)
def test_wake_wait_refuses_non_http_endpoint(bad, monkeypatch, no_urlopen):
    monkeypatch.setattr(sync, "INGEST_URL", bad)
    assert sync._wake_wait(dict(WAKE_CONFIG), 5.0) is None
    assert no_urlopen == [], "a non-http endpoint reached urlopen"


@pytest.mark.parametrize("bad", BAD_SCHEME_BASES)
def test_wake_wait_refusal_does_not_mute_the_poll(bad, monkeypatch, no_urlopen):
    """Only a 404/405/501 from a real server mutes wake; a bad base must not.

    Muting on a config error would keep the daemon off the wake path for
    WAKE_POLL_MUTE_SECS after the base was corrected.
    """
    monkeypatch.setattr(sync, "INGEST_URL", bad)
    sync._wake_wait(dict(WAKE_CONFIG), 5.0)
    assert sync._WAKE_POLL_MUTED_UNTIL == 0.0


@pytest.mark.parametrize("good", GOOD_BASES)
def test_wake_wait_still_gets_an_http_endpoint(good, monkeypatch, record_urlopen):
    monkeypatch.setattr(sync, "INGEST_URL", good)
    assert sync._wake_wait(dict(WAKE_CONFIG), 5.0) is None
    assert record_urlopen == [good + "/ingest/wake?node_id=n1&wait=5"]


def test_wake_wait_passes_the_assistant_epoch_through(monkeypatch, record_urlopen):
    monkeypatch.setattr(sync, "INGEST_URL", "http://127.0.0.1:8900")
    sync._wake_wait(dict(WAKE_CONFIG), 5.0, assistant_epoch="e7")
    assert record_urlopen == [
        "http://127.0.0.1:8900/ingest/wake?node_id=n1&wait=5&assistant_epoch=e7"
    ]


def test_wake_wait_still_short_circuits_without_node_and_key(monkeypatch,
                                                             no_urlopen):
    monkeypatch.setattr(sync, "INGEST_URL", "file:///etc/passwd")
    assert sync._wake_wait({"node_id": "", "api_key": ""}, 5.0) is None
    assert no_urlopen == []


# ---------------------------------------------------------------------------
# sync._cloud_get_json -- GET _APP_BASE + path
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bad", BAD_BASES)
def test_cloud_get_json_refuses_non_http_app_base(bad, monkeypatch, no_urlopen):
    monkeypatch.setattr(sync, "_APP_BASE", bad)
    assert sync._cloud_get_json("/api/account", api_key="k1") is None
    assert no_urlopen == [], "a non-http app base reached urlopen"


@pytest.mark.parametrize("good", GOOD_BASES)
def test_cloud_get_json_still_gets_an_http_app_base(good, monkeypatch,
                                                    record_urlopen):
    monkeypatch.setattr(sync, "_APP_BASE", good)
    assert sync._cloud_get_json("/api/account", api_key="k1") is None
    assert record_urlopen == [good + "/api/account"]


def test_cloud_get_json_never_raises_on_a_bad_base(monkeypatch, no_urlopen):
    """Its contract is "never raises"; the guard must not change that."""
    for bad in BAD_BASES + [None]:
        monkeypatch.setattr(sync, "_APP_BASE", bad if bad is not None else "")
        assert sync._cloud_get_json("/api/account") is None


# ---------------------------------------------------------------------------
# The guard is actually invoked, not merely importable
# ---------------------------------------------------------------------------

def test_all_three_sites_consult_the_shared_predicate(monkeypatch):
    """Each site routes through clawmetry.url_guard, not a private copy.

    Without this, the refusals above would still pass on three hand-rolled
    scheme checks that could drift apart from url_guard.ALLOWED_SCHEMES.
    """
    seen = []
    real = sync._url_guard.is_http_url

    def _spy(url):
        seen.append(url)
        return real(url)

    monkeypatch.setattr(sync._url_guard, "is_http_url", _spy)
    monkeypatch.setattr(sync, "INGEST_URL", "file:///etc/passwd")
    monkeypatch.setattr(sync, "_APP_BASE", "file:///etc/passwd")

    with pytest.raises(RuntimeError):
        sync._post("/ingest/cache", {"node_id": "n1"}, "k1")
    sync._wake_wait(dict(WAKE_CONFIG), 5.0)
    sync._cloud_get_json("/api/account", api_key="k1")

    assert seen == [
        "file:///etc/passwd/ingest/cache",
        "file:///etc/passwd/ingest/wake?node_id=n1&wait=5",
        "file:///etc/passwd/api/account",
    ]
