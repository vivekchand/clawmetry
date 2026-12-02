"""Three more configured bases are screened before ``urlopen`` is reached.

``urllib.request.urlopen`` opens ``file://`` and ``ftp://`` as well as HTTP,
and -- the part that keeps surprising people -- it serves a ``file://`` URL
even when the ``Request`` carries a ``data=`` body: the body is discarded and
the named path is read instead. So wherever the BASE of an outbound URL is
operator configuration, its scheme is untrusted input and has to be screened
before the request is built. ``clawmetry/url_guard.py`` carries that
predicate; this file pins the three remaining call sites that now use it:

| site | where the scheme comes from |
|---|---|
| ``telemetry._post`` | ``CLAWMETRY_TELEMETRY_URL`` verbatim, or ``CLAWMETRY_DESKTOP_PING_URL`` verbatim, or ``endpoints.app_url()`` |
| ``security_posture.openclaw_posture`` strategy 3 | the gateway base ``dashboard._load_gw_config()`` resolved (live ``openclaw.json``, the gateway's ``/proc`` env, a CLI flag, or the cached ``~/.clawmetry-gateway.json``) |
| ``trace_capture.publish`` | the ``app_url`` argument, else ``endpoints.app_url()`` |

This continues the sweep of #6735, #6738, #6741, #6743, #6744, #6746, #6747,
#6751, #6752, #6769, #6773, #6774, #6781, #6791, #6794, #6796, #6822, #6824
and #6826, and the open #6831/#6833.

Each site is written against the FUNCTION, not against the predicate, for the
reason ``tests/test_webhook_scheme_guard.py`` gives: the gap was never that
``is_http_url`` was wrong, it was that nothing called it. A test that only
exercised the predicate would still pass on the day someone drops the call.

Neither non-HTTP scheme exfiltrates the request, and this file states that
plainly rather than claiming the louder version. A ``file://`` URL discards
the ``data=`` body; urllib's ``FTPHandler.ftp_open`` ignores it too and always
ends in ``retrfile``, never a ``STOR``. Headers do not travel over either. So
what an unscreened base buys an attacker is an OPEN -- a configured local path
read, or a DNS lookup plus an FTP login against a configured host -- and, at
exactly one of these three sites, a confusion of the RESULT.

Why each of the three matters is therefore NOT the same, and the tests say so
individually:

* ``telemetry._post`` is fire-and-forget: it drains the body, discards it, and
  swallows every exception, so the open is the whole of it and nothing would
  ever be reported.
* ``openclaw_posture`` strategy 3 is the same shape as the tray probe in
  #6824. Its ``resp.status == 200`` check ALREADY stops a local file being
  adopted as ``config_data``, because a ``file://`` response is an
  ``addinfourl`` whose ``.status`` is ``None``. That is measured and pinned
  below, since an incidental screen is the kind a later edit drops without
  noticing. What the guard removes is the repeated open on every posture scan.
* ``trace_capture.publish`` is the strong one: nothing checks a status before
  ``json.loads(resp.read())`` is returned to the caller as the publish RESULT,
  so a configured ``file://`` base does not fail the publish -- it answers it.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from clawmetry import security_posture, telemetry, trace_capture  # noqa: E402
from clawmetry import url_guard  # noqa: E402

# Schemes urlopen will happily open.
BAD_SCHEME_BASES = [
    "file:///etc/passwd",
    "file://localhost/etc/passwd",
    "ftp://example.invalid",
    "ftps://example.invalid",
    "gopher://example.invalid",
]

# Not a usable HTTP receiver either: empty, whitespace-only, and an http URL
# that parses but names no host.
NON_RECEIVER_BASES = [
    "",
    "   ",
    "http:///no-host",
]

REFUSED = BAD_SCHEME_BASES + NON_RECEIVER_BASES

GOOD_BASES = [
    "http://localhost:18789",
    "http://127.0.0.1:8900",
    "https://app.example.com",
]


@pytest.fixture()
def no_urlopen(monkeypatch):
    """Make `urlopen` a recorder, so reaching it at all is visible.

    Recording rather than raising, for the reason
    `tests/test_b310_scheme_pinned_call_sites.py` records: all three of these
    functions end in a broad `except Exception`, which swallows a sentinel
    exception and would make a dropped guard look like a pass.
    """
    calls = []

    def _record(*a, **kw):
        calls.append((a, kw))
        raise RuntimeError("urlopen should not have been reached")

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", _record)
    return calls


class _Resp:
    """Enough of an HTTPResponse for all three call sites."""

    status = 200

    def __init__(self, body=b"{}"):
        self._body = body

    def read(self, *a):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


# ───────────────────────── telemetry._post ─────────────────────────


@pytest.mark.parametrize("url", REFUSED)
def test_telemetry_post_refuses_non_http_url(url, no_urlopen):
    """`_post` returns without building the request."""
    assert telemetry._post({"version": "1.2.3", "install_id": "abc"}, url) is None
    assert no_urlopen == [], f"urlopen was reached for {url!r}"


@pytest.mark.parametrize("url", REFUSED)
def test_telemetry_post_refuses_even_with_an_account_key(url, no_urlopen):
    """The desktop ping is the call that attaches the account key.

    Asserted separately because it is the variant with a credential on the
    request, and because `api_key` is handled above the point the guard sits.
    """
    assert telemetry._post({"version": "1.2.3"}, url, api_key="cm_secret") is None
    assert no_urlopen == []


@pytest.mark.parametrize("base", GOOD_BASES)
def test_telemetry_post_still_reaches_an_http_url_unchanged(base, monkeypatch):
    """The guard must not move where a good URL is posted."""
    seen = []
    url = base + "/api/install"

    def _fake(req, timeout=None, **kw):
        seen.append((req.full_url, req.data, dict(req.header_items())))
        return _Resp()

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", _fake)
    telemetry._post({"version": "9.9.9"}, url, api_key="cm_key")

    assert len(seen) == 1
    full_url, data, headers = seen[0]
    assert full_url == url
    assert b"9.9.9" in data
    # The credential the desktop ping exists to send still goes.
    assert headers.get("Authorization") == "Bearer cm_key"


def test_telemetry_resolved_url_is_the_one_that_gets_screened(monkeypatch, no_urlopen):
    """Non-vacuous: drive the real resolver, not a hand-written URL.

    `_resolve_telemetry_url` returns `CLAWMETRY_TELEMETRY_URL` verbatim, which
    is the provenance the guard's comment claims. If that ever stopped being
    true, this case would reach `urlopen` with a `file://` URL.
    """
    monkeypatch.setenv("CLAWMETRY_TELEMETRY_URL", "file:///etc/passwd")
    assert telemetry._resolve_telemetry_url() == "file:///etc/passwd"
    telemetry._post({"version": "1"}, telemetry._resolve_telemetry_url())
    assert no_urlopen == []


# ─────────────── security_posture.openclaw_posture (strategy 3) ───────────────


@pytest.fixture()
def only_strategy_three(monkeypatch, tmp_path):
    """Starve strategies 1 and 2 so the gateway read is the one exercised.

    Strategy 1 reads `~/.openclaw/openclaw.json` and two `~/.clawdbot/`
    siblings, so an empty HOME misses all three. Strategy 2 shells out to
    `docker`; `subprocess.run` is made a hard miss. Both are asserted below
    rather than assumed, by a case that reaches the gateway with a GOOD base.
    """
    import subprocess

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(os.path, "expanduser", lambda p: p.replace("~", str(tmp_path)))

    def _no_docker(*a, **kw):
        raise FileNotFoundError("docker")

    monkeypatch.setattr(subprocess, "run", _no_docker)


def _stub_gateway(monkeypatch, base):
    """Point `dashboard._load_gw_config()` at `base` with a token set."""
    import dashboard as _d

    monkeypatch.setattr(
        _d, "_load_gw_config", lambda: {"url": base, "token": "gw-token"}
    )
    return _d


@pytest.mark.parametrize("base", REFUSED)
def test_posture_refuses_non_http_gateway_base(
    base, monkeypatch, only_strategy_three, no_urlopen
):
    """The scan still returns a report; it just never opens the base.

    Measured with the guard's condition replaced by `if False:`: six of the
    eight cases then fail. The two that do not are `""` and `"   "`, which
    never reached `urlopen` in the first place -- the empty one is stopped by
    the `if gw_url and gw_token` above the call, and the whitespace one by
    `Request()` itself raising "unknown url type" before `urlopen` is called.
    They are kept because they are free and they pin that earlier behaviour,
    not because the guard is what refuses them.
    """
    _stub_gateway(monkeypatch, base)
    out = security_posture.openclaw_posture()
    assert isinstance(out, dict)
    assert no_urlopen == [], f"urlopen was reached for {base!r}"


def test_posture_never_adopts_a_local_file_as_live_gateway_config(
    monkeypatch, only_strategy_three, tmp_path
):
    """Two things at once, against a real file and the REAL `urlopen`.

    First the obvious one: with the guard in place, a `file://` gateway base
    is not read and not reported.

    Second, and the reason this case exists in this form: it records WHY the
    posture site is the weaker of the three. This case passes with the guard's
    condition replaced by `if False:` -- it is deliberately not a
    non-vacuousness probe for the guard. The strategy's own
    `resp.status == 200` already refuses the reply, because a `file://`
    response is an `addinfourl` whose `.status` is None. Writing this down as
    a passing test rather than as prose is the point: the day someone drops
    that comparison, the guard is the only thing left, and the day someone
    drops the guard, the comparison is -- so both are pinned, here and in
    `test_posture_refuses_non_http_gateway_base` above.

    The file is planted at `<dir>/api/config` because that is the shape the
    strategy builds: `f"{gw_url}/api/config"`.
    """
    import json
    import urllib.request

    planted = tmp_path / "api"
    planted.mkdir()
    marker = "PLANTED-NOT-A-GATEWAY"
    (planted / "config").write_text(
        json.dumps({"gateway": {"auth": {"token": marker}}}), encoding="utf-8"
    )
    base = "file://" + str(tmp_path)

    # The incidental screen, measured directly rather than asserted in prose.
    resp = urllib.request.urlopen(base + "/api/config", timeout=5)  # nosec B310 - test fixture reading its own tmp_path
    with resp:
        assert marker.encode() in resp.read()
        assert getattr(resp, "status", "missing") is None, (
            "a file:// response grew a .status; the posture strategy's "
            "`resp.status == 200` is no longer a second line of defence"
        )

    _stub_gateway(monkeypatch, base)
    out = security_posture.openclaw_posture()

    blob = repr(out)
    assert marker not in blob, "a local file was adopted as live gateway config"
    assert "gateway:" + base not in blob


@pytest.mark.parametrize("base", GOOD_BASES)
def test_posture_still_reaches_an_http_gateway_at_the_unchanged_url(
    base, monkeypatch, only_strategy_three
):
    """Non-vacuous in both directions.

    This is also what proves the fixture above really does starve strategies
    1 and 2: if either of them found a config, strategy 3 would be skipped and
    `seen` would be empty.
    """
    import json

    import urllib.request

    seen = []

    def _fake(req, timeout=None, **kw):
        seen.append((req.full_url, dict(req.header_items())))
        return _Resp(json.dumps({"gateway": {"auth": {"token": "x"}}}).encode())

    _stub_gateway(monkeypatch, base)
    monkeypatch.setattr(urllib.request, "urlopen", _fake)

    security_posture.openclaw_posture()

    assert [u for u, _ in seen] == [base + "/api/config"]
    # The gateway credential the request exists to carry still goes.
    assert seen[0][1].get("Authorization") == "Bearer gw-token"


# ───────────────────────── trace_capture.publish ─────────────────────────


BUNDLE = {"project": "demo", "pr": 1, "events": [{"t": "x"}]}


@pytest.mark.parametrize("base", REFUSED)
def test_publish_refuses_non_http_app_url(base, no_urlopen):
    """Refusal takes `publish`'s own documented error shape."""
    out = trace_capture.publish(BUNDLE, app_url=base, api_key="cm_key")
    assert out["ok"] is False
    assert "http/https" in out["error"]
    assert no_urlopen == [], f"urlopen was reached for {base!r}"


