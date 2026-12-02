"""The three local-intake POSTs that build a URL from configuration screen it.

``urllib.request.urlopen`` opens ``file://`` and ``ftp://`` as well as HTTP,
and -- the part that matters here -- it serves a ``file://`` URL even when the
``Request`` carries a ``data=`` body. A POST to a ``file://`` base therefore
READS that path and returns a response, so the caller's "did it deliver?"
check answers yes. ``clawmetry/url_guard.py`` has carried that rule since
#6325; ``tests/test_webhook_scheme_guard.py`` holds the webhook dispatch paths
to it, and #6741 / #6743 / #6744 / #6796 extended it to the ``routes/``,
``clawmetry/cli.py``, adapter and ingest-base sites.

Three ``urlopen`` sites that POST to the LOCAL DASHBOARD were outside that
guard, and none of them takes its base from a literal:

  * ``clawmetry.hooks_claude_code.post_lifecycle`` posts typed lifecycle
    events to ``/api/hooks/claude-code/lifecycle``. Its base is the ``base``
    argument or ``_dashboard_base()``, which reads ``CLAWMETRY_URL`` and
    ``~/.clawmetry/server.json``.
  * ``clawmetry.attention_hook.attention_main`` posts the runtime's own hook
    payload to ``/api/hooks/attention``. Its base is the ``--base`` flag or
    ``claude_code_gate.dashboard_base()``, which reads
    ``CLAWMETRY_DASHBOARD_BASE`` and ``~/.clawmetry/server.json``.
  * ``clawmetry.cli_cmds.selfevolve._record_paywall_event`` posts a paywall
    beacon to ``/api/paywall/event``. Its base is ``CLAWMETRY_URL``.

All three are fire-and-forget: each already drops a POST it cannot deliver
(``False``, exit ``0``, and a swallowed exception respectively), so refusing a
non-HTTP base takes a shape each caller already handles. That is what makes
the guard safe to apply here rather than needing an operator switch.

Written against the THREE FUNCTIONS rather than against ``is_http_url``, for
the reason ``tests/test_webhook_scheme_guard.py`` gives: the gap was never
that the predicate was wrong, it was that nothing invoked it. A test that only
exercised the predicate would still pass on the day someone drops the call.
"""

from __future__ import annotations

import io
import sys
import urllib.request

import pytest

from clawmetry import attention_hook, hooks_claude_code
from clawmetry.cli_cmds import selfevolve

# Schemes urlopen will happily open. Each is passed through to the call site
# unchanged, so each actually reaches the guard.
BAD_SCHEME_URLS = [
    "file:///etc/passwd",
    "file://localhost/etc/passwd",
    "ftp://example.invalid/x",
    "gopher://example.invalid/1",
    "ftps://example.invalid/x",
]

# Not a usable http(s) receiver either, and reachable because all three take
# the base as configuration rather than as a host.
BAD_BASE_VALUES = BAD_SCHEME_URLS + [
    "",
    "   ",
    "http:///no-host",
    "https:///no-host",
]

# ``post_lifecycle(events, base="")`` is NOT a bad base: the empty string is
# how a caller says "discover it", and `base or _dashboard_base()` then
# resolves the configured one. So the empty string is asserted separately
# (test_post_lifecycle_empty_base_still_discovers) and excluded here, while
# the discovered-base test below keeps it -- there it means the resolver
# produced nothing, which IS a base this must refuse to post to.
BAD_CALLER_BASES = [v for v in BAD_BASE_VALUES if v != ""]

LIFECYCLE_EVENTS = [{"event_type": "session_start", "session_id": "s1"}]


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
def hook_stdin(monkeypatch):
    """attention_main reads the runtime payload from stdin."""
    def _set(text='{"session_id": "s1"}'):
        monkeypatch.setattr(sys, "stdin", io.StringIO(text))
    _set()
    return _set


# ---------------------------------------------------------------------------
# hooks_claude_code.post_lifecycle -- /api/hooks/claude-code/lifecycle
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bad", BAD_CALLER_BASES)
def test_post_lifecycle_refuses_non_http_base(bad, no_urlopen):
    assert hooks_claude_code.post_lifecycle(LIFECYCLE_EVENTS, base=bad) is False
    assert no_urlopen == [], "a non-http base reached urlopen"


def test_post_lifecycle_empty_base_still_discovers(monkeypatch, record_urlopen):
    """An empty base means "discover it" and must keep doing so."""
    monkeypatch.setattr(
        hooks_claude_code, "_dashboard_base", lambda: "http://127.0.0.1:9999"
    )
    hooks_claude_code.post_lifecycle(LIFECYCLE_EVENTS, base="")
    assert record_urlopen == [
        "http://127.0.0.1:9999/api/hooks/claude-code/lifecycle"
    ]


