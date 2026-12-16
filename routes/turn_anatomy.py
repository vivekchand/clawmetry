"""routes/turn_anatomy.py — per-turn anatomy waterfall (PRD P0-3).

A *turn* is one round of agent work: the events between two consecutive
``prompt.submitted`` boundaries within a session (the human/scheduler prompt,
the model call(s) it triggered, every tool the model invoked with its
start→end duration, any context compaction, and the final reply).

This decomposes a session into those turns and emits, per turn, an ordered
list of *spans* laid out on the wall-clock timeline so the UI can draw a
horizontal waterfall (bar width ∝ duration). It also exposes a *stalled*
detector: sessions whose most recent turn has been running with no new event
for longer than a threshold (a long-running / stuck agent indicator).

Events-first by design: reads the OpenClaw events ClawMetry already ingests
into DuckDB (no OTLP exporter needed), via the daemon read proxy
(``local_store_via_daemon``) with a single-process read-only fallback — the
same DuckDB-first pattern as ``routes/tracing.py`` / ``routes/scheduler.py``.
Never 500s on empty data.

Endpoints (bp_turn_anatomy):
  GET /api/turn-anatomy?session_id=...  — ordered spans grouped per turn
  GET /api/turn-anatomy/stalled         — sessions whose latest turn is stalled
"""
from __future__ import annotations

from datetime import datetime, timezone
import math
import re

from flask import Blueprint, jsonify, request

from clawmetry import event_shape as _event_shape
from routes.tracing import _thinking_texts

bp_turn_anatomy = Blueprint("turn_anatomy", __name__)

# Pure-plumbing event types that never become a span of their own.
_PLUMBING_TYPES = frozenset({
    "session.started", "session.ended", "session.created",
    "model.changed", "thinking_level_change", "context.compiled",
    "agent.heartbeat", "queue-operation",
    # Claude Code native-telemetry events (WO-57) that carry no timeline
    # meaning of their own. ``assistant_response`` would read as a second
    # model call next to the request event; ``user_prompt`` is handled in
    # ``_classify`` (a boundary only when the transcript gave none).
    "assistant_response", "permission_mode_changed",
    "mcp_server_connection", "auth",
})

# Zero-width markers on the waterfall: they explain a gap rather than fill it.
_MARKER_TYPES = frozenset({"api_error", "api_refusal", "tool_decision"})

# How long (minutes) a session's latest turn may sit with no new event before
# we flag it as stalled / long-running.
_DEFAULT_STALL_MIN = 5


def _events_for(session_id=None, limit=14000):
    """Read events via the daemon proxy with a single-process RO fallback."""
    rows = None
    try:
        from routes.local_query import local_store_via_daemon
        if session_id:
            rows = local_store_via_daemon(
                "query_events", session_id=session_id, limit=limit)
        else:
            rows = local_store_via_daemon("query_events", limit=limit)
    except Exception:
        rows = None
    if rows is None:
        try:
            from clawmetry.config import is_local_store_read_enabled
            if not is_local_store_read_enabled():
                return None
            from clawmetry import local_store
            store = local_store.get_store(read_only=True)
            rows = (store.query_events(session_id=session_id, limit=limit)
                    if session_id else store.query_events(limit=limit))
        except Exception:
            rows = None
    # The proxy may wrap the list in an envelope depending on transport.
    if isinstance(rows, dict):
        rows = rows.get("result") or rows.get("rows") or []
    return rows


_COMPACT_TZ_RE = re.compile(r"([+-]\d{2})(\d{2})$")


def _safe_nonneg_int(v):
    """Return a non-negative int for numeric inputs; 0 for bool/NaN/inf/invalid."""
    if v is None or isinstance(v, bool):
        return 0
    if isinstance(v, float) and not math.isfinite(v):
        return 0
    try:
        iv = int(v)
    except (TypeError, ValueError, OverflowError):
        return 0
    return iv if iv > 0 else 0


