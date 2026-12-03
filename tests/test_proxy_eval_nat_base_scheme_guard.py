"""Three remaining configured outbound bases are screened before the request.

bandit's **B310** asks whether an ``urlopen`` could be handed a scheme it did
not expect. #6831's read split the remaining sites into two classes -- scheme
pinned at the call site (declared by #6833) and "base or URL comes from a
caller or config" -- and #6834's handoff named what was left in the second
class. This file is the read for three of them, the three whose base reaches
``urlopen`` from operator configuration:

* ``clawmetry.proxy._get_upstream_url`` -> ``<ProviderConfig.base_url><path>``.
  Loaded from ``~/.clawmetry/proxy.json`` and PATCHable at runtime through
  ``/proxy/config``. Screened in the BUILDER, not at the two ``urlopen``
  calls, because the streaming and non-streaming forwards both take their URL
  from it.
* ``clawmetry.eval_runner._judge_request`` with ``provider="custom"`` ->
  ``<base>/chat/completions``, where ``base`` is the ``base_url`` argument
  else ``judge_base_url()`` (``CLAWMETRY_JUDGE_BASE_URL``, else the
  dashboard-saved ``custom_base_url``). The other three providers in that
  function build their URL from a literal ``https://``.
* ``clawmetry_nat.exporter.ClawMetryNATExporter`` -> ``<self.url>/api/ingest``,
  where ``self.url`` is the ``clawmetry_url`` argument else ``CLAWMETRY_URL``.

Why a body does not save them: ``urlopen`` serves a ``file://`` URL **even
when the Request carries a ``data=`` body** -- the body is discarded and the
named path read instead. So a configured non-HTTP base does not make these
calls fail, it makes them answer.

What the answer DECIDES is why the first two are guards and not ``nosec``
declarations, and the three are not the same severity:

* **The proxy is the strong one.** ``_forward_non_streaming`` returns
  ``resp.read()`` to the agent as the model's reply, and the streaming
  generator yields those bytes straight through. A local file would be
  answering the agent's model call.
* **The judge is the same shape.** ``_judge_http_post_json`` RETURNS the
  parsed response and that response is the verdict on a session, so an
  unscreened base does not fail the judge -- it makes a local file the score.
  Note this is the stdlib FALLBACK path: the function prefers ``httpx`` when
  it is installed, and httpx has no ``file://`` transport. httpx is not a
  clawmetry dependency, so on the daemon's own venv the fallback is the path
  that runs.
* **The NAT exporter is an open, not a wrong answer.** It only logs
  ``resp.status``, so nothing downstream is corrupted; what an unscreened
  base buys is a ``file://`` read, or a DNS lookup plus an FTP login against
  a host of the configurer's choosing, on every flush.

Not an exfiltration at any of the three: ``urllib``'s FTP handler ignores
``req.data`` entirely and always ends in ``retrfile``, never a ``STOR``, and
neither non-HTTP scheme carries the body or the headers anywhere. So the
credential on these requests (the upstream ``x-api-key`` / bearer, the
exporter's ``X-Api-Key``) does not leave with them.

Each refusal case asserts nothing reached ``urlopen``, because that is the
only property the guard buys, and each has a positive case asserting an
``http(s)`` base still takes the identical path -- a guard that refuses
everything reads to a user as "no data", which is a different bug.
"""

import json
import sys

import pytest

from clawmetry.url_guard import is_http_url

# Schemes urlopen will actually act on and which these guards must refuse,
# plus the shapes that name no receiver at all.
REFUSED_BASES = [
    "file:///etc/passwd",
    "file://localhost/etc",
    "ftp://example.invalid",
    "ftps://example.invalid",
    "gopher://example.invalid",
    "not-a-url",
    "http:///no-host",
]

ACCEPTED_BASES = [
    "http://127.0.0.1:9",
    "https://api.example.invalid",
    "http://example.invalid:8080/v1",
]


def _trap(monkeypatch, module, attr="urlopen"):
    """Replace an urlopen with a recorder, undone when the test ends.

    Records into a list rather than only raising: every one of these three
    call sites sits under a broad ``except Exception``, which would swallow a
    raised sentinel and let the test pass for the wrong reason -- the file WAS
    opened and the exception merely absorbed.

    Goes through ``monkeypatch`` rather than a plain ``setattr`` because two
    of these traps patch ``urllib.request`` itself, which is process-global:
    an unrestored one would follow this file into whatever runs next in the
    same session and fail it for a reason that is not in its own code.
    """
    calls = []

    def _fake(*a, **k):
        calls.append(a)
        raise AssertionError("urlopen must not be reached")

    monkeypatch.setattr(module, attr, _fake)
    return calls


# --------------------------------------------------------------------------
# clawmetry/proxy.py — the builder both forwards share
# --------------------------------------------------------------------------

