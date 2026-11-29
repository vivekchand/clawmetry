"""The two adapter urlopen sites that build a URL from ``OLLAMA_HOST`` screen it.

``urllib.request.urlopen`` opens ``file://`` and ``ftp://`` as well as HTTP.
``clawmetry/url_guard.py`` has carried that rule since #6325;
``tests/test_webhook_scheme_guard.py`` holds the three webhook dispatch paths
to it, #6741 extended it to the seven ``routes/`` sites and #6743 to the eight
``clawmetry/cli.py`` sites whose base resolves from configuration.

Two ``urlopen`` sites in ``clawmetry/adapters/`` were outside that guard, and
both build their URL from an environment variable rather than from a literal:

  * ``clawmetry/adapters/nemo.py`` resolves ``OLLAMA_HOST`` and fetches
    ``<host>/api/tags`` for the NemoClaw local-inference model roster. Its
    resolver prefixes ``http://`` only when the value carries no ``://`` at
    all, so ``file:///etc/passwd`` is handed through exactly as given.
  * ``clawmetry/adapters/openclaw.py`` resolves
    ``OLLAMA_HOST_DOCKER_INTERNAL`` / ``OLLAMA_LOCALHOST`` and fetches the
    same path for the OpenClaw ``ollamaModels`` roster. Its resolver prefixes
    ``http://`` only when the value does not already start with ``http``, so
    ``ftp://`` and ``gopher://`` values survive as given.

Written against the ADAPTER FUNCTIONS rather than against ``is_http_url``, for
the reason ``tests/test_webhook_scheme_guard.py`` gives: the gap was never
that the predicate was wrong, it was that nothing invoked it. A test that only
exercised the predicate would still pass on the day someone drops the call.
"""

from __future__ import annotations

import urllib.request

import pytest

from clawmetry.adapters import nemo as nemo_adapter
from clawmetry.adapters import openclaw as openclaw_adapter

# Schemes urlopen will happily open. Each carries "://" so that it survives
# both resolvers unchanged and actually reaches the guarded call site.
BAD_SCHEME_URLS = [
    "file:///etc/passwd",
    "file://localhost/etc/passwd",
    "ftp://example.invalid/x",
    "gopher://example.invalid/1",
    "ftps://example.invalid/x",
]

# Values that are not a usable http(s) receiver either, but which only the
# function taking a host ARGUMENT can be handed directly.
BAD_HOST_VALUES = BAD_SCHEME_URLS + [
    "",
    "   ",
    "http:///no-host",
    "https:///no-host",
]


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
# clawmetry/adapters/nemo.py -- NemoClaw local-inference model roster
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bad", BAD_SCHEME_URLS)
def test_nemo_roster_refuses_non_http_ollama_host(bad, monkeypatch, no_urlopen):
    monkeypatch.setenv("OLLAMA_HOST", bad)
    out = nemo_adapter._read_nemoclaw_ollama_inference()
    assert no_urlopen == [], "a non-http OLLAMA_HOST reached urlopen"
    # The refusal takes the shape an unreachable host already takes: the host
    # and its mode are still reported, the roster is simply absent.
    assert out["ollama_host"] == bad
    assert out["ollama_host_mode"] == "explicit"
    assert "ollama_local_models" not in out


def test_nemo_roster_never_raises_on_non_http_host(monkeypatch, no_urlopen):
    monkeypatch.setenv("OLLAMA_HOST", "file:///etc/passwd")
    assert isinstance(nemo_adapter._read_nemoclaw_ollama_inference(), dict)


def test_nemo_roster_still_fetches_an_http_host(monkeypatch, record_urlopen):
    monkeypatch.setenv("OLLAMA_HOST", "http://ollama.invalid:11434")
    nemo_adapter._read_nemoclaw_ollama_inference()
    assert record_urlopen == ["http://ollama.invalid:11434/api/tags"]