def _safe_finite_float(v):
    """Return a finite float; 0.0 for bool/NaN/inf/invalid inputs."""
    if v is None or isinstance(v, bool):
        return 0.0
    try:
        fv = float(v)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return fv if math.isfinite(fv) else 0.0


def _ts_ms(ts):
    """Coerce an event ts (ISO-8601 string or epoch s/ms) to ms-since-epoch."""
    if ts is None or isinstance(ts, bool):
        return None
    if isinstance(ts, (int, float)):
        if not math.isfinite(ts):
            return None
        return int(ts * 1000) if abs(ts) < 1e12 else int(ts)
    s = str(ts).strip()
    if not s:
        return None
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    else:
        s = _COMPACT_TZ_RE.sub(r"\1:\2", s)
    dot = s.find(".")
    if dot != -1:
        end = dot + 1
        while end < len(s) and s[end].isdigit():
            end += 1
        frac_len = end - (dot + 1)
        if frac_len > 6:
            s = s[: dot + 7] + s[end:]
        elif frac_len in (1, 2, 4, 5):
            s = s[:end] + ("0" * (6 - frac_len)) + s[end:]
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def _now_ms():
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def _data(e):
    d = e.get("data")
    return d if isinstance(d, dict) else {}


def _classify(e, otlp_prompt_ok=False):
    """Classify an event into a turn-anatomy kind.

    ``otlp_prompt_ok``: treat a Claude Code ``user_prompt`` telemetry event
    as a prompt boundary. Only set when the session has NO transcript prompt
    (a daemon-free machine), otherwise every turn would be split twice.

    Handles BOTH OpenClaw v3 normalized types (prompt.submitted /
    model.completed / tool_call / tool_result) AND the multi-runtime adapter
    shapes (Claude Code, Codex, …) that emit ``message`` rows carrying the
    speaker in ``data.role``. This is a display classifier, not a row-dropping
    filter, so it never silent-zeros on either shape.

    Returns one of: 'prompt', 'model', 'tool_call', 'tool_result',
    'compaction', or '' (skip / plumbing).
    """
    et = (e.get("event_type") or "").lower()
    if et in _PLUMBING_TYPES:
        return ""
    if et == "user_prompt":
        return "prompt" if otlp_prompt_ok else ""
    if et in _MARKER_TYPES:
        return "marker"
    if et == "llm_call":
        # The receiver's api_request row (daemon-free intake / WO-57): a
        # model call with no transcript twin, else it would have been dropped.
        return "model"
    if et == "waiting_on_user":
        # Claude Code ``tool.blocked_on_user`` span: the agent sat waiting
        # for a human decision. Its own span kind, its own per-turn total.
        return "wait"
    if "compact" in et:
        return "compaction"
    d = _data(e)
    # Speaker / tool / error come from the ONE normaliser
    # (clawmetry.event_shape) rather than a private ``data.role`` sniff, so
    # a Claude Code ``tool_result`` block, a Codex ``tool_result`` row and an
    # OpenClaw ``tool.result`` event all land on the same span kind.
    shape = _event_shape.classify(et, d)
    role = shape["role"] or (d.get("role") or "").lower()

    # Tool plumbing first (a tool_call row may also have role=assistant).
    if "tool_result" in et or "tool_use_result" in et or role == "tool" \
            or shape["block_kind"] == "tool_result":
        return "tool_result"
    if "tool_call" in et or "tool.call" in et or d.get("tool_name") or d.get("tool_calls"):
        return "tool_call"

    # Prompt / user boundary. (``et.endswith("user")`` already covers an
    # exact ``"user"`` as well as v3-adjacent ``*user`` spellings; the v3
    # name ``prompt.submitted`` is matched first, so this never silent-zeros.)
    if "prompt.submitted" in et or et.endswith("user") \
            or (role == "user" and et in ("message", "text")):
        return "prompt"

    # Model call / assistant reply.
    if "model.completed" in et or "assistant" in et \
            or (role == "assistant" and et in ("message", "text")):
        return "model"

    if et == "thinking" or shape["block_kind"] == "thinking":
        # Its own kind: the reasoning that drove the next action, never folded
        # into "model" (a model call is what the thinking produced).
        return "thinking"
    if role == "user" and shape["block_kind"] == "text" and shape["text"]:
        return "prompt"
    if role == "assistant" and shape["block_kind"] in ("text", "tool_use"):
        return "model"
    return ""


