"""
clawmetry/interceptor.py — Zero-config HTTP interceptor for LLM API cost tracking.

Monkey-patches httpx.Client.send and requests.Session.send on import to intercept
LLM API calls and write cost data to ~/.openclaw/clawmetry-intercepted.jsonl.

ClawMetry picks up this file via its existing sync mechanism.

Activation options:
  1. Import directly:          import clawmetry.interceptor
  2. Environment variable:     CLAWMETRY_INTERCEPT=1  (auto-activates on clawmetry startup)

Design goals:
  - Zero user code changes
  - Silently no-ops if library not installed
  - Thread-safe JSONL writes
  - Never crashes the host application
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
import re

from clawmetry import interceptor_stats as _stats
from clawmetry import interceptor_usage as _usage

# ── Config ─────────────────────────────────────────────────────────────────────

# LLM provider URL patterns to intercept
_LLM_URL_PATTERNS = [
    "api.anthropic.com",
    "api.openai.com",
    "generativelanguage.googleapis.com",
    "openrouter.ai",
]

# TTS provider URL patterns (per-character cost, not per-token). (#4749)
_TTS_URL_PATTERNS = [
    "api.fish.audio",   # Fish Audio S2.1 hosted streaming TTS
]

# Hosts to exclude from external-API capture (noise / internal traffic).
# User can extend via CLAWMETRY_INTERCEPT_HOSTS_EXCLUDE=host1,host2 (substring).
_EXCLUDED_HOST_DEFAULTS = frozenset([
    "localhost",
    "127.0.0.1",
    "0.0.0.0",  # nosec B104 - excluded-host allowlist for capture; never passed to bind()
    "169.254.",        # link-local / AWS metadata
    "::1",
    # LLM providers already tracked as llm_call
    "api.anthropic.com",
    "api.openai.com",
    "generativelanguage.googleapis.com",
    "openrouter.ai",
    # ClawMetry infra — don't capture our own sync calls
    "ingest.clawmetry.com",
    "app.clawmetry.com",
])


def _clawmetry_endpoint_hosts() -> frozenset:
    """Hostnames of the *configured* ClawMetry endpoint (self-hosted installs
    repoint sync away from *.clawmetry.com; those hosts must be excluded too
    or the interceptor records our own sync traffic as external API calls)."""
    try:
        from clawmetry.endpoints import endpoint_hosts
        return frozenset(endpoint_hosts())
    except Exception:
        return frozenset()


_EXCLUDED_HOST_DEFAULTS = _EXCLUDED_HOST_DEFAULTS | _clawmetry_endpoint_hosts()


# Output file — in ClawMetry's OWN data dir (~/.clawmetry), never inside the
# agent's ~/.openclaw workspace. ClawMetry is read-only w.r.t. the agent: it
# must not create or modify files under the agent's dir. The sync daemon tails
# this path (and the legacy ~/.openclaw location for older installs).
def _get_output_file() -> Path:
    cm_home = os.environ.get("CLAWMETRY_HOME", str(Path.home() / ".clawmetry"))
    return Path(cm_home) / "intercepted.jsonl"


# Write lock for thread-safe JSONL appends
_write_lock = threading.Lock()

# Track whether we've already patched each library
_patched_httpx = False
_patched_requests = False


# ── Pricing table (per 1M tokens, USD) ────────────────────────────────────────

_PRICING: dict[str, dict[str, float]] = {
    # Anthropic
    "claude-opus-4": {"input": 15.0, "output": 75.0},
    # Opus 4.5+ is a new, cheaper generation ($5/$25 vs $15/$75) — verified
    # against LiteLLM/ccusage 2026-06-08. Longest-match (below) picks these over
    # the bare "claude-opus-4" key. opus-4/4-1 stay $15/$75.
    "claude-opus-4-5": {"input": 5.0, "output": 25.0},
    "claude-opus-4-6": {"input": 5.0, "output": 25.0},
    "claude-opus-4-7": {"input": 5.0, "output": 25.0},
    "claude-opus-4-8": {"input": 5.0, "output": 25.0},
    "claude-sonnet-4": {"input": 3.0, "output": 15.0},
    "claude-haiku-4": {"input": 1.0, "output": 5.0},
    "claude-haiku-4-5": {"input": 1.0, "output": 5.0},
    "claude-3-5-sonnet": {"input": 3.0, "output": 15.0},
    "claude-3-5-haiku": {"input": 0.8, "output": 4.0},
    "claude-3-opus": {"input": 15.0, "output": 75.0},
    "claude-3-sonnet": {"input": 3.0, "output": 15.0},
    "claude-3-haiku": {"input": 0.25, "output": 1.25},
    # OpenAI
    "gpt-4o": {"input": 2.5, "output": 10.0},
    "gpt-4o-mini": {"input": 0.15, "output": 0.6},
    "gpt-4-turbo": {"input": 10.0, "output": 30.0},
    "gpt-4": {"input": 30.0, "output": 60.0},
    "gpt-3.5-turbo": {"input": 0.5, "output": 1.5},
    "o1": {"input": 15.0, "output": 60.0},
    "o1-mini": {"input": 3.0, "output": 12.0},
    "o3-mini": {"input": 1.1, "output": 4.4},
    # Google
    "gemini-2.0-flash": {"input": 0.1, "output": 0.4},
    "gemini-1.5-pro": {"input": 1.25, "output": 5.0},
    "gemini-1.5-flash": {"input": 0.075, "output": 0.3},
    "gemini-1.0-pro": {"input": 0.5, "output": 1.5},
}


def _estimate_cost(
    model: str, input_tokens: int, output_tokens: int
) -> float | None:
    """Estimate cost in USD for given model and token counts."""
    if not model or (input_tokens == 0 and output_tokens == 0):
        return None
    # Find the MOST SPECIFIC match (model names have version suffixes like
    # -20240229). First-substring would let "gpt-4o" swallow "gpt-4o-mini" (a
    # 16x over-charge) or "o1" swallow "o1-mini" — so pick the longest matching
    # key, which is the more specific model.
    model_lower = model.lower()
    best_key = None
    best_prices = None
    for key, prices in _PRICING.items():
        idx = model_lower.find(key)
        if idx == -1:
            continue
        # Reject a match immediately followed by a digit or "." — that's a
        # different version (e.g. "gpt-4" must NOT price "gpt-4.1"/"gpt-4.5";
        # let those fall through to the canonical table instead of classic
        # gpt-4's $30/$60). "-"/letter suffixes (gpt-4-turbo, claude-opus-4-8)
        # are still valid matches.
        after = model_lower[idx + len(key): idx + len(key) + 1]
        if after.isdigit() or after == ".":
            continue
        if best_key is None or len(key) > len(best_key):
            best_key, best_prices = key, prices
    if best_prices is not None:
        cost = (
            input_tokens * best_prices["input"] + output_tokens * best_prices["output"]
        ) / 1_000_000
        return round(cost, 8)
    # Fall back to the canonical multi-provider table for a model this small
    # table predates (gpt-4.1/5, o3/o4, gemini-2.5, grok, …). A model that
    # table cannot place either is left unpriced, not given its generic rate.
    try:
        from clawmetry.providers_pricing import estimate_event_cost_usd as _pp_cost
        if _is_generic_rate(model):
            return None
        c = _pp_cost(model, input_tokens, output_tokens)
        return round(c, 8) if c and c > 0 else None
    except Exception:
        return None


def _is_generic_rate(model: str) -> bool:
    """True when the canonical table can place neither this model nor, from
    its name, a provider for it, and would apply its generic rate. That figure
    is unrelated to what the call cost, so the call is left unpriced.

    Asked of the model name alone on purpose: the answer must not depend on
    whether the reply happened to report cache counters."""
    try:
        from clawmetry.providers_pricing import provider_for_model, rate_basis
        prov = (provider_for_model(model) or "").strip().lower()
        return rate_basis(prov, model)[2] == "unknown_default"
    except Exception:
        return True  # cannot tell what backs the rate: do not present one


def _estimate_cost_with_cache(
    model: str, provider: str, input_tokens: int, output_tokens: int,
    cache_read_tokens: int, cache_write_tokens: int,
) -> float | None:
    """Cost of a call that reported cache counters. The canonical table knows
    each provider's cache terms; the small table above does not."""
    try:
        from clawmetry.providers_pricing import estimate_event_cost_usd as _pp_cost
        priced_as = provider if provider in ("anthropic", "openai", "azure-openai") else ""
        if provider == "openrouter":
            # OpenRouter reports the OpenAI shape for every model: cached
            # tokens are inside the prompt count. The table prices an
            # Anthropic model with cache counts on top of input, so take
            # them out of input first or they are charged twice.
            from clawmetry.providers_pricing import provider_for_model
            if (provider_for_model(model) or "").strip().lower() == "anthropic":
                input_tokens = max(
                    int(input_tokens) - int(cache_read_tokens) - int(cache_write_tokens), 0)
        if _is_generic_rate(model):
            return None
        c = _pp_cost(model, input_tokens, output_tokens,
                     cache_read_tokens, cache_write_tokens, provider=priced_as)
        return round(c, 8) if c and c > 0 else None
    except Exception:
        return None


