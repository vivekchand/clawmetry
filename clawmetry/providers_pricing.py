"""
ClawMetry provider detection and pricing table.

Prices are per 1M tokens (USD), sourced from provider pricing pages.
Updated: 2026-03-28. These are approximate — actual costs from API responses
take precedence when available.
"""
from __future__ import annotations

import math
import re

# hostname fragment -> {name, input_price_per_1m, output_price_per_1m}
PROVIDER_MAP: dict[str, dict] = {
    "api.anthropic.com": {
        "name": "anthropic",
        # claude-sonnet-4 as baseline; real cost read from response
        "input_per_1m": 3.00,
        "output_per_1m": 15.00,
    },
    "api.openai.com": {
        "name": "openai",
        # gpt-4o as baseline
        "input_per_1m": 2.50,
        "output_per_1m": 10.00,
    },
    "generativelanguage.googleapis.com": {
        "name": "gemini",
        # gemini-2.0-flash as baseline
        "input_per_1m": 0.10,
        "output_per_1m": 0.40,
    },
    "aiplatform.googleapis.com": {
        "name": "gemini-vertex",
        "input_per_1m": 0.10,
        "output_per_1m": 0.40,
    },
    "api.mistral.ai": {
        "name": "mistral",
        # mistral-large as baseline
        "input_per_1m": 2.00,
        "output_per_1m": 6.00,
    },
    "api.groq.com": {
        "name": "groq",
        # llama-3.3-70b as baseline
        "input_per_1m": 0.59,
        "output_per_1m": 0.79,
    },
    "api.together.xyz": {
        "name": "together",
        # llama-3.3-70b as baseline
        "input_per_1m": 0.90,
        "output_per_1m": 0.90,
    },
    "openrouter.ai": {
        "name": "openrouter",
        # varies widely; use a median
        "input_per_1m": 1.00,
        "output_per_1m": 3.00,
    },
    "api.cohere.com": {
        "name": "cohere",
        "input_per_1m": 0.50,
        "output_per_1m": 1.50,
    },
    "bedrock-runtime": {
        "name": "aws-bedrock",
        "input_per_1m": 3.00,
        "output_per_1m": 15.00,
    },
    "inference.ai.azure.com": {
        "name": "azure-ai",
        "input_per_1m": 2.50,
        "output_per_1m": 10.00,
    },
    "api.x.ai": {
        "name": "xai",
        # grok-4 baseline; overrides below cover the mini / code-fast tiers
        "input_per_1m": 3.00,
        "output_per_1m": 15.00,
    },
    "api.kimi.com": {
        "name": "moonshot",
        # kimi-k2.6 baseline (cache-MISS input), per
        # platform.kimi.ai/docs/pricing/* (2026-08-18); overrides below cover
        # the k3 / k2.7-code / k2.5 / moonshot-v1 tiers. Cache-hit input is
        # ~6x cheaper and is not billed here — callers pass uncached input, so
        # a cached-heavy session is under-, never over-charged.
        "input_per_1m": 0.95,
        "output_per_1m": 4.00,
    },
    "api.moonshot.ai": {
        "name": "moonshot",
        "input_per_1m": 0.95,
        "output_per_1m": 4.00,
    },
    "api.moonshot.cn": {
        "name": "moonshot",
        "input_per_1m": 0.95,
        "output_per_1m": 4.00,
    },
    "api.deepseek.com": {
        "name": "deepseek",
        # deepseek-v4-flash baseline, per api-docs.deepseek.com/quick_start/
        # pricing (2026-08-14); overrides below cover the pro tier
        "input_per_1m": 0.14,
        "output_per_1m": 0.28,
    },
}