def test_nemo_roster_still_fetches_an_https_host(monkeypatch, record_urlopen):
    monkeypatch.setenv("OLLAMA_HOST", "https://ollama.invalid")
    nemo_adapter._read_nemoclaw_ollama_inference()
    assert record_urlopen == ["https://ollama.invalid/api/tags"]


def test_nemo_roster_still_fetches_a_bare_host_the_resolver_prefixes(
    monkeypatch, record_urlopen
):
    """A value with no scheme at all is still prefixed and still fetched."""
    monkeypatch.setenv("OLLAMA_HOST", "ollama.invalid:11434")
    nemo_adapter._read_nemoclaw_ollama_inference()
    assert record_urlopen == ["http://ollama.invalid:11434/api/tags"]


def test_nemo_roster_still_fetches_the_unoverridden_default(
    monkeypatch, record_urlopen
):
    """No override: both fallback defaults are literals and must keep working.

    Which of the two is chosen depends on whether the process looks
    containerised, which this test deliberately does not pin -- the point is
    that neither is refused.
    """
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    nemo_adapter._read_nemoclaw_ollama_inference()
    assert record_urlopen == [
        nemo_adapter._resolve_ollama_host()[0] + "/api/tags"
    ]
    assert record_urlopen[0].startswith("http://")


# ---------------------------------------------------------------------------
# clawmetry/adapters/openclaw.py -- OpenClaw ollamaModels roster
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bad", BAD_HOST_VALUES)
def test_openclaw_model_list_refuses_non_http_host(bad, no_urlopen):
    assert openclaw_adapter._list_ollama_models(bad) == []
    assert no_urlopen == [], "a non-http host reached urlopen"


@pytest.mark.parametrize("bad", BAD_SCHEME_URLS)
def test_openclaw_resolver_never_hands_on_a_non_http_scheme(bad, monkeypatch):
    """Pins why the openclaw guard is defence in depth rather than a live fix.

    ``_resolve_ollama_host`` prefixes ``http://`` to anything that does not
    already start with ``http``, so a ``file://`` or ``ftp://`` value comes
    back wrapped -- a nonsense HTTP request, but an HTTP one. The shipped
    resolver therefore never reaches the guard. The guard is still at the
    call site, because ``_list_ollama_models`` takes its host as an argument
    and nothing about its signature says the caller must be that resolver.
    If this assertion ever fails, the guard above is what stops the
    regression.
    """
    monkeypatch.setenv("OLLAMA_HOST_DOCKER_INTERNAL", bad)
    host = openclaw_adapter._resolve_ollama_host()
    assert host.startswith("http://") or host.startswith("https://")


def test_openclaw_model_list_refusal_skips_the_cli_fallback(monkeypatch, no_urlopen):
    """A non-HTTP host must not reach the loopback-only `ollama list` fallback."""
    import subprocess

    def _boom(*a, **k):
        raise AssertionError("the CLI fallback ran for a rejected host")

    monkeypatch.setattr(subprocess, "run", _boom)
    assert openclaw_adapter._list_ollama_models("file:///etc/passwd") == []


def test_openclaw_model_list_still_fetches_an_http_host(record_urlopen):
    openclaw_adapter._list_ollama_models("http://ollama.invalid:11434")
    assert record_urlopen == ["http://ollama.invalid:11434/api/tags"]


def test_openclaw_model_list_still_fetches_an_https_host(record_urlopen):
    openclaw_adapter._list_ollama_models("https://ollama.invalid")
    assert record_urlopen == ["https://ollama.invalid/api/tags"]


def test_openclaw_model_list_still_fetches_loopback_default(
    monkeypatch, record_urlopen
):
    monkeypatch.delenv("OLLAMA_HOST_DOCKER_INTERNAL", raising=False)
    monkeypatch.delenv("OLLAMA_LOCALHOST", raising=False)
    host = openclaw_adapter._resolve_ollama_host()
    assert host == "http://localhost:11434"
    openclaw_adapter._list_ollama_models(host)
    assert record_urlopen == ["http://localhost:11434/api/tags"]
