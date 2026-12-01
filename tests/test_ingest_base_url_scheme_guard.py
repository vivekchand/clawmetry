"""Every ingest-base ``urlopen`` whose URL comes from configuration screens it.

``urllib.request.urlopen`` opens ``file://`` and ``ftp://`` as well as HTTP, and
it serves a ``file://`` URL **even when the ``Request`` carries a ``data=``
body**. ``clawmetry/url_guard.py`` has carried that rule since #6325;
``tests/test_webhook_scheme_guard.py`` holds the three webhook dispatch paths to
it, and the per-area legs beside it hold ``routes/`` (#6741), ``clawmetry/cli.py``
(#6743), ``clawmetry/adapters/`` (#6744), ``dashboard.py`` (#6747), ``desktop/``
(#6773), ``clawmetry/license.py`` (#6774) and the OTLP export destinations
(#6791).

This leg holds the five remaining sites whose base is **the configured ingest
endpoint**. ``clawmetry.endpoints.ingest_url()`` resolves it from
``CLAWMETRY_ENDPOINT``, then ``CLAWMETRY_INGEST_URL``, then the ``"endpoint"``
key in ``~/.clawmetry/config.json``, then the managed-cloud literal --
repointing it is how a self-hosted or relayed node works, so the scheme it
returns is configuration, not a constant:

  * ``approvals._fetch_cloud_policies`` -- ``GET <base>/api/cloud/policies``,
    carrying the account's ``cm_`` key as a bearer. Its reply is fed to the
    policy compiler, so an unguarded site lets a local file decide which tool
    calls get approved.
  * ``approvals._post_approval_request`` -- ``POST <base>/api/approvals/request``
    with a request **body** and the same bearer.
  * ``approvals._poll_decision`` -- ``GET <base>/api/approvals/<id>``, the loop
    that waits for the approve/deny verdict.
  * ``incident_alerts.send_cloud`` -- ``POST <base>/api/cloud/incident-notify``
    with a body; its ``ok`` test is what reports the incident as delivered.
  * ``hooks_claude_code._push_notify`` -- ``POST <base>/api/cloud/push/notify``
    with a body, from the Claude Code hook process.

Written against the CALL SITES rather than against ``is_http_url``, for the
reason ``tests/test_webhook_scheme_guard.py`` gives: the gap was never that the
predicate was wrong, it was that nothing invoked it. A test that only exercised
the predicate would still pass on the day someone drops the call. Each case
therefore replaces ``urlopen`` with a recorder that must NOT be reached, and
``test_good_base_still_reaches_urlopen`` is the control that keeps these from
passing by refusing everything.
"""

from __future__ import annotations

import time
import urllib.request

import pytest

from clawmetry import approvals as _appr
from clawmetry import hooks_claude_code as _hooks
from clawmetry import incident_alerts as _inc
from clawmetry import sync as _sync
from clawmetry import url_guard as _url_guard

# Schemes urlopen will happily open, plus the host-less case.
BAD_BASES = [
    "file:///etc/passwd",
    "ftp://example.invalid",
    "gopher://example.invalid",
    "http:///no-host",
]

GOOD_BASES = ["https://ingest.example.com", "http://127.0.0.1:8900"]


class _Reached(Exception):
    """Raised by the recorder so a dropped guard cannot reach the network."""


@pytest.fixture
def urlopen_recorder(monkeypatch):
    """Replace ``urlopen`` with a recorder that raises when called.

    Every function under test catches ``Exception`` broadly (their contract is
    "never raises" or "falls back"), so the assertion is on ``calls`` rather
    than on the exception escaping.
    """
    calls = []

    def _fake(req, *a, **kw):
        calls.append(getattr(req, "full_url", req))
        raise _Reached("urlopen reached")

    monkeypatch.setattr(urllib.request, "urlopen", _fake)
    return calls


@pytest.fixture(autouse=True)
def _fresh_policy_cache(monkeypatch):
    """``_fetch_cloud_policies`` short-circuits on a warm 30 s cache, which
    would make the guard look like it fired when nothing was screened."""
    monkeypatch.setattr(_appr, "_cloud_policies_cache", (0.0, []))