# OpenAI standard text-token rates, USD per million: input, output, cache read,
# cache write. None means no published rate for that cache operation.
# Verified 2026-09-07 against https://developers.openai.com/api/docs/models/<id>
# and https://developers.openai.com/api/docs/guides/prompt-caching.
# These are short-context estimates, not historical or service-tier invoices.
# GPT-5.6 is the Sol alias; its promotional rates last at least to 2026-11-21.
_OPENAI_PRICES = {
    # Verified 2026-10-01: https://developers.openai.com/api/docs/models/gpt-6-astra
    "gpt-6-astra": (10.00, 50.00, 1.00, 12.50),
    "gpt-4o": (2.50, 10.00, 1.25, None),
    "gpt-4o-mini": (0.15, 0.60, 0.075, None),
    "gpt-4.1": (2.00, 8.00, 0.50, None),
    "gpt-4.1-mini": (0.40, 1.60, 0.10, None),
    "gpt-4.1-nano": (0.10, 0.40, 0.025, None),
    "gpt-5": (1.25, 10.00, 0.125, None),
    "gpt-5-mini": (0.25, 2.00, 0.025, None),
    "gpt-5-nano": (0.05, 0.40, 0.005, None),
    "gpt-5.1": (1.25, 10.00, 0.125, None),
    "gpt-5.2": (1.75, 14.00, 0.175, None),
    "gpt-5.3-codex": (1.75, 14.00, 0.175, None),
    "gpt-5.4": (2.50, 15.00, 0.25, None),
    "gpt-5.4-mini": (0.75, 4.50, 0.075, None),
    "gpt-5.4-nano": (0.20, 1.25, 0.02, None),
    "gpt-5.4-pro": (30.00, 180.00, None, None),
    "gpt-5.5": (5.00, 30.00, 0.50, None),
    "gpt-5.6": (4.00, 20.00, 0.40, 5.00),
    "gpt-5.6-sol": (4.00, 20.00, 0.40, 5.00),
    "gpt-5.6-terra": (2.00, 12.00, 0.20, 2.50),
    "gpt-5.6-luna": (0.20, 1.20, 0.02, 0.25),
}


def _openai_prices(model: str):
    """Match a documented model or dated snapshot, never an invented variant."""
    name = (model or "").lower().split("/", 1)[-1]
    name = re.sub(r"-\d{4}-\d{2}-\d{2}$", "", name)
    return _OPENAI_PRICES.get(name)