def _tool_name(e):
    shape = _event_shape.classify(e.get("event_type"), _data(e))
    if shape["tool_name"]:
        return shape["tool_name"]
    if shape["tool_uses"]:
        n = shape["tool_uses"][0].get("name")
        if n:
            return str(n).replace("mcp__openclaw__", "")
    return "tool"


def _tool_use_ids(e):
    """tool_use ids this event opens (a tool_call) — for start→end matching."""
    d = _data(e)
    ids = []
    tcs = d.get("tool_calls")
    if isinstance(tcs, list):
        for tc in tcs:
            if isinstance(tc, dict) and tc.get("id"):
                ids.append(str(tc["id"]))
    return ids


def _tool_result_id(e):
    """tool_use id this tool_result closes (the join key)."""
    d = _data(e)
    ex = d.get("extra") if isinstance(d.get("extra"), dict) else {}
    return ex.get("toolUseId") or ex.get("tool_use_id") or d.get("tool_use_id")


def _is_error(e):
    d = _data(e)
    if _event_shape.classify(e.get("event_type"), d)["is_error"]:
        return True
    ex = d.get("extra") if isinstance(d.get("extra"), dict) else {}
    return bool(ex.get("isError") or d.get("isError") or d.get("is_error")
                or (e.get("event_type") or "").endswith("error"))


def _prompt_text(e):
    d = _data(e)
    for k in ("finalPromptText", "content"):
        v = d.get(k)
        if isinstance(v, str) and v.strip():
            return v
    msg = d.get("message")
    if isinstance(msg, dict) and isinstance(msg.get("content"), str):
        return msg["content"]
    return ""


