"""SDK capture recognises OpenAI-compatible endpoints (P-048).

A chat completion to ``platform.openinfer.io`` was recorded as a plain
external call with no model or tokens. Calls go through the real patched
``requests`` session with an inert adapter: no network, and so no claim about
a live vendor. The httpx half is in ``test_sdk_usage_accounting_httpx.py``.
"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from clawmetry import interceptor_endpoints as endpoints  # noqa: E402

from sdk_usage_streams import CHAT_STREAM  # noqa: E402
from test_sdk_usage_accounting import _post, _requests_session, events  # noqa: E402,F401

OPENINFER = "https://platform.openinfer.io/v1/chat/completions"
REPLY = json.dumps({"model": "llama-3.3-70b", "usage": {
    "prompt_tokens": 310, "completion_tokens": 42}}).encode()


def _all_events():
    path = os.path.join(os.environ["CLAWMETRY_HOME"], "intercepted.jsonl")
    if not os.path.isfile(path):
        return []
    with open(path, encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


# ── the contract ─────────────────────────────────────────────────────────────

def test_the_declared_endpoint_is_recognised():
    assert endpoints.match(OPENINFER) == {
        "provider": "openinfer", "host": "platform.openinfer.io"}
    assert endpoints.match("https://PLATFORM.OpenInfer.io/v1/responses?x=1")["provider"] == "openinfer"


@pytest.mark.parametrize("url", [
    "https://platform.openinfer.io.example.com/v1/chat/completions",
    "https://evil.example.com/platform.openinfer.io/v1/chat/completions",
    "https://notplatform.openinfer.io/v1/chat/completions",
    "https://platform.openinfer.io/v1/models",
    "https://platform.openinfer.io/docs",
    "ftp://platform.openinfer.io/v1/chat/completions",
    "https://platform.openinfer.io:99999/v1/chat/completions",
    "", None, 7, "not a url",
])
def test_a_lookalike_host_or_a_non_model_path_is_not_a_model_call(url):
    assert endpoints.match(url) is None


def test_hosts_named_by_the_user_are_recognised(monkeypatch):
    monkeypatch.setenv(endpoints.ENV, " llm.internal:8000=vllm , Gateway.Corp ,,bad host=x,ok.example=Bad Name!, =y")
    assert endpoints.configured() == {"llm.internal:8000": "vllm", "gateway.corp": "openai-compatible"}
    assert endpoints.match("http://llm.internal:8000/v1/chat/completions") == {
        "provider": "vllm", "host": "llm.internal:8000"}
    assert endpoints.match("http://llm.internal:9000/v1/chat/completions") is None
    assert endpoints.match("https://gateway.corp/openai/v1/embeddings")["provider"] == "openai-compatible"
    assert endpoints.match("https://other.corp/v1/chat/completions") is None


def test_a_named_provider_keeps_its_own_classification(monkeypatch):
    from clawmetry import interceptor
    monkeypatch.setenv(endpoints.ENV, "api.openai.com=mine")
    assert interceptor._detect_provider("https://api.openai.com/v1/chat/completions") == "openai"
    for url, provider in (
            ("https://api.anthropic.com/v1/messages", "anthropic"),
            ("https://generativelanguage.googleapis.com/v1/models/x:generateContent", "google"),
            ("https://openrouter.ai/api/v1/chat/completions", "openrouter"),
            ("https://res.openai.azure.com/openai/deployments/d/chat/completions", "azure-openai")):
        assert interceptor._is_llm_url(url) and interceptor._detect_provider(url) == provider
    assert interceptor._is_llm_url("https://example.com/v1/chat/completions") is False


# ── through the patched client ───────────────────────────────────────────────

def test_a_completion_to_the_declared_endpoint_is_a_model_call(events):  # noqa: F811
    response = _post(_requests_session(REPLY), OPENINFER, model="llama-3.3-70b")
    assert response.content == REPLY
    (event,) = events()
    assert event["provider"] == "openinfer" and event["model"] == "llama-3.3-70b"
    assert (event["input_tokens"], event["output_tokens"]) == (310, 42)
    assert event["endpoint_host"] == "platform.openinfer.io"
    assert "cost_usd" not in event and "usage_reported" not in event
    assert [e["type"] for e in _all_events()] == ["llm_call"]


def test_a_model_named_like_a_priced_one_is_still_unpriced_there(events):  # noqa: F811
    body = json.dumps({"model": "gpt-4o-mini", "usage": {
        "prompt_tokens": 1000, "completion_tokens": 1000}}).encode()
    _post(_requests_session(body), OPENINFER)
    (event,) = events()
    assert event["input_tokens"] == 1000 and "cost_usd" not in event


def test_a_streamed_completion_is_untouched_and_accounted(events):  # noqa: F811
    response = _post(_requests_session(CHAT_STREAM), OPENINFER, stream=True)
    assert events() == []
    assert b"".join(response.iter_content(chunk_size=11)) == CHAT_STREAM
    (event,) = events()
    assert event["provider"] == "openinfer" and event["streamed"] is True
    assert (event["input_tokens"], event["output_tokens"]) == (120, 30)
    assert event["cache_read_tokens"] == 100 and "cost_usd" not in event


def test_other_paths_and_lookalikes_stay_external_calls(events):  # noqa: F811
    _post(_requests_session(REPLY), "https://platform.openinfer.io/v1/models")
    _post(_requests_session(REPLY), "https://platform.openinfer.io.example.com/v1/chat/completions")
    assert events() == []
    assert [e["type"] for e in _all_events()] == ["external_api_call", "external_api_call"]


def test_a_user_named_loopback_endpoint_is_captured(events, monkeypatch):  # noqa: F811
    monkeypatch.setenv(endpoints.ENV, "127.0.0.1:8000=vllm")
    session = _requests_session(REPLY)
    session.mount("http://", session.get_adapter("https://x"))
    session.post("http://127.0.0.1:8000/v1/chat/completions", json={"model": "qwen"})
    (event,) = events()
    assert event["provider"] == "vllm" and event["endpoint_host"] == "127.0.0.1:8000"
    assert event["input_tokens"] == 310 and "cost_usd" not in event


def test_stats_count_the_call_as_unpriced(events):  # noqa: F811
    from clawmetry import track
    track.reset_stats()
    _post(_requests_session(REPLY), OPENINFER, model="llama-3.3-70b")
    stats = track.get_stats()
    assert stats["calls"] == 1 and stats["input_tokens"] == 310
    assert stats["unpriced_calls"] == 1 and stats["priced_calls"] == 0