# Model-specific overrides (provider, model_prefix) -> (input_per_1m, output_per_1m)
MODEL_OVERRIDES: dict[tuple[str, str], tuple[float, float]] = {
    ("anthropic", "claude-3-5-haiku"): (0.80, 4.00),
    ("anthropic", "claude-3-haiku"): (0.25, 1.25),
    ("anthropic", "claude-3-5-sonnet"): (3.00, 15.00),
    ("anthropic", "claude-3-opus"): (15.00, 75.00),
    ("anthropic", "claude-sonnet-4"): (3.00, 15.00),
    ("anthropic", "claude-opus-4"): (15.00, 75.00),
    # Current-generation Anthropic models (verified against LiteLLM
    # model_prices_and_context_window.json, the source ccusage uses, 2026-06-08).
    # Opus 4.5+ DROPPED to 1/3 of Opus 4/4.1 ($5/$25 vs $15/$75); without these
    # entries opus-4-5/6/7/8 matched the bare ``claude-opus-4`` prefix and were
    # priced 3x too high (the founder's Claude Code showed $103k vs ccusage's
    # $16k). opus-4-1 stays old-priced — _get_rates picks the LONGEST matching
    # prefix so "claude-opus-4-8" wins "claude-opus-4-8" over "claude-opus-4".
    # Cache read/write fall out correctly from the 0.1x/1.25x multipliers
    # (opus new: read $0.50 = 0.1x$5, write $6.25 = 1.25x$5 — matches LiteLLM).
    ("anthropic", "claude-opus-4-1"): (15.00, 75.00),
    ("anthropic", "claude-opus-4-5"): (5.00, 25.00),
    ("anthropic", "claude-opus-4-6"): (5.00, 25.00),
    ("anthropic", "claude-opus-4-7"): (5.00, 25.00),
    ("anthropic", "claude-opus-4-8"): (5.00, 25.00),
    ("anthropic", "claude-haiku-4"): (1.00, 5.00),
    # sonnet-4 / 4-5 / 4-6 are all $3/$15 — the bare claude-sonnet-4 prefix
    # already covers them; listed for clarity/future-proofing.
    ("anthropic", "claude-sonnet-4-5"): (3.00, 15.00),
    ("anthropic", "claude-sonnet-4-6"): (3.00, 15.00),
    ("openai", "gpt-4o-mini"): (0.15, 0.60),
    ("openai", "gpt-4o"): (2.50, 10.00),
    ("openai", "gpt-4-turbo"): (10.00, 30.00),
    ("openai", "gpt-3.5"): (0.50, 1.50),
    ("openai", "o1-mini"): (3.00, 12.00),
    ("openai", "o1"): (15.00, 60.00),
    ("openai", "o3-mini"): (1.10, 4.40),
    ("gemini", "gemini-2.0-flash"): (0.10, 0.40),
    ("gemini", "gemini-1.5-pro"): (1.25, 5.00),
    ("gemini", "gemini-1.5-flash"): (0.075, 0.30),
    ("mistral", "mistral-small"): (0.20, 0.60),
    ("mistral", "mistral-medium"): (0.70, 2.10),
    ("mistral", "mistral-large"): (2.00, 6.00),
    ("mistral", "codestral"): (0.20, 0.60),
    # xAI Grok family, per x.ai/pricing (2026-08). Longest-prefix wins in
    # _get_rates so "grok-4-latest" hits "grok-4"; "grok-code-fast-1" hits
    # its own dedicated entry rather than falling through to the grok-4 rate.
    ("xai", "grok-4"): (3.00, 15.00),
    ("xai", "grok-4-heavy"): (3.00, 15.00),
    ("xai", "grok-4-latest"): (3.00, 15.00),
    ("xai", "grok-3"): (3.00, 15.00),
    ("xai", "grok-3-latest"): (3.00, 15.00),
    ("xai", "grok-3-mini"): (0.30, 0.50),
    ("xai", "grok-code-fast-1"): (0.20, 1.50),
    ("xai", "grok-2"): (2.00, 10.00),
    ("xai", "grok-2-vision"): (2.00, 10.00),
    ("xai", "grok-2-latest"): (2.00, 10.00),
    # DeepSeek official API, per api-docs.deepseek.com/quick_start/pricing
    # (2026-08-14; cache-miss input rates — cache-hit input is ~50x cheaper,
    # so callers that pass uncached input only slightly underbill). Note the
    # docs announce peak/off-peak billing from 2026-08-16 (off-peak = half);
    # these are the peak rates.
    # Moonshot / Kimi, per platform.kimi.ai/docs/pricing/chat-* (2026-08-18;
    # cache-MISS input rates — cache-hit input is $0.30 / $0.19 / $0.16 / $0.10
    # respectively). _get_rates picks the LONGEST matching prefix, so
    # "kimi-k2.7-code-highspeed" beats "kimi-k2.7-code".
    ("moonshot", "kimi-k3"): (3.00, 15.00),
    ("moonshot", "kimi-k2.7-code"): (0.95, 4.00),
    ("moonshot", "kimi-k2.7-code-highspeed"): (1.90, 8.00),
    ("moonshot", "kimi-k2.6"): (0.95, 4.00),
    ("moonshot", "kimi-k2.5"): (0.60, 3.00),
    ("moonshot", "moonshot-v1-8k"): (0.20, 2.00),
    ("moonshot", "moonshot-v1-32k"): (1.00, 3.00),
    ("moonshot", "moonshot-v1-128k"): (2.00, 5.00),
    ("deepseek", "deepseek-v4-flash"): (0.14, 0.28),
    ("deepseek", "deepseek-v4-pro"): (0.435, 0.87),
    # Meta muse-spark. These were a $1.00/$3.00 placeholder while Meta published
    # no rates; the rates below are the published Meta Model API figures
    # (developer.meta.com/ai/models/muse-spark, corroborated by OpenRouter's
    # listings), so the placeholder comment's condition is now met.
    #
    # The two 1.3 variants are NOT close: contributor is 12.5x cheaper on input
    # and ~21x on output, bought by letting Meta train on the traffic. Pricing
    # both from one family rate would misreport whichever tier the user is not
    # on, so the longer, more specific prefix is listed first-class and wins
    # under _get_rates' longest-prefix rule.
    #
    # Cache: Meta publishes a cached-input rate and it MATTERS — see
    # _META_CACHED_RATES below. Muse Code reports both `cacheReadTokens` and
    # the counted-once `promptTokens`, and on a real measured turn 82.7% of
    # input was cache reads, so pricing input at the flat rate over-charged
    # by 5.1x.
    ("meta", "muse-spark-1.3-contributor"): (0.10, 0.20),
    ("meta", "muse-spark-1.3"): (1.25, 4.25),
    ("meta", "muse-spark-1.1"): (1.25, 4.25),
    ("meta", "muse-spark"): (1.25, 4.25),
}