def _build_turns(rows):
    """Decompose a session's events into ordered turns of waterfall spans.

    A turn starts at each ``prompt`` boundary (the first turn also absorbs any
    pre-prompt events). Within a turn we emit spans in wall-clock order:
    prompt → model call(s) → each tool (start at its tool_call, end at the
    matching tool_result) → compaction → reply. Each span's ``ended_ms`` is the
    next event's ts (so a bar's width is the wall-clock gap until the next
    activity); a tool span instead ends at its matched result.
    """
    if not isinstance(rows, list):
        return []
    rows = [e for e in rows if isinstance(e, dict)]
    # A Claude Code ``user_prompt`` telemetry event is a boundary only when
    # the transcript gave none (daemon-free machine, WO-57).
    otlp_prompt_ok = not any(_classify(e) == "prompt" for e in rows)
    evs = sorted(
        (e for e in rows if _classify(e, otlp_prompt_ok)),
        key=lambda e: _ts_ms(e.get("ts")) or 0,
    )
    if not evs:
        return []
    start_ms = [(_ts_ms(e.get("ts")) or 0) for e in evs]

    # Partition into turns on each prompt boundary.
    turns = []
    cur = None
    for i, e in enumerate(evs):
        kind = _classify(e, otlp_prompt_ok)
        if kind == "prompt" or cur is None:
            if kind == "prompt" or not turns:
                cur = {"events": [], "idx": []}
                turns.append(cur)
        cur["events"].append(e)
        cur["idx"].append(i)

    out = []
    for tn, turn in enumerate(turns):
        spans = []
        tool_open = {}  # tool_use_id -> span (awaiting its result)
        t_starts = [start_ms[i] for i in turn["idx"]]
        turn_start = min(t_starts) if t_starts else None
        turn_end = max(t_starts) if t_starts else None
        n = len(turn["events"])
        for j, e in enumerate(turn["events"]):
            gi = turn["idx"][j]
            kind = _classify(e, otlp_prompt_ok)
            s_ms = start_ms[gi]
            # Default end = next event's start within the WHOLE session.
            nxt = start_ms[gi + 1] if gi + 1 < len(start_ms) else s_ms
            tokens = _safe_nonneg_int(e.get("token_count"))
            # cost_usd is daemon-stamped on every event at ingest (same column
            # the tracing waterfall + tool catalog read). Turn anatomy never
            # carried it, so the user couldn't see which span was expensive
            # (#web-accuracy). Read it directly here and roll it up per turn.
            cost = _safe_finite_float(e.get("cost_usd"))
            model = e.get("model") or _data(e).get("model") or ""

            if kind == "tool_result":
                # Close the matching open tool span; this row is not its own span.
                rid = _tool_result_id(e)
                sp = tool_open.pop(rid, None) if rid else None
                if sp is not None:
                    sp["ended_ms"] = s_ms
                    sp["duration_ms"] = max(0, s_ms - sp["started_ms"])
                    if _is_error(e):
                        sp["status"] = "error"
                else:
                    # Orphan result (no matching open tool_call captured) — show
                    # it as a zero-width tool span so nothing is silently lost.
                    spans.append({
                        "kind": "tool", "label": _tool_name(e) + " result",
                        "started_ms": s_ms, "ended_ms": s_ms, "duration_ms": 0,
                        "status": "error" if _is_error(e) else "ok",
                    })
                continue

            if kind == "tool_call":
                sp = {
                    "kind": "tool", "label": _tool_name(e),
                    "started_ms": s_ms, "ended_ms": nxt,
                    "duration_ms": max(0, nxt - s_ms),
                    "tokens": tokens or None,
                    "cost": cost or None,
                    "status": "error" if _is_error(e) else "ok",
                }
                spans.append(sp)
                # Register every tool_use id this call opened so its result closes it.
                for tuid in _tool_use_ids(e):
                    tool_open[tuid] = sp
                continue

            if kind == "marker":
                d = _data(e)
                et = (e.get("event_type") or "").lower()
                if et == "api_error":
                    label = "API error" + (f" {d.get('status_code')}" if d.get("status_code") else "")
                elif et == "api_refusal":
                    label = "API refusal"
                else:
                    label = f"{d.get('tool') or 'tool'} {d.get('decision') or 'rejected'}"
                    if d.get("source"):
                        label += f" by {d['source']}"
                spans.append({
                    "kind": "marker", "label": label,
                    "started_ms": s_ms, "ended_ms": s_ms, "duration_ms": 0,
                    "status": "error" if et == "api_error" else "ok",
                })
                continue

            if kind == "wait":
                _w = max(0.0, _safe_finite_float(_data(e).get("duration_ms")))
                _tool = _data(e).get("tool") or ""
                spans.append({
                    "kind": "wait",
                    "label": "waiting on you" + (f" ({_tool})" if _tool else ""),
                    "started_ms": s_ms, "ended_ms": s_ms + int(_w),
                    "duration_ms": int(_w), "status": "ok",
                })
                continue

            if kind == "thinking":
                _txt = _data(e).get("content")
                spans.append({
                    "kind": "thinking", "label": "thinking",
                    "started_ms": s_ms, "ended_ms": nxt,
                    "duration_ms": max(0, nxt - s_ms), "status": "ok",
                    "text": (str(_txt)[:600] if isinstance(_txt, str) else ""),
                })
                continue

            if kind == "compaction":
                spans.append({
                    "kind": "compaction", "label": "context compaction",
                    "started_ms": s_ms, "ended_ms": nxt,
                    "duration_ms": max(0, nxt - s_ms), "status": "ok",
                })
                continue

            if kind == "prompt":
                txt = _prompt_text(e)
                if not txt and (e.get("event_type") or "").lower() == "user_prompt":
                    _n = _data(e).get("prompt_length")
                    txt = f"prompt ({_n} chars)" if _n else "prompt"
                spans.append({
                    "kind": "prompt",
                    "label": (txt[:80] or "prompt").replace("\n", " "),
                    "started_ms": s_ms, "ended_ms": nxt,
                    "duration_ms": max(0, nxt - s_ms), "status": "ok",
                })
                continue

            # Thinking blocks carried inside the assistant message (OpenClaw
            # content lists, extra.thinking) get their own span ahead of the
            # model span so the reasoning is never hidden inside "model call".
            for _think in _thinking_texts(_data(e)):
                spans.append({
                    "kind": "thinking", "label": "thinking",
                    "started_ms": s_ms, "ended_ms": nxt,
                    "duration_ms": max(0, nxt - s_ms), "status": "ok",
                    "text": _think[:600],
                })

            # model: the last model event of the turn is the reply.
            is_last = (j == n - 1)
            spans.append({
                "kind": "reply" if is_last else "model",
                "label": ("reply" if is_last else "model call")
                         + (" " + model if model else ""),
                "started_ms": s_ms, "ended_ms": nxt,
                "duration_ms": max(0, nxt - s_ms),
                "tokens": tokens or None, "cost": cost or None,
                "model": model or None,
                "status": "error" if _is_error(e) else "ok",
            })

        # Any tool still open at turn end never got a result → leave it ending
        # at the turn boundary (best-effort) so its bar is still drawn.
        for sp in tool_open.values():
            if sp.get("ended_ms") in (None, sp["started_ms"]) and turn_end:
                sp["ended_ms"] = turn_end
                sp["duration_ms"] = max(0, turn_end - sp["started_ms"])

        prompt_label = next(
            (s["label"] for s in spans if s["kind"] == "prompt"), "")
        tool_count = sum(1 for s in spans if s["kind"] == "tool")
        total_tokens = sum(int(s.get("tokens") or 0) for s in spans)
        total_cost = sum(float(s.get("cost") or 0.0) for s in spans)
        has_error = any(s.get("status") == "error" for s in spans)
        # Time the agent spent blocked on a human this turn. Present only
        # when a Claude Code ``blocked_on_user`` span was received (WO-57);
        # absent spans give no figure, never a zero that reads as "instant".
        _wait_spans = [s for s in spans if s["kind"] == "wait"]
        waiting_on_you_ms = (
            sum(int(s.get("duration_ms") or 0) for s in _wait_spans)
            if _wait_spans else None
        )
        out.append({
            "turn": tn + 1,
            "started_ms": turn_start,
            "ended_ms": turn_end,
            "duration_ms": (turn_end - turn_start) if (turn_start and turn_end) else 0,
            "prompt": prompt_label,
            "tool_count": tool_count,
            "total_tokens": total_tokens,
            "total_cost": round(total_cost, 6),
            "span_count": len(spans),
            "status": "error" if has_error else "ok",
            "waiting_on_you_ms": waiting_on_you_ms,
            "spans": spans,
        })
    return out