@pytest.fixture(autouse=True)
def _no_poll_sleep(monkeypatch):
    """``_poll_decision`` sleeps between retries, outside its own try. Raising
    there is how the control test leaves the loop after one attempt instead of
    sleeping out the whole policy timeout."""
    def _boom(_secs):
        raise _Reached("slept")

    monkeypatch.setattr(time, "sleep", _boom)


def _set_base(monkeypatch, base):
    """Repoint every reader of the configured ingest endpoint.

    ``sync.INGEST_URL`` is snapshotted at import time and read through the
    module attribute at call time, so patching the attribute is what the
    approvals / incident_alerts sites see. ``hooks_claude_code._ingest_url()``
    reads the env var on each call.
    """
    monkeypatch.setattr(_sync, "INGEST_URL", base)
    monkeypatch.setenv("CLAWMETRY_INGEST_URL", base)


@pytest.fixture(autouse=True)
def _cloud_alerts_enabled(monkeypatch):
    """``send_cloud`` gives up before the base is read when alerts are off or
    cloud is disabled, which would mask both the guard and the control."""
    monkeypatch.setenv("CLAWMETRY_CLOUD_INCIDENT_ALERTS", "1")
    monkeypatch.setattr(_sync, "load_config",
                        lambda: {"api_key": "cm_testkey", "node_id": "node1"})
    try:
        from clawmetry import config as _cfg
        monkeypatch.setattr(_cfg, "is_cloud_disabled", lambda: False)
    except Exception:  # pragma: no cover - config always imports today
        pass


INCIDENT = {"session_id": "s1", "kind": "stuck_loop",
            "severity": "critical", "title": "t", "runtime": "openclaw"}


# --------------------------------------------------------------------------
# Site 1: approvals._fetch_cloud_policies -- GET /api/cloud/policies
# --------------------------------------------------------------------------

@pytest.mark.parametrize("bad", BAD_BASES)
def test_fetch_cloud_policies_refuses_non_http_base(bad, monkeypatch,
                                                    urlopen_recorder):
    _set_base(monkeypatch, bad)

    with pytest.raises(RuntimeError):
        _appr._fetch_cloud_policies("cm_testkey")

    assert urlopen_recorder == [], f"urlopen was reached with base {bad!r}"


def test_fetch_cloud_policies_refusal_does_not_blank_the_cache(monkeypatch,
                                                               urlopen_recorder):
    """The refusal is raised before the cache is rewritten, so a node that had
    policies keeps falling back to them rather than to "no policies at all"."""
    monkeypatch.setattr(_appr, "_cloud_policies_cache", (0.0, [{"id": "keep"}]))
    _set_base(monkeypatch, "file:///etc/passwd")

    with pytest.raises(RuntimeError):
        _appr._fetch_cloud_policies("cm_testkey")

    assert _appr._cloud_policies_cache[1] == [{"id": "keep"}]


def test_fetch_cloud_policies_refusal_is_caught_by_its_caller(monkeypatch,
                                                              urlopen_recorder):
    """``load_policies`` catches the fetch failure and carries on with local
    YAML. A misconfigured endpoint must not break policy loading outright."""
    _set_base(monkeypatch, "file:///etc/passwd")

    compiled = _appr.load_policies("cm_testkey")

    assert isinstance(compiled, list)


# --------------------------------------------------------------------------
# Site 2: approvals._post_approval_request -- POST /api/approvals/request
# --------------------------------------------------------------------------

@pytest.mark.parametrize("bad", BAD_BASES)
def test_post_approval_request_refuses_non_http_base(bad, monkeypatch,
                                                     urlopen_recorder):
    _set_base(monkeypatch, bad)

    out = _appr._post_approval_request("cm_testkey", {"node_id": "node1"})

    assert urlopen_recorder == [], f"urlopen was reached with base {bad!r}"
    assert out is None


# --------------------------------------------------------------------------
# Site 3: approvals._poll_decision -- GET /api/approvals/<id>
# --------------------------------------------------------------------------

@pytest.mark.parametrize("bad", BAD_BASES)
def test_poll_decision_refuses_non_http_base(bad, monkeypatch,
                                             urlopen_recorder):
    _set_base(monkeypatch, bad)

    out = _appr._poll_decision("cm_testkey", "appr1", 30)

    assert urlopen_recorder == [], f"urlopen was reached with base {bad!r}"
    assert out == "error"