def _nonneg_count(value) -> int:
    """Coerce a token or character count to a non-negative int.

    Rejects booleans and non-finite floats so malformed telemetry cannot produce
    NaN/inf or negative spend.
    """
    if isinstance(value, bool):
        raise ValueError("bool is not a numeric count")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("non-finite count")
    return max(0, int(value))


def estimate_cost_usd(
    provider: str,
    tokens_in: int,
    tokens_out: int,
    model: str = "",
) -> float:
    """
    Return estimated cost in USD for a single LLM API call.

    If model is known, uses model-specific rates. Falls back to provider
    baseline rates. Never raises.
    """
    try:
        tin = _nonneg_count(tokens_in)
        tout = _nonneg_count(tokens_out)
        input_rate, output_rate = _get_rates(provider, model)
        cost = (tin / 1_000_000) * input_rate + (tout / 1_000_000) * output_rate
        return round(cost, 8)
    except Exception:
        return 0.0


# Local / self-hosted inference: the user pays for hardware + power, not
# per-token, so the per-token API cost is genuinely zero. Listed explicitly so
# that local-model traffic (e.g. PicoClaw on Ollama, "ollama/llama3.2:3b")
# resolves to 0.0 intentionally rather than falling through to the conservative
# unknown-provider default below, which would over-charge it. Matched against
# the provider name and any "<provider>/..." model prefix.
_LOCAL_PROVIDERS = frozenset({"ollama", "llamacpp", "llama.cpp", "lmstudio", "local", "vllm"})


def _get_rates(provider: str, model: str) -> tuple[float, float]:
    """Return (input_per_1m, output_per_1m) for a provider+model combo."""
    input_rate, output_rate, _basis = rate_basis(provider, model)
    return input_rate, output_rate


#: What backs a rate from :func:`rate_basis`. ``model`` is a published rate for
#: that model; ``provider_baseline`` is one representative model's rate standing
#: in for a model the table does not list; ``unknown_default`` is the generic
#: conservative rate used when neither the model nor the provider is known.
RATE_BASES = ("local", "model", "provider_baseline", "unknown_default")

#: Azure OpenAI endpoint host suffixes. A request only counts as Azure OpenAI
#: when the path is also under ``/openai/`` (``cognitiveservices.azure.com``
#: hosts speech, vision and other non-LLM services too).
AZURE_OPENAI_HOST_SUFFIXES = (
    ".openai.azure.com",
    ".cognitiveservices.azure.com",
    ".services.ai.azure.com",
)

#: Providers whose usage reports count cached input tokens INSIDE the input
#: token total (the cached slice replaces part of the ordinary input charge).
#: Anthropic, including Claude on Bedrock, reports cache reads and writes in
#: addition to input tokens. Mirrors estimate_event_cost_usd below.
_CACHE_INSIDE_INPUT = frozenset({"openai", "azure-openai", "meta"})
_CACHE_OUTSIDE_INPUT = frozenset({"anthropic"})


def cache_tokens_included_in_input(provider: str):
    """True when ``provider`` counts cached tokens inside input tokens, False
    when they are additional, None when the convention is not known. Never
    raises."""
    prov = (provider or "").lower()
    if prov in _CACHE_INSIDE_INPUT:
        return True
    if prov in _CACHE_OUTSIDE_INPUT:
        return False
    return None


def parse_azure_openai_url(url: str):
    """Split an Azure OpenAI request URL into its resource host and deployment.

    ``https://myres.openai.azure.com/openai/deployments/prod-chat/chat/completions``
    -> ``{"resource": "myres.openai.azure.com", "deployment": "prod-chat"}``.
    The v1 surface (``/openai/v1/...``) names the model in the request body,
    so ``deployment`` is None there. Returns None for anything that is not an
    Azure OpenAI endpoint. Never raises.
    """
    try:
        from urllib.parse import unquote, urlsplit

        parts = urlsplit(url or "")
        host = (parts.hostname or "").lower()
        if not host or not host.endswith(AZURE_OPENAI_HOST_SUFFIXES):
            return None
        path = parts.path or ""
        if not path.lower().startswith("/openai/"):
            return None
        m = re.match(r"^/openai/deployments/([^/]+)", path, re.IGNORECASE)
        deployment = unquote(m.group(1)) if m else None
        return {"resource": host, "deployment": deployment}
    except (ValueError, TypeError, AttributeError):
        return None