def _proxy_app(monkeypatch, base_url):
    """A proxy app whose anthropic upstream base is ``base_url``."""
    from clawmetry import proxy as _proxy

    cfg = _proxy.ProxyConfig()
    cfg.providers = {
        "anthropic": _proxy.ProviderConfig(
            api_key_env="ANTHROPIC_API_KEY", base_url=base_url
        ),
    }
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    return _proxy, cfg


@pytest.mark.parametrize("base", REFUSED_BASES)
def test_proxy_upstream_builder_refuses_non_http_base(monkeypatch, base):
    """A configured non-http(s) upstream never reaches urlopen."""
    _proxy, cfg = _proxy_app(monkeypatch, base)
    calls = _trap(monkeypatch, _proxy)
    app = _proxy.create_proxy_app(cfg)
    client = app.test_client()
    resp = client.post(
        "/v1/messages",
        json={"model": "claude-3-5-sonnet", "messages": [], "stream": False},
        headers={"x-api-key": "sk-ant-test"},
    )
    # The refusal shape is this builder's existing one for an unusable base,
    # so it is not a new failure mode: a ValueError out of the Flask view.
    assert resp.status_code >= 400
    assert calls == [], f"urlopen was reached with base {base!r}"


@pytest.mark.parametrize("base", REFUSED_BASES)
def test_proxy_streaming_forward_refuses_non_http_base(monkeypatch, base):
    """The streaming path shares the builder, so it inherits the refusal."""
    _proxy, cfg = _proxy_app(monkeypatch, base)
    calls = _trap(monkeypatch, _proxy)
    app = _proxy.create_proxy_app(cfg)
    client = app.test_client()
    resp = client.post(
        "/v1/messages",
        json={"model": "claude-3-5-sonnet", "messages": [], "stream": True},
        headers={"x-api-key": "sk-ant-test"},
    )
    resp.get_data()
    assert calls == [], f"urlopen was reached with base {base!r}"


@pytest.mark.parametrize("base", ACCEPTED_BASES)
def test_proxy_upstream_builder_keeps_http_bases_and_path(monkeypatch, base):
    """An http(s) base is unchanged: same URL, same path composition."""
    _proxy, cfg = _proxy_app(monkeypatch, base)
    seen = {}

    class _Resp:
        status = 200

        def __init__(self):
            self.headers = {"Content-Type": "application/json"}

        def read(self):
            return b'{"ok": true}'

    def _fake(req, timeout=None):
        seen["url"] = req.full_url
        seen["body"] = req.data
        seen["headers"] = dict(req.headers)
        return _Resp()

    monkeypatch.setattr(_proxy, "urlopen", _fake)
    app = _proxy.create_proxy_app(cfg)
    client = app.test_client()
    client.post(
        "/v1/messages",
        json={"model": "claude-3-5-sonnet", "messages": [], "stream": False},
        headers={"x-api-key": "sk-ant-test"},
    )
    assert seen, "the guard refused an http(s) base"
    assert seen["url"].startswith(base.rstrip("/")), seen["url"]
    # The guard must not drop the body or the upstream credential.
    assert seen["body"], "request body was dropped"
    assert any(k.lower() == "x-api-key" for k in seen["headers"]), seen["headers"]


# --------------------------------------------------------------------------
# clawmetry/eval_runner.py — the custom judge base
# --------------------------------------------------------------------------

@pytest.mark.parametrize("base", [b for b in REFUSED_BASES])
def test_custom_judge_base_refuses_non_http(monkeypatch, base):
    """A configured custom judge base that is not http(s) never opens."""
    import urllib.request as _ur

    from clawmetry import eval_runner as er

    calls = _trap(monkeypatch, _ur)
    monkeypatch.setattr(er, "judge_base_url", lambda: base)
    with pytest.raises(RuntimeError):
        er._judge_request("custom", "m", "p", api_key="", base_url=base)
    assert calls == [], f"urlopen was reached with base {base!r}"


def test_custom_judge_base_empty_still_raises_the_original_error(monkeypatch):
    """An unset base keeps its own pre-existing message, not the new one.

    Honestly vacuous as a guard test and recorded as such: the ``if not base``
    above the guard is what refuses this, and the case is kept to pin that
    earlier behaviour rather than to exercise the screen.
    """
    from clawmetry import eval_runner as er

    monkeypatch.setattr(er, "judge_base_url", lambda: "")
    with pytest.raises(RuntimeError, match="no base URL configured"):
        er._judge_request("custom", "m", "p", api_key="", base_url="")


@pytest.mark.parametrize("base", ACCEPTED_BASES)
def test_custom_judge_base_http_is_unchanged(monkeypatch, base):
    """An http(s) base still composes /chat/completions and keeps the key."""
    from clawmetry import eval_runner as er

    seen = {}

    def _fake_post(url, payload, headers, timeout):
        seen["url"] = url
        seen["headers"] = headers
        return {"choices": [{"message": {"content": "7"}}]}

    monkeypatch.setattr(er, "_judge_http_post_json", _fake_post)
    monkeypatch.setattr(er, "judge_base_url", lambda: base)
    er._judge_request("custom", "m", "p", api_key="k", base_url=base)
    assert seen["url"] == base.rstrip("/") + "/chat/completions"
    assert seen["headers"].get("Authorization") == "Bearer k"