def _record_llm_call(
    provider: str, url: str, model: str | None, latency_ms: float,
    status_code: int, library: str, usage: dict[str, Any],
    streamed: bool = False, stream_complete: bool = True,
) -> None:
    _write_event(_build_event(
        provider=provider, url=url, model=model,
        input_tokens=usage["input_tokens"],
        output_tokens=usage["output_tokens"],
        reasoning_tokens=usage["reasoning_tokens"],
        cache_read_tokens=usage["cache_read_tokens"],
        cache_write_tokens=usage["cache_write_tokens"],
        usage_reported=bool(usage["reported"]),
        latency_ms=latency_ms, status_code=status_code, library=library,
        streamed=streamed, stream_complete=stream_complete,
    ))


def _stream_recorder(provider, url, model, latency_ms, status_code, library):
    """A recorder that writes the call once its stream ends."""
    from clawmetry.interceptor_stream import Recorder

    def _done(usage, stream_model, complete):
        _record_llm_call(provider, url, stream_model or model, latency_ms,
                         status_code, library, usage,
                         streamed=True, stream_complete=complete)

    return Recorder(provider, _done)


# ── URL detection ──────────────────────────────────────────────────────────────


def _is_llm_url(url: str) -> bool:
    """Return True if the URL looks like an LLM provider endpoint."""
    if not url:
        return False
    url_lower = url.lower()
    if any(pattern in url_lower for pattern in _LLM_URL_PATTERNS):
        return True
    # Azure OpenAI lives on a customer-named resource host (#5936), so it
    # cannot be a fixed pattern; the parser also requires the /openai/ path.
    from clawmetry.providers_pricing import parse_azure_openai_url
    if parse_azure_openai_url(url) is not None:
        return True
    # An OpenAI-compatible endpoint on a host declared in the compatibility
    # contract or named by the user (clawmetry/interceptor_endpoints.py).
    from clawmetry import interceptor_endpoints
    return interceptor_endpoints.match(url) is not None