def rate_basis(provider: str, model: str) -> tuple[float, float, str]:
    """Return ``(input_per_1m, output_per_1m, basis)`` for a provider+model.

    ``basis`` is one of :data:`RATE_BASES`, so a caller can tell a published
    model rate from a stand-in. The two rates are exactly what ``_get_rates``
    has always returned.
    """
    prov_lower = (provider or "").strip().lower()
    model_lower = (model or "").strip().lower()

    # Local / self-hosted models cost nothing per token.
    if prov_lower in _LOCAL_PROVIDERS or any(
        model_lower.startswith(p + "/") for p in _LOCAL_PROVIDERS
    ):
        return 0.0, 0.0, "local"

    # `provider_for_model` returns "google" for Gemini, but the pricing tables
    # key on "gemini" — without this alias every Gemini call fell through to the
    # conservative unknown default (a ~10x over-charge on flash). Normalise so
    # the lookup matches. Compare case-insensitively too (callers vary).
    if prov_lower == "google":
        prov_lower = "gemini"

    # Azure OpenAI serves OpenAI's models; OpenAI's published rate is the list
    # estimate. Azure's own list can differ by region and deployment type,
    # which is what a price book entry is for.
    if prov_lower == "azure-openai":
        prov_lower = "openai"

    if prov_lower == "openai":
        prices = _openai_prices(model_lower)
        if prices is not None:
            return prices[0], prices[1], "model"

    if model_lower:
        # Strip a leading provider namespace so OpenRouter ids
        # ("anthropic/claude-opus-4-1") and Bedrock ids
        # ("us.anthropic.claude-opus-4-1") match the bare-name overrides instead
        # of falling to the provider baseline (a ~5x undercount on namespaced
        # Claude/GPT, the bulk of real spend).
        match_model = model_lower
        lookup_prov = prov_lower
        if prov_lower == "openrouter" and match_model.startswith("openrouter/"):
            match_model = match_model[len("openrouter/"):]
        if "/" in match_model:
            ns, match_model = match_model.split("/", 1)
            if prov_lower in ("openrouter", "aws-bedrock"):
                lookup_prov = "gemini" if ns == "google" else (
                    "openai" if ns == "azure-openai" else ns
                )
        for _vendor in (
            "anthropic.", "amazon.", "meta.", "mistral.", "cohere.", "google.",
            "openai.", "deepseek.",
        ):
            _idx = match_model.find(_vendor)
            if _idx != -1:
                match_model = match_model[_idx + len(_vendor):]
                if prov_lower in ("openrouter", "aws-bedrock"):
                    _v = _vendor[:-1]
                    lookup_prov = "gemini" if _v == "google" else _v
                break
        if lookup_prov == "openai":
            prices = _openai_prices(match_model)
            if prices is not None:
                return prices[0], prices[1], "model"
        # Longest matching prefix wins, so a specific current-gen key
        # ("claude-opus-4-8") beats the shorter family key ("claude-opus-4")
        # regardless of dict order. Plain first-match silently mispriced every
        # model whose family prefix was inserted first (the opus 4.5+ 3x bug).
        best_rates = None
        best_len = -1
        for (prov, prefix), rates in MODEL_OVERRIDES.items():
            if prov == lookup_prov and match_model.startswith(prefix.lower()):
                if len(prefix) > best_len:
                    best_len = len(prefix)
                    best_rates = rates
        if best_rates is not None:
            return best_rates[0], best_rates[1], "model"

    # Fall back to provider baseline
    for info in PROVIDER_MAP.values():
        if info["name"] == prov_lower:
            return info["input_per_1m"], info["output_per_1m"], "provider_baseline"

    return 1.0, 3.0, "unknown_default"  # unknown provider — conservative default


# #2049: self-hosted / local model name hints. Routed to the "local" provider
# so _get_rates returns 0 (the user pays for hardware, not per token) instead
# of the conservative unknown-provider default.
# Self-hosted model name hints -> "local" provider (zero per-token cost). Only
# families that are overwhelmingly run locally (via ollama/lmstudio/etc.). NOT
# mistral/mixtral/qwen/deepseek: those have hosted paid APIs, so a bare name is
# routed to its provider (mistral) or the conservative non-zero default
# (qwen/deepseek) rather than silently priced at $0. A genuinely local instance
# should carry an explicit local prefix (e.g. "ollama/qwen2.5") to be free.
_LOCAL_MODEL_HINTS = (
    "llama", "phi", "gemma", "codellama",
)

