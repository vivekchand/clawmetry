"""In-process counters for what the HTTP interceptor captured.

``clawmetry.track.get_stats()`` is documented as returning calls, tokens and
cost for the running program. The counters are fed from the one place every
intercepted event is written, and only for events that reached the JSONL the
daemon tails, so the figure reconciles with what the daemon can ingest.

A call with no known price is counted in ``unpriced_calls`` rather than as a
cost of zero: a known zero and an unknown must stay distinguishable.
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any, Dict

_lock = threading.Lock()
_INT_KEYS = (
    "calls", "input_tokens", "output_tokens", "total_tokens",
    "reasoning_tokens", "priced_calls", "unpriced_calls", "tts_calls",
    "external_calls", "dropped", "cache_read_tokens", "cache_write_tokens",
    "usage_unreported_calls",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fresh() -> Dict[str, Any]:
    stats: Dict[str, Any] = {key: 0 for key in _INT_KEYS}
    stats["cost_usd"] = 0.0
    stats["since"] = _now()
    return stats


_stats = _fresh()


def _int(value) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    try:
        return max(int(value), 0)
    except (ValueError, OverflowError):
        return 0


def _cost(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if value == value and 0 <= value < float("inf") else None


def record(event) -> None:
    """Count one event that was written. Never raises."""
    try:
        if not isinstance(event, dict):
            return
        kind = event.get("type")
        cost = _cost(event.get("cost_usd"))
        with _lock:
            if kind == "llm_call":
                _stats["calls"] += 1
                inp, out = _int(event.get("input_tokens")), _int(event.get("output_tokens"))
                _stats["input_tokens"] += inp
                _stats["output_tokens"] += out
                _stats["total_tokens"] += inp + out
                _stats["reasoning_tokens"] += _int(event.get("reasoning_tokens"))
                _stats["cache_read_tokens"] += _int(event.get("cache_read_tokens"))
                _stats["cache_write_tokens"] += _int(event.get("cache_write_tokens"))
                if event.get("usage_reported") is False:
                    _stats["usage_unreported_calls"] += 1
                _stats["priced_calls" if cost is not None else "unpriced_calls"] += 1
            elif kind == "tts_call":
                _stats["tts_calls"] += 1
            elif kind == "external_api_call":
                _stats["external_calls"] += 1
                return
            else:
                return
            if cost is not None:
                _stats["cost_usd"] = round(_stats["cost_usd"] + cost, 10)
    except Exception:
        pass


def record_dropped() -> None:
    """Count one event that could not be written. Never raises."""
    try:
        with _lock:
            _stats["dropped"] += 1
    except Exception:
        pass


def snapshot() -> Dict[str, Any]:
    with _lock:
        return dict(_stats)


def reset() -> None:
    global _stats
    with _lock:
        _stats = _fresh()
