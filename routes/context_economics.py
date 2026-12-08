"""routes/context_economics.py — context-window economics (PRD P1-2).

Surfaces the cost of the context window itself: how full each agent turn's
prompt got, when OpenClaw compacted (proactively vs forced by an overflow
error), how many tokens each compaction reclaimed, and which sessions keep
slamming into the wall (overflow-then-retry).

  GET /api/context-economics?session_id=...

Returns ``{utilization, compactions, overflow_sessions, summary, _source}``.
Reads go through the daemon proxy (the daemon owns the DuckDB writer lock)
with a single-process direct-read fallback — the same pattern as
``routes/scheduler.py`` / ``routes/agents.py``. NEVER 500s on empty data: a
fresh sync (no compactions yet, or OpenClaw running under its context limit)
returns empty lists so the tab renders an honest "no compactions yet" state.
"""
from __future__ import annotations

import math

from flask import Blueprint, jsonify, request

bp_context_economics = Blueprint("context_economics", __name__)


def _ls_call(method_name: str, **kwargs):
    """Cross-process LocalStore call with single-process fallback (issue #1088)."""
    try:
        from routes.local_query import local_store_via_daemon
        result = local_store_via_daemon(method_name, **kwargs)
        if result is not None:
            return result
    except Exception:
        pass
    try:
        from clawmetry import local_store
        store = local_store.get_store(read_only=True)
        return getattr(store, method_name)(**kwargs)
    except Exception:
        return None


def _coerce(payload):
    """``local_store_via_daemon`` returns the raw method result (a dict) or a
    ``{"result": {...}}`` envelope depending on transport — normalise both."""
    if isinstance(payload, dict) and "result" in payload and isinstance(payload["result"], dict):
        return payload["result"]
    return payload if isinstance(payload, dict) else {}


def _dict_rows(value) -> list[dict]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _finite_float(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _safe_int(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


@bp_context_economics.route("/api/context-economics")
def api_context_economics():
    """Context-window economics bundle.

    Query params:
      * ``session_id`` — scope the utilization gauge to one conversation
        (the UI session picker / clickable chips). Compactions + overflow
        flags are computed workspace-wide; the route filters them to the
        picked session here so the chips/list stay coherent with the gauge.
      * ``runtime`` — scope everything to one runtime's sessions (the
        global runtime switcher). Server-side, same prefix contract as the
        snapshot's ``contextEconomics.byRuntime`` slice on cloud.
      * ``limit`` — max utilization points (<=2000, default 400).

    The ``summary`` block is a small derived rollup the tab paints as chips:
    compaction count, overflow count, total tokens reclaimed, peak window %.
    """
    session_id = (request.args.get("session_id") or "").strip() or None
    runtime = (request.args.get("runtime") or "").strip() or None
    if runtime and runtime.lower() == "all":
        runtime = None
    try:
        limit = max(1, min(2000, int(request.args.get("limit", 400))))
    except (TypeError, ValueError):
        limit = 400

    kwargs = {"session_id": session_id, "util_limit": limit}
    if runtime:
        # Only sent when set: an older daemon wheel without the kwarg
        # 400s the proxy call and _ls_call falls back to a direct read.
        kwargs["runtime"] = runtime
    data = _coerce(_ls_call("query_context_economics", **kwargs))
    utilization = _dict_rows(data.get("utilization"))
    compactions = _dict_rows(data.get("compactions"))
    overflow_sessions = _dict_rows(data.get("overflow_sessions"))

    # When a session is picked, scope compactions and overflow flags to it so
    # the list and summary chips match the gauge.
    if session_id:
        compactions = [
            c for c in compactions if str(c.get("session_id")) == session_id
        ]
        overflow_sessions = [
            o for o in overflow_sessions if str(o.get("session_id")) == session_id
        ]

    # Session chips for the picker: distinct sessions seen in the gauge,
    # most-recent first, with their peak utilization %.
    chips: dict[str, dict] = {}
    for u in utilization:
        sid = str(u.get("session_id") or "")
        if not sid:
            continue
        entry = chips.setdefault(sid, {"session_id": sid, "peak_pct": 0.0, "ts": ""})
        pct = _finite_float(u.get("pct"))
        if pct is not None:
            entry["peak_pct"] = max(entry["peak_pct"], pct)
        ts = str(u.get("ts") or "")
        if ts > entry["ts"]:
            entry["ts"] = ts
    session_chips = sorted(chips.values(), key=lambda c: c["ts"], reverse=True)

    known_reclaimed = [
        val for c in compactions
        if c.get("measurement_status") == "observed"
        for val in (_safe_int(c.get("reclaimed")),) if val is not None
    ]
    total_reclaimed = sum(known_reclaimed)
    overflow_count = sum(1 for c in compactions if c.get("trigger") == "overflow")
    valid_pcts = [p for u in utilization for p in (_finite_float(u.get("pct")),) if p is not None]
    peak_pct = max(valid_pcts, default=None)
    summary = {
        "compaction_count":     len(compactions),
        "overflow_count":       overflow_count,
        "proactive_count":      len(compactions) - overflow_count,
        "total_reclaimed":      total_reclaimed,
        "reclaimed_data_available": bool(known_reclaimed),
        "reclaimed_known_count": len(known_reclaimed),
        "peak_pct":             round(peak_pct, 2) if peak_pct is not None else None,
        "overflow_sessions":    len(overflow_sessions),
        "utilization_points":   len(utilization),
    }

    return jsonify({
        "utilization":       utilization,
        "compactions":       compactions,
        "overflow_sessions": overflow_sessions,
        "session_chips":     session_chips,
        "summary":           summary,
        "_source":           "local_store",
    })


@bp_context_economics.route("/api/context-coverage")
def api_context_coverage():
    """Per-runtime honesty map for the blowout numbers.

    ``GET /api/context-coverage?since=<iso>``

    A "compactions: 0" tile means two different things depending on the
    runtime — a clean run, or no way to see one. This endpoint says which,
    per runtime per signal, so the UI can render a blind spot as a blind spot
    instead of as a reassuring zero. See ``clawmetry/context_coverage.py``.

    Returns ``{runtimes: [...], summary: {...}}``. Only runtimes actually
    present in this store are listed. Never 500s: an unreachable store
    returns empty rows and the tab renders an honest empty state.
    """
    since = (request.args.get("since") or "").strip() or None
    data = _coerce(_ls_call("query_context_coverage", since=since))
    rows = _dict_rows(data.get("runtimes"))
    raw_summary = data.get("summary")
    summary = raw_summary if isinstance(raw_summary, dict) and raw_summary else {
        "runtimes": 0, "fully_observable": 0, "partially_observable": 0,
        "signals": ["utilization", "compaction", "overflow"],
    }
    return jsonify({
        "runtimes": rows,
        "summary": summary,
        "_source": "local_store",
    })