# Meta cached-input rates per 1M, from the same published Meta Model API
# table as MODEL_OVERRIDES above. A flat multiplier cannot express these: the
# standard tier's cached rate is 0.12x its input rate while the contributor
# tier's is 0.02x, so one multiplier would misprice one of them by ~6x.
#
# Convention, VERIFIED against muse 1.0.3 rather than assumed: cached tokens
# sit INSIDE inputTokens, the OpenAI convention. The proof is in the wire —
# each `session/tokenUsage` leg's `cumulative.promptTokens` delta equals that
# leg's `inputTokens` exactly, cache included. So the cached slice REPLACES
# its ordinary input charge (as for openai) rather than adding to it (as for
# anthropic). Longest matching prefix wins, as in MODEL_OVERRIDES.
_META_CACHED_RATES: dict[str, float] = {
    "muse-spark-1.3-contributor": 0.002,
    "muse-spark-1.3": 0.15,
    "muse-spark-1.1": 0.15,
    "muse-spark": 0.15,
}


def _meta_cached_rate(model: str) -> float | None:
    """Published cached-input rate per 1M for a Meta model, or None."""
    name = (model or "").lower().split("/", 1)[-1]
    best, best_len = None, -1
    for prefix, rate in _META_CACHED_RATES.items():
        if name.startswith(prefix) and len(prefix) > best_len:
            best, best_len = rate, len(prefix)
    return best


# Anthropic prompt-cache multipliers, relative to the input rate:
# cache reads are ~0.1x input; 5-minute cache writes are ~1.25x input.
_CACHE_READ_MULT = 0.1
_CACHE_WRITE_MULT = 1.25


def provider_for_model(model: str) -> str:
    """Best-effort provider id for pricing from a model name (self-contained,
    daemon-safe — no dashboard import). Mirrors dashboard._provider_from_model
    and additionally routes self-hosted models to "local" (zero cost).

    Returns "" when nothing matches so callers can decide whether to fall back.
    """
    m = (model or "").strip().lower()
    if not m:
        return ""
    for prov in (
        "openai", "azure-openai", "anthropic", "google", "openrouter",
        "xai", "meta", "mistral", "moonshot", "deepseek", "cohere",
        "groq", "together",
    ):
        if m.startswith(prov + "/"):
            return prov
    if any(m.startswith(p + "/") for p in _LOCAL_PROVIDERS) or any(
        h in m for h in _LOCAL_MODEL_HINTS
    ):
        return "local"
    if "gpt" in m or "codex" in m or m.startswith(("o1", "o3", "o4")):
        return "openai"
    if "claude" in m:
        return "anthropic"
    if "gemini" in m:
        return "google"
    if "grok" in m:
        return "xai"
    # Mistral's hosted family (mistral-large/small/medium, mixtral, codestral)
    # has real per-token rates in the pricing table; route it instead of
    # treating it as free/local.
    if "mistral" in m or "mixtral" in m or "codestral" in m:
        return "mistral"
    # Ollama `name:tag` format (e.g. qwen3:8b, deepseek-r1:latest). Hosted
    # API ids never use colon-tag without a provider prefix; the colon with no
    # slash is a strong signal that the model is running locally on Ollama.
    if ":" in m and "/" not in m:
        return "local"
    if "muse-spark" in m:
        return "meta"
    return ""


# #2816 Auto smart routing: default SAME-PROVIDER cheap-task downgrade map.
# Keyed by a substring found in the source model name -> the cheaper family
# name to substitute in (kept as a family token so the auto-router can splice it
# into the original model string, preserving date suffixes where possible). Only
# downgrades WITHIN a provider (opus->haiku is anthropic-internal; gpt-4o->
# gpt-4o-mini is openai-internal). Used as the default for AutoRoutingConfig.
_AUTO_DOWNGRADE_MAP: dict[str, str] = {
    # Anthropic: heavy reasoning families -> haiku
    "opus": "haiku",
    "sonnet": "haiku",
    "claude-opus-4": "claude-3-5-haiku-latest",
    "claude-sonnet-4": "claude-3-5-haiku-latest",
    "claude-3-opus": "claude-3-5-haiku-latest",
    "claude-3-5-sonnet": "claude-3-5-haiku-latest",
    # OpenAI: gpt-4o -> gpt-4o-mini, o1 -> o1-mini
    "gpt-4o": "gpt-4o-mini",
    "gpt-4-turbo": "gpt-4o-mini",
    "gpt-4": "gpt-4o-mini",
    "o1": "o1-mini",
    # Gemini: pro -> flash
    "gemini-1.5-pro": "gemini-1.5-flash",
}


