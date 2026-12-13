"""
clawmetry.track — Zero-config HTTP interceptor for LLM cost tracking.

Activates ClawMetry's HTTP monkey-patching on import so any Python script
automatically gets per-call cost logging and a session summary at exit.

Usage:
    import clawmetry.track          # explicit — activate immediately

    CLAWMETRY_TRACK=1 python ...    # env-var — activate via clawmetry.__init__

The underlying implementation lives in clawmetry.interceptor.
This module is the user-facing shorthand that GH #374 introduced.
"""
from __future__ import annotations

import os as _os

# Allow opting out even when this module is explicitly imported
_disabled = _os.environ.get("CLAWMETRY_NO_INTERCEPT", "").strip().lower() in ("1", "true", "yes")

if not _disabled:
    try:
        from clawmetry.interceptor import activate as _activate
        _activate()
    except Exception:
        pass  # never crash on import


def get_stats() -> dict:
    """What this process has captured so far.

    Keys: ``calls``, ``input_tokens``, ``output_tokens``, ``total_tokens``,
    ``reasoning_tokens``, ``cost_usd`` (the sum of every recorded cost, model
    and speech calls), ``priced_calls`` and ``unpriced_calls`` (model calls
    with and without a recorded cost; the second is never counted as zero),
    ``cache_read_tokens``, ``cache_write_tokens``, ``usage_unreported_calls``
    (calls whose provider sent no usage, a stream that was not asked for it
    included), ``tts_calls``, ``external_calls``, ``dropped`` and ``since``.

    Reading the counters never activates interception: with
    ``CLAWMETRY_NO_INTERCEPT=1`` this stays at zero and patches nothing.
    """
    try:
        from clawmetry import interceptor_stats
        return interceptor_stats.snapshot()
    except Exception:
        return {}


def reset_stats() -> None:
    """Start the counters returned by :func:`get_stats` again from zero."""
    try:
        from clawmetry import interceptor_stats
        interceptor_stats.reset()
    except Exception:
        pass


def set_source(name: str) -> None:
    """Tag every intercepted LLM call with a named source — your production
    agent's name (e.g. "support-agent"). Makes an out-loop agent built on any
    SDK (OpenAI Agents, LangChain, Vercel AI SDK, E2B, …) a first-class source
    in ClawMetry, so you can attribute cost per product. Equivalent to setting
    the ``CLAWMETRY_SOURCE`` env var.

    Usage::

        import clawmetry.track
        clawmetry.track.set_source("support-agent")
    """
    try:
        from clawmetry.interceptor import set_source as _set
        _set(name)
    except Exception:
        pass


__all__ = ["get_stats", "reset_stats", "set_source"]