def _is_tts_url(url: str) -> bool:
    """Return True if the URL looks like a hosted TTS provider endpoint."""
    if not url:
        return False
    url_lower = url.lower()
    return any(pattern in url_lower for pattern in _TTS_URL_PATTERNS)


def _is_excluded_host(url: str) -> bool:
    """Return True if the URL should be silently skipped for external-call capture."""
    if not url:
        return True
    url_lower = url.lower()
    if any(h in url_lower for h in _EXCLUDED_HOST_DEFAULTS):
        return True
    extra = os.environ.get("CLAWMETRY_INTERCEPT_HOSTS_EXCLUDE", "").strip()
    if extra:
        for part in extra.split(","):
            part = part.strip().lower()
            if part and part in url_lower:
                return True
    return False


def _build_external_event(
    url: str, method: str, status_code: int, latency_ms: float, library: str
) -> dict[str, Any]:
    """Build an external_api_call event dict."""
    try:
        from urllib.parse import urlparse
        host = urlparse(url).netloc or url.split("/")[2]
    except Exception:
        host = ""
    ev: dict[str, Any] = {
        "type": "external_api_call",
        "ts": datetime.now(timezone.utc).isoformat(),
        "url": url,
        "host": host,
        "method": (method or "").upper(),
        "status_code": status_code,
        "latency_ms": round(latency_ms, 1),
        "library": library,
    }
    src = _get_source()
    if src:
        ev["source"] = src
    return ev