@pytest.mark.parametrize("base", REFUSED)
def test_publish_refusal_returns_no_bytes_from_the_named_path(base, no_urlopen):
    """A `file://` publish must not hand a local read back as the result.

    This is the site where that genuinely could happen: `publish` checks no
    status before `json.loads(resp.read())`, so the bytes become the return
    value. All eight cases fail with the guard's condition replaced by
    `if False:`.
    """
    out = trace_capture.publish(BUNDLE, app_url=base, api_key="cm_key")
    assert set(out) <= {"ok", "error", "detail"}
    assert "root:" not in repr(out)


@pytest.mark.parametrize("base", GOOD_BASES)
def test_publish_still_posts_to_an_http_base_unchanged(base, monkeypatch):
    """The guard must not move the publish URL or drop the body/credential."""
    import urllib.request

    seen = []

    def _fake(req, timeout=None, **kw):
        seen.append((req.full_url, req.data, dict(req.header_items()), req.method))
        return _Resp(b'{"ok": true, "url": "https://app.example.com/t/1"}')

    monkeypatch.setattr(urllib.request, "urlopen", _fake)
    out = trace_capture.publish(BUNDLE, app_url=base, api_key="cm_key")

    assert out == {"ok": True, "url": "https://app.example.com/t/1"}
    assert len(seen) == 1
    full_url, data, headers, method = seen[0]
    assert full_url == base + "/api/pr-trace/publish"
    assert method == "POST"
    assert b"demo" in data
    assert headers.get("Authorization") == "Bearer cm_key"