@bp_turn_anatomy.route("/api/turn-anatomy")
def api_turn_anatomy():
    """Per-turn anatomy for one session.

    Query: ``session_id`` (required). Returns ``{session_id, turns, _source}``
    where each turn carries ordered ``spans``. Never 500s — a missing session
    or unreadable store returns an empty ``turns`` list (HTTP 200).
    """
    session_id = (request.args.get("session_id") or "").strip()
    if not session_id:
        return jsonify({"error": "session_id required", "turns": []}), 400
    try:
        limit = max(1, min(20000, int(request.args.get("limit", 14000))))
    except (TypeError, ValueError):
        limit = 14000

    rows = _events_for(session_id=session_id, limit=limit)
    if rows is None:
        return jsonify({"available": False, "session_id": session_id, "turns": []})

    turns = _build_turns(rows)
    return jsonify({
        "available": True,
        "session_id": session_id,
        "turns": turns,
        "turn_count": len(turns),
        "reasoning": _reasoning_summary(session_id, turns),
        "_source": "local_store",
    })


def _reasoning_summary(session_id, turns):
    """Thinking-span count plus the adapter's declared reasoning coverage, so
    the UI can say "not exposed by <runtime>" instead of showing a gap."""
    runtime = session_id.split(":", 1)[0].lower() if ":" in session_id else "openclaw"
    try:
        from routes.trail import coverage_for_runtime
        cov = coverage_for_runtime(runtime)
    except Exception:
        cov = {"reasoning": "unknown", "note": ""}
    n = sum(1 for t in turns for sp in (t.get("spans") or []) if sp.get("kind") == "thinking")
    return {"runtime": runtime, "span_count": n,
            "coverage": cov.get("reasoning", "unknown"), "note": cov.get("note", "")}