def _detect_provider(url: str) -> str:
    """Detect provider name from URL."""
    url_lower = url.lower()
    from clawmetry.providers_pricing import parse_azure_openai_url
    if parse_azure_openai_url(url) is not None:
        return "azure-openai"
    # Before the substring rules below: a host the contract names is that
    # endpoint, even when its name or query happens to contain "openai.com".
    from clawmetry import interceptor_endpoints
    compatible = interceptor_endpoints.match(url)
    if compatible is not None:
        return compatible["provider"]
    if "anthropic.com" in url_lower:
        return "anthropic"
    if "openai.com" in url_lower:
        return "openai"
    if "googleapis.com" in url_lower:
        return "google"
    if "openrouter.ai" in url_lower:
        return "openrouter"
    return "unknown"


def _detect_tts_provider(url: str) -> str:
    """Detect TTS provider name from URL."""
    url_lower = url.lower()
    if "fish.audio" in url_lower:
        return "fish-audio"
    return "unknown-tts"


def _extract_char_count_from_tts_request(body_bytes: bytes) -> int:
    """Extract synthesised-text character count from a TTS request body.

    Fish Audio (and most TTS APIs) accept ``{"text": "…"}``; the char count
    is used with ``estimate_tts_cost_usd`` to compute per-call cost.
    """
    if not body_bytes:
        return 0
    try:
        body = json.loads(body_bytes.decode("utf-8", errors="replace"))
        text = body.get("text") or body.get("input") or ""
        if isinstance(text, str):
            return len(text)
    except Exception:
        pass
    return 0


def _build_tts_event(
    provider: str,
    url: str,
    char_count: int,
    latency_ms: float,
    status_code: int,
    library: str,
) -> dict[str, Any]:
    """Build a ``tts_call`` event dict with per-character cost estimate."""
    cost = 0.0
    try:
        from clawmetry.providers_pricing import estimate_tts_cost_usd
        cost = estimate_tts_cost_usd(provider, char_count)
    except Exception:
        pass
    ev: dict[str, Any] = {
        "type": "tts_call",
        "ts": datetime.now(timezone.utc).isoformat(),
        "provider": provider,
        "url": url,
        "library": library,
        "status_code": status_code,
        "latency_ms": round(latency_ms, 1),
        "char_count": char_count,
        "cost_usd": cost,
    }
    src = _get_source()
    if src:
        ev["source"] = src
    return ev


# ── Request/Response parsing ───────────────────────────────────────────────────


def _extract_model_from_body(body_bytes: bytes, url: str) -> str | None:
    """Try to extract model name from request body JSON."""
    if not body_bytes:
        return None
    try:
        body = json.loads(body_bytes.decode("utf-8", errors="replace"))
        # Standard field across providers
        model = body.get("model") or body.get("modelId")
        if isinstance(model, str):
            return model
        # Google: model embedded in URL path like /v1beta/models/gemini-1.5-pro:generateContent
        if "googleapis.com" in url:
            match = re.search(r"/models/([^/:?]+)", url)
            if match:
                return match.group(1)
    except Exception:
        pass
    return None