def default_auto_downgrade_map() -> dict[str, str]:
    """Return a copy of the default cheap-task downgrade map (#2816).

    Per-family same-provider substitution table derived from the pricing tables
    above (heavy families -> their cheap sibling). Callers may override per
    install via ``AutoRoutingConfig.downgrade_map``.
    """
    return dict(_AUTO_DOWNGRADE_MAP)


# Real, cheap model ids an auto-downgrade is allowed to resolve TO. A computed
# candidate (a full-id map target OR a family-spliced name) is only returned if
# it's in here. This is the safety backstop that prevents two hazards the review
# flagged: (a) a loose substring key (e.g. "o1") matching a different provider's
# model and substituting cross-provider; (b) a bare-family splice (the spec's own
# {"opus":"haiku"} example) synthesizing a NON-EXISTENT id like
# "claude-haiku-4-X" that the upstream would reject. A user map that targets a
# model not in this set simply no-ops (safe) rather than forwarding a bad id.
_KNOWN_DOWNGRADE_TARGETS: frozenset[str] = frozenset({
    # Anthropic
    "claude-3-5-haiku-latest", "claude-3-5-haiku-20241022", "claude-3-haiku-20240307",
    # OpenAI
    "gpt-4o-mini", "o1-mini", "o3-mini", "gpt-3.5-turbo",
    # Google
    "gemini-1.5-flash", "gemini-1.5-flash-8b", "gemini-2.0-flash",
})


def downgrade_model_name(model: str, downgrade_map: dict[str, str] | None = None) -> str:
    """Return a cheaper SAME-PROVIDER model for ``model`` or '' if none applies.

    Picks the MOST SPECIFIC (longest) matching key in ``downgrade_map`` whose
    substring is present in the (lower-cased) model name, resolves a candidate
    (full-id target as-is, or a family token spliced into the source id), then
    only returns it if it is (1) the SAME provider as the source AND (2) a
    recognised real model id (``_KNOWN_DOWNGRADE_TARGETS``). Those two guards stop
    a loose substring key downgrading cross-provider, and a splice synthesizing a
    non-existent id. Never raises; '' when nothing safe matches.
    """
    try:
        if not model:
            return ""
        dmap = downgrade_map if downgrade_map is not None else _AUTO_DOWNGRADE_MAP
        m = model.strip().lower()
        src_provider = provider_for_model(m)
        if not src_provider:
            return ""
        # Longest key first so "claude-3-5-sonnet" wins over bare "sonnet".
        for key in sorted(dmap.keys(), key=len, reverse=True):
            key_l = str(key).lower()
            if not key_l or key_l not in m:
                continue
            target = str(dmap[key] or "")
            if not target or target.lower() in m:
                # Already the cheap target (or empty) — keep looking.
                continue
            # Resolve a candidate model id: a full-looking id is used directly;
            # a bare family token is spliced in place of the matched key.
            if "-" in target or target.lower().startswith(("gpt", "claude", "gemini", "o1-", "o3-")):
                candidate = target
            else:
                candidate = re.sub(re.escape(key_l), target, m)
            cand_l = candidate.lower()
            if cand_l == m:
                continue
            # SAFETY GUARDS: same provider + recognised real model id.
            if provider_for_model(cand_l) != src_provider:
                continue
            if cand_l not in _KNOWN_DOWNGRADE_TARGETS:
                continue
            return candidate
        return ""
    except Exception:
        return ""