@bp_turn_anatomy.route("/api/turn-anatomy/stalled")
def api_turn_anatomy_stalled():
    """Sessions whose most recent turn is stalled / long-running.

    A session is stalled when its latest event is older than ``min`` minutes
    (default 5) but the latest turn never reached a terminal reply — i.e. the
    agent appears stuck mid-turn. Scans a bounded recent window of events.
    Returns ``{stalled:[...], threshold_min, _source}``; never 500s.
    """
    try:
        stall_min = max(1, min(1440, int(request.args.get("min", _DEFAULT_STALL_MIN))))
    except (TypeError, ValueError):
        stall_min = _DEFAULT_STALL_MIN
    threshold_ms = stall_min * 60 * 1000
    now = _now_ms()

    rows = _events_for(limit=6000)
    if rows is None:
        return jsonify({"available": False, "stalled": [], "threshold_min": stall_min})

    if not isinstance(rows, list):
        rows = []
    by_sid = {}
    for e in rows:
        if not isinstance(e, dict):
            continue
        raw_sid = e.get("session_id")
        sid = raw_sid.strip() if isinstance(raw_sid, str) else ""
        if not sid:
            continue
        by_sid.setdefault(sid, []).append(e)

    stalled = []
    for sid, evs in by_sid.items():
        kinds = [(k, _ts_ms(e.get("ts"))) for e in evs for k in (_classify(e),) if k]
        if not kinds:
            continue
        last_ms = max((ms for _, ms in kinds if ms), default=None)
        if last_ms is None:
            continue
        idle_ms = now - last_ms
        if idle_ms < threshold_ms:
            continue
        # Terminal if the latest classified event is a reply/model with no
        # tool still pending. We approximate "running" as: the last event in
        # the turn is a prompt or an unresolved tool_call (waiting).
        kinds_only = [k for k, _ in sorted(
            ((k, ms or 0) for k, ms in kinds), key=lambda x: x[1])]
        last_kind = kinds_only[-1] if kinds_only else ""
        # Count tool_call vs tool_result to detect an unresolved tool.
        opened = sum(1 for k in kinds_only if k == "tool_call")
        closed = sum(1 for k in kinds_only if k == "tool_result")
        pending_tool = opened > closed
        running = last_kind in ("prompt", "tool_call", "model", "thinking") or pending_tool
        if not running:
            continue
        stalled.append({
            "session_id": sid,
            "last_event_ms": last_ms,
            "idle_ms": idle_ms,
            "idle_min": round(idle_ms / 60000, 1),
            "last_kind": last_kind,
            "pending_tool": pending_tool,
            "event_count": len(evs),
        })

    stalled.sort(key=lambda s: s["idle_ms"], reverse=True)
    return jsonify({
        "available": True,
        "stalled": stalled,
        "threshold_min": stall_min,
        "_source": "local_store",
    })