def _extract_tokens_from_response(body_bytes: bytes, provider: str) -> dict[str, Any]:
    """Token usage from a whole reply (see clawmetry/interceptor_usage.py)."""
    return _usage.extract_usage_from_bytes(body_bytes, provider)


def _extract_model_from_response(body_bytes: bytes, provider: str) -> str | None:
    """Some providers echo the model in the response."""
    if not body_bytes:
        return None
    try:
        body = json.loads(body_bytes.decode("utf-8", errors="replace"))
        model = body.get("model")
        if isinstance(model, str):
            return model
    except Exception:
        pass
    return None


# ── JSONL writer ───────────────────────────────────────────────────────────────


def _write_event(event: dict[str, Any]) -> None:
    """Thread-safely append an event to the JSONL output file."""
    try:
        # Streams nobody finished are parked by the garbage collector and
        # written here, on an ordinary call path, never from a finalizer.
        from clawmetry import interceptor_stream as _taps
        _taps.drain_abandoned()
    except Exception:
        pass
    try:
        out_file = _get_output_file()
        out_file.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(event, separators=(",", ":")) + "\n"
        with _write_lock:
            with open(out_file, "a", encoding="utf-8") as f:
                f.write(line)
    except Exception:
        _stats.record_dropped()
        return  # Never crash the host application
    _stats.record(event)


#: A module every LiteLLM proxy process has loaded, and a LiteLLM SDK call made
#: inside an ordinary app does not.
_LITELLM_PROXY_MODULE = "litellm.proxy.proxy_server"

#: ``clawmetry.gateway_litellm.GATEWAY_SOURCE``, repeated here so the
#: interceptor (which runs inside the host application) imports nothing extra.
_LITELLM_GATEWAY_SOURCE = "gateway:litellm"


def _inside_litellm_proxy() -> str:
    """The gateway source when this process is a LiteLLM proxy, else ``""``.
    Never raises."""
    try:
        return _LITELLM_GATEWAY_SOURCE if _LITELLM_PROXY_MODULE in sys.modules else ""
    except Exception:
        return ""


def _build_event(
    provider: str,
    url: str,
    model: str | None,
    input_tokens: int,
    output_tokens: int,
    latency_ms: float,
    status_code: int,
    library: str,
    reasoning_tokens: int = 0,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    usage_reported: bool = True,
    streamed: bool = False,
    stream_complete: bool = True,
) -> dict[str, Any]:
    """Build the event dict to write to JSONL."""
    azure = None
    if provider == "azure-openai":
        from clawmetry.providers_pricing import parse_azure_openai_url
        azure = parse_azure_openai_url(url)
    # An Azure deployment name says nothing about the model behind it, so with
    # no model reported there is no rate to estimate from (#5936).
    from clawmetry import interceptor_endpoints
    compatible = None if azure is not None else interceptor_endpoints.match(url)
    if compatible is not None and provider != compatible["provider"]:
        compatible = None  # the caller classified this call some other way
    if azure is not None and not model:
        cost = None
    elif compatible is not None:
        # Someone else's endpoint serving a model by name: the vendor's list
        # price for that name is not this endpoint's price. Unknown, not zero.
        cost = None
    elif not usage_reported:
        cost = None  # no usage from the provider: unknown, never zero
    elif (cache_read_tokens or cache_write_tokens) and model:
        cost = _estimate_cost_with_cache(
            model, provider, input_tokens, output_tokens,
            cache_read_tokens, cache_write_tokens)
    else:
        cost = _estimate_cost(model or "", input_tokens, output_tokens)
    event: dict[str, Any] = {
        "type": "llm_call",
        "ts": datetime.now(timezone.utc).isoformat(),
        "provider": provider,
        "url": url,
        "library": library,
        "status_code": status_code,
        "latency_ms": round(latency_ms, 1),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
    }
    if model:
        event["model"] = model
    if azure is not None:
        event["endpoint_host"] = azure["resource"]
        if azure.get("deployment"):
            event["deployment"] = azure["deployment"]
    if compatible is not None:
        event["endpoint_host"] = compatible["host"]
    via_gateway = _inside_litellm_proxy()
    if via_gateway:
        # This process IS a LiteLLM proxy, so this call is the upstream leg of
        # a request the proxy served (an Azure OpenAI deployment, say). The
        # proxy's own telemetry is that request's usage record, with the cost
        # LiteLLM charged (REQ-OBS-GWY-001, clawmetry/gateway_litellm.py), and
        # the agent that called the proxy already counts it in its own cost.
        # Pricing it again here would be a third copy, so the call is recorded
        # without a cost and says which gateway holds the figure.
        event["via_gateway"] = via_gateway
        cost = None
    if cost is not None:
        event["cost_usd"] = cost
    if reasoning_tokens:
        event["reasoning_tokens"] = reasoning_tokens
    if cache_read_tokens:
        event["cache_read_tokens"] = cache_read_tokens
    if cache_write_tokens:
        event["cache_write_tokens"] = cache_write_tokens
    if not usage_reported:
        event["usage_reported"] = False
    if streamed:
        event["streamed"] = True
        if not stream_complete:
            event["stream_complete"] = False
    src = _get_source()
    if src:
        event["source"] = src
    return event