# TTS provider rates in USD per 1,000 characters (#3569).
# Source: official pricing pages as of 2026-07. These are approximate;
# actual costs may differ by voice tier or subscription level.
TTS_PROVIDER_RATES: dict[str, float] = {
    "openai":     0.015,   # tts-1 standard; tts-1-hd is $0.030 but use conservative default
    "openai-tts": 0.015,
    "elevenlabs": 0.100,   # Starter tier (~$0.10/1K chars); higher tiers are cheaper at volume
    "google":     0.016,   # WaveNet / Neural2; Standard voices are $0.004
    "google-tts": 0.016,
    "azure":      0.016,   # Azure Cognitive Services Neural TTS
    "amazon":     0.016,   # Amazon Polly Neural voices
    "polly":      0.016,
    "fish-audio": 0.015,   # Fish Audio S2.1 hosted streaming TTS (~$0.015/1K chars, #4429)
    "fish":       0.015,   # Short alias
    "fish-s2-pro": 0.0,    # Fish S2 Pro local reference-voice (self-hosted, no per-call API cost)
}


def estimate_tts_cost_usd(provider: str, char_count: int) -> float:
    """Return estimated TTS cost in USD for ``char_count`` characters.

    Uses ``TTS_PROVIDER_RATES`` (per 1K chars). Returns 0.0 for unknown
    providers or on any error rather than raising.
    """
    try:
        chars = _nonneg_count(char_count)
        prov = (provider or "").lower().strip()
        rate = TTS_PROVIDER_RATES.get(prov)
        if rate is None:
            # Longest-prefix match so "fish-s2-pro-local" beats "fish" and
            # "openai-tts-1-hd" matches "openai-tts" before "openai".
            for key, r in sorted(
                TTS_PROVIDER_RATES.items(), key=lambda kv: len(kv[0]), reverse=True
            ):
                if prov.startswith(key):
                    rate = r
                    break
        if rate is None or chars <= 0:
            return 0.0
        return round((chars / 1_000) * rate, 8)
    except Exception:
        return 0.0


def estimate_event_cost_usd(
    model: str,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    provider: str = "",
) -> float:
    """Cache-aware per-event cost in USD (#2049).

    Infers the provider from the model when not supplied — important because
    ``_get_rates`` needs the right provider (an empty provider falls through to
    the conservative unknown default and mis-prices). Anthropic cache counts
    are additional to input_tokens. OpenAI cache counts are INCLUDED in total
    input_tokens, so replace their ordinary input charge with the published
    cache rate. Unknown OpenAI models retain the provider baseline estimate.
    Local / self-hosted models resolve to 0. Never raises.
    """
    try:
        total_input = _nonneg_count(input_tokens)
        total_output = _nonneg_count(output_tokens)
        cache_read = _nonneg_count(cache_read_tokens)
        cache_write = _nonneg_count(cache_write_tokens)
        prov = (provider or provider_for_model(model)).strip().lower()
        input_rate, output_rate = _get_rates(prov, model)
        if input_rate == 0 and output_rate == 0:
            return 0.0
        cost = (
            (total_input / 1_000_000) * input_rate
            + (total_output / 1_000_000) * output_rate
        )
        if prov == "anthropic":
            cost += (cache_read / 1_000_000) * input_rate * _CACHE_READ_MULT
            cost += (cache_write / 1_000_000) * input_rate * _CACHE_WRITE_MULT
        elif prov == "meta":
            # Cached tokens are inside input_tokens (verified, see
            # _META_CACHED_RATES): swap the cached slice onto the cached rate.
            cached_rate = _meta_cached_rate(model)
            if cached_rate is not None:
                cached = min(total_input, cache_read)
                cost += cached / 1_000_000 * (cached_rate - input_rate)
        elif prov in ("openai", "azure-openai"):
            prices = _openai_prices(model)
            if prices is not None:
                # Astra's full-request long-context rates begin above 272K
                # input tokens. Callers must price per response, not a
                # session-wide sum that would cross this threshold falsely.
                astra = re.sub(r"-\d{4}-\d{2}-\d{2}$", "", (model or "").strip().lower().split("/", 1)[-1]) == "gpt-6-astra"
                if astra and total_input > 272000:
                    input_rate *= 2
                    output_rate *= 1.5
                    prices = (input_rate, output_rate, prices[2] * 2, prices[3] * 2)
                    cost = (total_input * input_rate + total_output * output_rate) / 1_000_000
                cached = min(total_input, cache_read)
                written = min(total_input - cached, cache_write)
                if prices[2] is not None:
                    cost += cached / 1_000_000 * (prices[2] - input_rate)
                if prices[3] is not None:
                    cost += written / 1_000_000 * (prices[3] - input_rate)
        return round(cost, 8)
    except Exception:
        return 0.0