@pytest.mark.parametrize("bad", BAD_BASE_VALUES)
def test_post_lifecycle_refuses_non_http_discovered_base(bad, monkeypatch, no_urlopen):
    """The same refusal when the base comes from configuration, not the caller."""
    monkeypatch.setattr(hooks_claude_code, "_dashboard_base", lambda: bad)
    assert hooks_claude_code.post_lifecycle(LIFECYCLE_EVENTS) is False
    assert no_urlopen == []


def test_post_lifecycle_still_posts_to_an_http_base(record_urlopen):
    hooks_claude_code.post_lifecycle(LIFECYCLE_EVENTS, base="http://127.0.0.1:8900")
    assert record_urlopen == [
        "http://127.0.0.1:8900/api/hooks/claude-code/lifecycle"
    ]


def test_post_lifecycle_still_posts_to_an_https_base(record_urlopen):
    hooks_claude_code.post_lifecycle(LIFECYCLE_EVENTS, base="https://node.invalid")
    assert record_urlopen == ["https://node.invalid/api/hooks/claude-code/lifecycle"]


# ---------------------------------------------------------------------------
# attention_hook.attention_main -- /api/hooks/attention
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bad", BAD_SCHEME_URLS)
def test_attention_refuses_non_http_base(bad, hook_stdin, no_urlopen):
    hook_stdin()
    assert attention_main_exit(bad) == 0
    assert no_urlopen == [], "a non-http --base reached urlopen"


def attention_main_exit(base: str) -> int:
    return attention_hook.attention_main(
        ["--runtime", "qwen_code", "--base", base]
    )


def test_attention_never_reports_failure_on_non_http_base(hook_stdin, no_urlopen):
    """The hook's hard contract: ALWAYS exit 0, whatever the base is."""
    for bad in BAD_SCHEME_URLS:
        hook_stdin()
        assert attention_main_exit(bad) == 0


def test_attention_refuses_non_http_discovered_base(hook_stdin, no_urlopen, monkeypatch):
    """With no --base, the discovered base is screened the same way."""
    import clawmetry.claude_code_gate as gate
    monkeypatch.setattr(gate, "dashboard_base", lambda: "file:///etc/passwd")
    hook_stdin()
    assert attention_hook.attention_main(["--runtime", "qwen_code"]) == 0
    assert no_urlopen == []


def test_attention_still_posts_to_an_http_base(hook_stdin, record_urlopen):
    hook_stdin()
    assert attention_main_exit("http://127.0.0.1:8900") == 0
    assert record_urlopen == [
        "http://127.0.0.1:8900/api/hooks/attention?runtime=qwen_code&event=waiting"
    ]


def test_attention_still_posts_to_an_https_base(hook_stdin, record_urlopen):
    hook_stdin()
    assert attention_main_exit("https://node.invalid") == 0
    assert record_urlopen == [
        "https://node.invalid/api/hooks/attention?runtime=qwen_code&event=waiting"
    ]


# ---------------------------------------------------------------------------
# cli_cmds.selfevolve._record_paywall_event -- /api/paywall/event
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bad", BAD_SCHEME_URLS)
def test_paywall_event_refuses_non_http_base(bad, monkeypatch, no_urlopen):
    monkeypatch.setenv("CLAWMETRY_URL", bad)
    selfevolve._record_paywall_event("analyze")
    assert no_urlopen == [], "a non-http CLAWMETRY_URL reached urlopen"


def test_paywall_event_never_raises_on_non_http_base(monkeypatch, no_urlopen):
    monkeypatch.setenv("CLAWMETRY_URL", "file:///etc/passwd")
    assert selfevolve._record_paywall_event("analyze") is None


def test_paywall_event_still_posts_to_an_http_base(monkeypatch, record_urlopen):
    monkeypatch.setenv("CLAWMETRY_URL", "http://127.0.0.1:8900")
    selfevolve._record_paywall_event("analyze")
    assert record_urlopen == ["http://127.0.0.1:8900/api/paywall/event"]


def test_paywall_event_still_posts_to_an_https_base(monkeypatch, record_urlopen):
    monkeypatch.setenv("CLAWMETRY_URL", "https://node.invalid")
    selfevolve._record_paywall_event("analyze")
    assert record_urlopen == ["https://node.invalid/api/paywall/event"]