def test_literal_judge_providers_are_untouched(monkeypatch):
    """The three literal-URL providers are not routed through the guard."""
    from clawmetry import eval_runner as er

    urls = []
    monkeypatch.setattr(
        er, "_judge_http_post_json",
        lambda url, payload, headers, timeout: urls.append(url) or {"content": []},
    )
    er._judge_request("anthropic", "m", "p", api_key="k")
    er._judge_request("openai", "m", "p", api_key="k")
    er._judge_request("openrouter", "m", "p", api_key="k")
    assert all(u.startswith("https://") for u in urls), urls
    assert len(urls) == 3


# --------------------------------------------------------------------------
# integrations/nat — the exporter's own copy of the predicate
# --------------------------------------------------------------------------

def _nat_exporter_module():
    """Import clawmetry_nat.exporter from the integrations tree.

    The package is installed separately (``integrations/nat``) and is not on
    the path for this repo's test run, so it is loaded by path here rather
    than skipped: a guard nothing runs is a guard that does not hold.
    """
    import importlib.util
    import pathlib

    root = pathlib.Path(__file__).resolve().parent.parent / "integrations" / "nat"
    if not (root / "clawmetry_nat" / "exporter.py").exists():
        pytest.skip("integrations/nat not present")
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    # The module imports `.mapper`, so it has to be loaded as part of its
    # package rather than as a lone file.
    import importlib
    return importlib.import_module("clawmetry_nat.exporter")


@pytest.mark.parametrize("base", [b for b in REFUSED_BASES if b])
def test_nat_exporter_drops_non_http_base(monkeypatch, tmp_path, base):
    """A non-http(s) CLAWMETRY_URL degrades to JSONL with the events kept."""
    mod = _nat_exporter_module()
    calls = _trap(monkeypatch, mod.urllib.request)
    exp = mod.ClawMetryNATExporter(
        clawmetry_url=base, api_key="k", jsonl_dir=str(tmp_path)
    )
    try:
        assert exp.url == "", f"base {base!r} survived into self.url"
        # _send routes on `self.api_key and self.url`, so an emptied url is
        # what makes the JSONL fallback -- not the absence of a key.
        exp._send([{"type": "test"}])
        written = list(tmp_path.glob("*.jsonl"))
        assert written, "events were dropped instead of written to JSONL"
        assert calls == [], f"urlopen was reached with base {base!r}"
    finally:
        exp._closed = True


@pytest.mark.parametrize("base", ACCEPTED_BASES)
def test_nat_exporter_keeps_http_base(monkeypatch, tmp_path, base):
    """An http(s) base is kept verbatim and still POSTs with its key."""
    mod = _nat_exporter_module()
    seen = {}

    class _Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def _fake(req, timeout=None):
        seen["url"] = req.full_url
        seen["body"] = req.data
        seen["headers"] = dict(req.headers)
        return _Resp()

    monkeypatch.setattr(mod.urllib.request, "urlopen", _fake)
    exp = mod.ClawMetryNATExporter(
        clawmetry_url=base, api_key="k", jsonl_dir=str(tmp_path)
    )
    try:
        assert exp.url == base.rstrip("/")
        exp._send([{"type": "test"}])
        assert seen["url"] == base.rstrip("/") + "/api/ingest"
        assert json.loads(seen["body"])["source"] == "nat"
        assert any(k.lower() == "x-api-key" for k in seen["headers"])
    finally:
        exp._closed = True


def test_nat_startup_mode_matches_where_events_actually_go(tmp_path, caplog):
    """The startup line must not announce HTTP for a base that was refused.

    ``_send`` routes on ``self.api_key and self.url``, so a refused base
    sends events to JSONL even with a key configured. The startup log is the
    one place an operator looks to confirm where their telemetry went, so it
    is routed on the same condition rather than on the key alone.
    """
    import logging

    mod = _nat_exporter_module()
    with caplog.at_level(logging.INFO, logger="clawmetry-nat"):
        exp = mod.ClawMetryNATExporter(
            clawmetry_url="file:///etc", api_key="k", jsonl_dir=str(tmp_path)
        )
    try:
        text = caplog.text
        assert "JSONL" in text, text
        assert "mode=HTTP" not in text, text
    finally:
        exp._closed = True


def test_nat_local_predicate_agrees_with_url_guard():
    """The duplicated predicate must not drift from the canonical one.

    ``clawmetry.url_guard.is_http_url`` is the canonical copy; the exporter
    carries its own because its package declares no dependencies. This is the
    test that notices if the two stop agreeing.
    """
    mod = _nat_exporter_module()
    for case in REFUSED_BASES + ACCEPTED_BASES + ["", "   ", None]:
        assert mod._is_http_url(case) == is_http_url(case), case