def test_poll_decision_refusal_does_not_spin_the_retry_loop(monkeypatch,
                                                            urlopen_recorder):
    """The guard sits before the loop, so a scheme that can never answer is
    refused at once instead of burning the whole policy timeout. The autouse
    sleep stub raises, so reaching the loop at all would surface as _Reached."""
    _set_base(monkeypatch, "file:///etc/passwd")

    assert _appr._poll_decision("cm_testkey", "appr1", 600) == "error"


# --------------------------------------------------------------------------
# Site 4: incident_alerts.send_cloud -- POST /api/cloud/incident-notify
# --------------------------------------------------------------------------

@pytest.mark.parametrize("bad", BAD_BASES)
def test_send_cloud_refuses_non_http_base(bad, monkeypatch, urlopen_recorder):
    _set_base(monkeypatch, bad)

    assert _inc.send_cloud(INCIDENT, "message") is False
    assert urlopen_recorder == [], f"urlopen was reached with base {bad!r}"


def test_send_cloud_never_reports_an_undelivered_notice_as_delivered(
        monkeypatch, urlopen_recorder):
    """The return value is what the caller records as "cloud was told". A
    refusal must be False, never a truthy value derived from a local read."""
    _set_base(monkeypatch, "file:///etc/passwd")

    assert _inc.send_cloud(INCIDENT, "message") is False


# --------------------------------------------------------------------------
# Site 5: hooks_claude_code._push_notify -- POST /api/cloud/push/notify
# --------------------------------------------------------------------------

@pytest.mark.parametrize("bad", BAD_BASES)
def test_push_notify_refuses_non_http_base(bad, monkeypatch, urlopen_recorder):
    _set_base(monkeypatch, bad)

    assert _hooks._push_notify("cm_testkey", "input", "title", "body") is False
    assert urlopen_recorder == [], f"urlopen was reached with base {bad!r}"


# --------------------------------------------------------------------------
# The control: a good base must still reach the network.
# --------------------------------------------------------------------------

@pytest.mark.parametrize("good", GOOD_BASES)
def test_good_base_still_reaches_urlopen(good, monkeypatch, urlopen_recorder):
    """Without this, every test above would pass on a guard that refused
    everything."""
    _set_base(monkeypatch, good)

    with pytest.raises(Exception):
        _appr._fetch_cloud_policies("cm_testkey")
    assert urlopen_recorder, f"policies GET did not reach urlopen for {good!r}"

    urlopen_recorder.clear()
    _appr._post_approval_request("cm_testkey", {"node_id": "node1"})
    assert urlopen_recorder, f"approval POST did not reach urlopen for {good!r}"

    urlopen_recorder.clear()
    with pytest.raises(_Reached):
        # The urlopen recorder's raise is caught by the loop; the autouse
        # sleep stub is what ends it, which proves one attempt was made.
        _appr._poll_decision("cm_testkey", "appr1", 600)
    assert urlopen_recorder, f"decision poll did not reach urlopen for {good!r}"

    urlopen_recorder.clear()
    _inc.send_cloud(INCIDENT, "message")
    assert urlopen_recorder, f"incident POST did not reach urlopen for {good!r}"

    urlopen_recorder.clear()
    _hooks._push_notify("cm_testkey", "input", "title", "body")
    assert urlopen_recorder, f"push notify did not reach urlopen for {good!r}"


@pytest.mark.parametrize("good", GOOD_BASES)
def test_good_base_keeps_the_configured_host(good, monkeypatch,
                                             urlopen_recorder):
    """A correctly configured endpoint is passed through untouched -- the guard
    screens the scheme, it does not rewrite the destination."""
    _set_base(monkeypatch, good)

    _appr._post_approval_request("cm_testkey", {"node_id": "node1"})

    assert urlopen_recorder
    assert urlopen_recorder[0].startswith(good)
    assert urlopen_recorder[0].endswith("/api/approvals/request")


# --------------------------------------------------------------------------
# The predicate these sites share.
# --------------------------------------------------------------------------

@pytest.mark.parametrize("url,expected", [
    ("https://ingest.example.com", True),
    ("http://127.0.0.1:8900", True),
    ("file:///etc/passwd", False),
    ("ftp://example.invalid", False),
    ("gopher://example.invalid", False),
    ("http:///no-host", False),
    ("", False),
    (None, False),
])
def test_is_http_url_verdicts(url, expected):
    assert _url_guard.is_http_url(url) is expected