# ── Named source (out-loop / production agents) ────────────────────────────────
# A production agent built on an SDK (OpenAI Agents, LangChain, Vercel AI SDK,
# E2B, …) is auto-tracked by `import clawmetry.track`. Tagging it with a name
# makes it a first-class *source* in the dashboard (e.g. "support-agent",
# "investment-agent") instead of an anonymous script, so you can attribute cost
# per product. Set via CLAWMETRY_SOURCE=<name> or clawmetry.track.set_source().
_source: str = ""


def set_source(name: str) -> None:
    """Tag every subsequently-intercepted LLM call with a named source."""
    global _source
    _source = (str(name or "").strip())[:120]


def _get_source() -> str:
    if _source:
        return _source
    return (os.environ.get("CLAWMETRY_SOURCE", "") or "").strip()[:120]


# ── httpx patching ─────────────────────────────────────────────────────────────


def _patch_httpx() -> bool:
    """Monkey-patch httpx.Client.send. Returns True on success."""
    global _patched_httpx
    if _patched_httpx:
        return True
    try:
        import httpx

        _original_send = httpx.Client.send

        def _intercepted_send(
            self: httpx.Client, request: httpx.Request, **kwargs: Any
        ) -> httpx.Response:
            url = str(request.url)
            if _is_tts_url(url):
                tts_provider = _detect_tts_provider(url)
                req_body = b""
                try:
                    req_body = request.content
                except Exception:
                    pass
                char_count = _extract_char_count_from_tts_request(req_body)
                t0 = time.monotonic()
                response = _original_send(self, request, **kwargs)
                latency_ms = (time.monotonic() - t0) * 1000
                _write_event(_build_tts_event(
                    tts_provider, url, char_count, latency_ms, response.status_code, "httpx"
                ))
                return response
            if not _is_llm_url(url):
                if not _is_excluded_host(url):
                    t0 = time.monotonic()
                    response = _original_send(self, request, **kwargs)
                    _write_event(_build_external_event(
                        url, str(getattr(request, "method", "")),
                        response.status_code,
                        (time.monotonic() - t0) * 1000,
                        "httpx",
                    ))
                    return response
                return _original_send(self, request, **kwargs)

            provider = _detect_provider(url)

            # Read request body
            req_body = b""
            try:
                req_body = request.content
            except Exception:
                pass

            model = _extract_model_from_body(req_body, url)

            t0 = time.monotonic()
            response = _original_send(self, request, **kwargs)
            latency_ms = (time.monotonic() - t0) * 1000

            # Only capture the body for NON-streaming calls. For a stream=True
            # request, reading the body here would consume the caller's stream
            # before it can iterate (turning token-by-token streaming into a
            # blocking wait, or raising StreamConsumed). Never touch a stream.
            resp_body = b""
            try:
                if not kwargs.get("stream", False):
                    resp_body = response.content
            except Exception:
                pass

            if kwargs.get("stream", False):
                # The caller owns this stream. Watch the bytes it pulls and
                # record the call when it has finished with them.
                recorder = _stream_recorder(
                    provider, url, model, latency_ms, response.status_code, "httpx")
                try:
                    from clawmetry import interceptor_stream as _taps
                    _taps.tap_httpx(response, recorder)
                except Exception:
                    recorder.finish(False)
                return response

            tokens = _extract_tokens_from_response(resp_body, provider)
            resp_model = _extract_model_from_response(resp_body, provider)
            _record_llm_call(
                provider, url, resp_model or model, latency_ms,
                response.status_code, "httpx", tokens)
            return response

        httpx.Client.send = _intercepted_send  # type: ignore[method-assign]

        # Also patch async client
        try:
            _original_async_send = httpx.AsyncClient.send

            async def _intercepted_async_send(
                self: httpx.AsyncClient, request: httpx.Request, **kwargs: Any
            ) -> httpx.Response:
                url = str(request.url)
                if _is_tts_url(url):
                    tts_provider = _detect_tts_provider(url)
                    req_body = b""
                    try:
                        req_body = request.content
                    except Exception:
                        pass
                    char_count = _extract_char_count_from_tts_request(req_body)
                    t0 = time.monotonic()
                    response = await _original_async_send(self, request, **kwargs)
                    latency_ms = (time.monotonic() - t0) * 1000
                    _write_event(_build_tts_event(
                        tts_provider, url, char_count, latency_ms, response.status_code, "httpx.async"
                    ))
                    return response
                if not _is_llm_url(url):
                    if not _is_excluded_host(url):
                        t0 = time.monotonic()
                        response = await _original_async_send(self, request, **kwargs)
                        _write_event(_build_external_event(
                            url, str(getattr(request, "method", "")),
                            response.status_code,
                            (time.monotonic() - t0) * 1000,
                            "httpx.async",
                        ))
                        return response
                    return await _original_async_send(self, request, **kwargs)

                provider = _detect_provider(url)
                req_body = b""
                try:
                    req_body = request.content
                except Exception:
                    pass

                model = _extract_model_from_body(req_body, url)

                t0 = time.monotonic()
                response = await _original_async_send(self, request, **kwargs)
                latency_ms = (time.monotonic() - t0) * 1000

                # Non-streaming only: never consume the caller's stream (see
                # the sync path for the full rationale).
                resp_body = b""
                try:
                    if not kwargs.get("stream", False):
                        resp_body = response.content
                except Exception:
                    pass

                if kwargs.get("stream", False):
                    # The caller owns this stream. Watch the bytes it pulls and
                    # record the call when it has finished with them.
                    recorder = _stream_recorder(
                        provider, url, model, latency_ms, response.status_code, "httpx.async")
                    try:
                        from clawmetry import interceptor_stream as _taps
                        _taps.tap_httpx_async(response, recorder)
                    except Exception:
                        recorder.finish(False)
                    return response

                tokens = _extract_tokens_from_response(resp_body, provider)
                resp_model = _extract_model_from_response(resp_body, provider)
                _record_llm_call(
                    provider, url, resp_model or model, latency_ms,
                    response.status_code, "httpx.async", tokens)
                return response

            httpx.AsyncClient.send = _intercepted_async_send  # type: ignore[method-assign]
        except Exception:
            pass  # Async patch failure is non-fatal

        _patched_httpx = True
        return True
    except ImportError:
        return False  # httpx not installed — skip silently
    except Exception:
        return False  # Any other error — skip silently