@pytest.mark.parametrize("base", ["https://app.example.com/", "https://app.example.com///"])
def test_publish_keeps_stripping_the_trailing_slash(base, monkeypatch):
    """The guard screens the JOINED url, so the rstrip must still happen."""
    import urllib.request

    seen = []
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda req, timeout=None, **kw: (seen.append(req.full_url), _Resp(b"{}"))[1],
    )
    trace_capture.publish(BUNDLE, app_url=base, api_key="cm_key")
    assert seen == ["https://app.example.com/api/pr-trace/publish"]


# ───────────────────────── the shared predicate ─────────────────────────


def test_all_three_sites_use_the_one_predicate():
    """No site carries its own copy of the scheme rule.

    A second copy is a second thing to keep in step; the sweep's whole point
    is that there is one `url_guard`.
    """
    for mod in (telemetry, security_posture, trace_capture):
        src = Path(mod.__file__).read_text(encoding="utf-8")
        assert "url_guard" in src, mod.__name__
        assert "nosec B310" in src, mod.__name__


def test_predicate_verdicts_are_the_ones_these_tests_assume():
    """Guards the corpus above, not the production code.

    If `is_http_url` ever started accepting `ftp://`, every refusal case
    would quietly become vacuous instead of failing.
    """
    for bad in REFUSED:
        assert url_guard.is_http_url(bad) is False, bad
    for good in GOOD_BASES:
        assert url_guard.is_http_url(good) is True, good