# ── requests patching ──────────────────────────────────────────────────────────


def _patch_requests() -> bool:
    """Monkey-patch requests.Session.send. Returns True on success."""
    global _patched_requests
    if _patched_requests:
        return True
    try:
        import requests

        _original_session_send = requests.Session.send

        def _intercepted_session_send(
            self: requests.Session,
            request: requests.PreparedRequest,
            **kwargs: Any,
        ) -> requests.Response:
            url = str(request.url or "")
            if _is_tts_url(url):
                tts_provider = _detect_tts_provider(url)
                req_body = b""
                try:
                    body = request.body
                    if isinstance(body, bytes):
                        req_body = body
                    elif isinstance(body, str):
                        req_body = body.encode("utf-8")
                except Exception:
                    pass
                char_count = _extract_char_count_from_tts_request(req_body)
                t0 = time.monotonic()
                response = _original_session_send(self, request, **kwargs)
                latency_ms = (time.monotonic() - t0) * 1000
                _write_event(_build_tts_event(
                    tts_provider, url, char_count, latency_ms, response.status_code, "requests"
                ))
                return response
            if not _is_llm_url(url):
                if not _is_excluded_host(url):
                    t0 = time.monotonic()
                    response = _original_session_send(self, request, **kwargs)
                    _write_event(_build_external_event(
                        url, str(getattr(request, "method", "")),
                        response.status_code,
                        (time.monotonic() - t0) * 1000,
                        "requests",
                    ))
                    return response
                return _original_session_send(self, request, **kwargs)

            provider = _detect_provider(url)

            # Read request body
            req_body = b""
            try:
                body = request.body
                if isinstance(body, bytes):
                    req_body = body
                elif isinstance(body, str):
                    req_body = body.encode("utf-8")
            except Exception:
                pass

            model = _extract_model_from_body(req_body, url)

            t0 = time.monotonic()
            response = _original_session_send(self, request, **kwargs)
            latency_ms = (time.monotonic() - t0) * 1000

            # requests' .content consumes a stream=True response, so only read
            # it for non-streaming calls (never break the caller's stream).
            resp_body = b""
            try:
                if not kwargs.get("stream", False):
                    resp_body = response.content
            except Exception:
                pass

            if kwargs.get("stream", False):
                # The caller owns this stream. Watch the bytes it pulls and
                # record the call when it has finished with them.
                recorder = _stream_recorder(
                    provider, url, model, latency_ms, response.status_code, "requests")
                try:
                    from clawmetry import interceptor_stream as _taps
                    _taps.tap_requests(response, recorder)
                except Exception:
                    recorder.finish(False)
                return response

            tokens = _extract_tokens_from_response(resp_body, provider)
            resp_model = _extract_model_from_response(resp_body, provider)
            _record_llm_call(
                provider, url, resp_model or model, latency_ms,
                response.status_code, "requests", tokens)
            return response

        requests.Session.send = _intercepted_session_send  # type: ignore[method-assign]
        _patched_requests = True
        return True
    except ImportError:
        return False  # requests not installed — skip silently
    except Exception:
        return False


# ── Public API ─────────────────────────────────────────────────────────────────


def activate() -> dict[str, bool]:
    """
    Explicitly activate the interceptor.

    Returns a dict of {library_name: patched_successfully}.
    Safe to call multiple times — idempotent.
    """
    return {
        "httpx": _patch_httpx(),
        "requests": _patch_requests(),
    }


def get_output_file() -> Path:
    """Return the path to the intercepted calls JSONL file."""
    return _get_output_file()


def get_session_stats() -> dict[str, Any]:
    """Calls, tokens and cost this process has captured and written."""
    return _stats.snapshot()


def reset_session_stats() -> None:
    """Start the counters again from zero."""
    _stats.reset()


# ── Auto-activate on import ────────────────────────────────────────────────────
# Patching happens immediately when this module is imported.
# Failures are silently swallowed so the host application is never disrupted.

_patch_httpx()
_patch_requests()
