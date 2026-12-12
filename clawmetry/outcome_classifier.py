"""
clawmetry/outcome_classifier.py — Auto-label every session with an outcome.

Issue #1614 (OpenClaw blog "Four Pillars" — Outcome Measurement). Without
this, ClawMetry shows tokens + cost (activity) but can't answer the question
users actually care about: *"did this agent actually work?"*.

Pure functions only. Stateless. Tested independently from DuckDB.

Outcomes (5-way):
  success         — agent finished and nothing went wrong
  failed          — last billable turn surfaced an error OR last assistant
                    message contains structured failure markers
  escalated       — a human-approval gate fired for this session
                    (cross-references the ``approvals`` table — caller passes
                    the matching rows in)
  tool_call_stuck — a tool was invoked but its terminal result event never
                    arrived after ``TOOL_CALL_STUCK_SECONDS`` (default 120s).
                    Matches OpenClaw's ``blocked_tool_call`` failure class
                    (issue #1648) but works for any provider/adapter.
  cognitive_loop  — agent emitted N>=3 near-identical assistant messages
                    inside a 10-minute window with no new tool name and no
                    new file path between them (recursive self-validation,
                    issue #1706). Fires BEFORE ``ongoing`` because a still-
                    chattering session that's not making forward progress is
                    no longer healthily ongoing.
  ongoing         — the agent is WORKING right now. Asserted from a live
                    process when the caller can probe one; otherwise
                    inferred from a recent last event (default <5 min).
  waiting         — the process is alive but sitting at its prompt with
                    nothing to do. Only ever asserted from a live probe:
                    a transcript cannot tell "waiting for a person" from
                    "the terminal was closed", and guessing produced the
                    bug this label exists to fix (a nine-hour-dead session
                    still reading "Still running").

``ongoing`` and ``waiting`` are the only labels that decay. Both describe a
process, not a transcript, so a caller that stores them MUST re-resolve them
rather than treat the stamp as final — see ``TIME_DEPENDENT_OUTCOMES``.

Defaults are conservative on purpose (per memory
``feedback_synthetic_tests_missed_real_event_shape``): when uncertain we
err toward ``success`` rather than mark a working session as failed. False
negatives are worse than false positives here — users notice spurious
"failed" badges, they don't notice a slightly inflated success rate.

Confidence (0.0-1.0): how sure we are. Hard signals (explicit error flag,
matching approval row, terminal session.ended) → 0.9+. Heuristic signals
(string match on assistant text) → 0.55-0.75. The dashboard tile can hide
low-confidence ``failed`` labels from the headline number without dropping
them from the drill-down list.
"""

from __future__ import annotations

import math
import re
import time
from datetime import datetime, timezone
from typing import Any

# Outcome enum (frozen strings — these land in DuckDB and the wire API).
OUTCOME_SUCCESS = "success"
OUTCOME_FAILED = "failed"
OUTCOME_ESCALATED = "escalated"
OUTCOME_COGNITIVE_LOOP = "cognitive_loop"
OUTCOME_ONGOING = "ongoing"
OUTCOME_WAITING = "waiting"
OUTCOME_TOOL_CALL_STUCK = "tool_call_stuck"

VALID_OUTCOMES = frozenset({
    OUTCOME_SUCCESS, OUTCOME_FAILED, OUTCOME_ESCALATED,
    OUTCOME_TOOL_CALL_STUCK, OUTCOME_COGNITIVE_LOOP, OUTCOME_ONGOING,
    OUTCOME_WAITING,
})

# Labels that describe a session that has not finished. Every rate that
# divides by "sessions that ended" must exclude all of them — a session
# sitting at its prompt is no more a success than one mid-turn.
IN_FLIGHT_OUTCOMES = frozenset({OUTCOME_ONGOING, OUTCOME_WAITING})

# Labels whose truth changes with the clock alone. Every other label is a
# statement about a transcript that will read the same tomorrow; these two
# are statements about a process, and go stale the moment it exits. Readers
# use this to decide what must be re-resolved rather than trusted.
TIME_DEPENDENT_OUTCOMES = IN_FLIGHT_OUTCOMES

# Liveness verdicts accepted by ``classify_session(live=...)``. They mirror
# ``clawmetry.process_control.LIVE_*`` without importing it: the classifier
# stays a pure function over values its caller supplies.
LIVE_BUSY = "busy"
LIVE_IDLE = "idle"
LIVE_DEAD = "dead"

# How long after the last event we still call a session "ongoing".
# 5 min matches the brain-stream / activity heuristic used elsewhere.
ONGOING_RECENT_SECONDS = 5 * 60

# Cognitive-loop detector tunables (issue #1706). Defaults match the
# OpenClaw blog post acceptance criteria: 3+ near-identical assistant
# messages in a 10-minute window, no new tool/file invoked in between.
COGNITIVE_LOOP_WINDOW_SECONDS = 600
COGNITIVE_LOOP_SIMILARITY_THRESHOLD = 0.85
COGNITIVE_LOOP_MIN_REPEATS = 3

# How long an unanswered tool invocation must sit before we classify the
# session as ``tool_call_stuck`` (#1648). 120s matches the OpenClaw
# ``blocked_tool_call`` triage default.
TOOL_CALL_STUCK_SECONDS = 120

# Default failure-text patterns (case-insensitive substring). Override via
# CLAWMETRY_OUTCOME_FAILURE_PATTERNS=pat1|pat2|... env var if needed.
# Conservative on purpose — every entry here is something a working agent
# would NOT normally say in its final turn.
_DEFAULT_FAILURE_PATTERNS = (
    "i couldn't complete",
    "i can't complete",
    "i was unable to",
    "i'm unable to",
    "failed to",
    "i don't have permission",
    "i don't have access",
    "operation aborted",
    "task failed",
    "unable to proceed",
)


def _failure_patterns() -> tuple[str, ...]:
    """Read failure patterns from env if set, else use the defaults."""
    import os
    raw = os.environ.get("CLAWMETRY_OUTCOME_FAILURE_PATTERNS")
    if not raw:
        return _DEFAULT_FAILURE_PATTERNS
    pats = tuple(p.strip().lower() for p in raw.split("|") if p.strip())
    return pats or _DEFAULT_FAILURE_PATTERNS


_ISO_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")
_FRAC_RE = re.compile(r"\.(\d+)")


def _iso_to_epoch(ts: Any) -> float:
    """Best-effort ISO-8601 or numeric epoch to UTC seconds; 0.0 on failure."""
    if ts is None or isinstance(ts, bool):
        return 0.0
    if isinstance(ts, (int, float)):
        val = float(ts)
        if not math.isfinite(val):
            return 0.0
        # Already epoch. Heuristic: ms vs s by magnitude (>1e12 == ms).
        return val / 1000.0 if val > 1e12 else val
    if not isinstance(ts, str):
        return 0.0
    s = ts.strip()
    if not s:
        return 0.0
    try:
        iso = s[:-1] + "+00:00" if s.endswith(("Z", "z")) else s
        iso = _FRAC_RE.sub(lambda m: "." + (m.group(1) + "000000")[:6], iso, count=1)
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        try:
            val = float(s)
        except (TypeError, ValueError):
            return 0.0
        if not math.isfinite(val):
            return 0.0
        return val / 1000.0 if val > 1e12 else val


def _sort_events(events: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Filter to dict events and sort chronologically by parsed UTC epoch."""
    evs = [ev for ev in (events or []) if isinstance(ev, dict)]
    evs.sort(key=lambda e: _iso_to_epoch(e.get("ts")))
    return evs


def _message_role(data: Any) -> str | None:
    """Extract normalized role from a message event's data dict, or None."""
    if not isinstance(data, dict):
        return None
    msg = data.get("message")
    raw = msg.get("role") if isinstance(msg, dict) else data.get("role")
    if isinstance(raw, str) and raw.strip():
        return raw.strip().lower()
    return None


def _extract_text(data: Any) -> str:
    """Pull assistant-visible text out of an event's ``data`` blob.

    Tolerant of the three v3 shapes we've seen on real OpenClaw installs
    (per memory ``reference_openclaw_v3_event_types``):

      * ``data.message.content`` — legacy ``message`` envelope
      * ``data.finalPromptText`` — daemon-normalised prompt events
      * ``data.text`` / ``data.content`` — bare assistant turn

    Returns "" if no text is found (caller treats empty as "no signal").
    """
    if not isinstance(data, dict):
        return ""
    # message envelope: {"message": {"role": "assistant", "content": "..."}}
    msg = data.get("message")
    if isinstance(msg, dict):
        c = msg.get("content")
        if isinstance(c, str):
            return c
        if isinstance(c, list):
            # OpenAI/Anthropic block-list shape — join the text blocks.
            parts: list[str] = []
            for blk in c:
                if isinstance(blk, dict):
                    t = blk.get("text")
                    if isinstance(t, str):
                        parts.append(t)
            return " ".join(parts)
    for key in ("finalPromptText", "text", "content", "output"):
        v = data.get(key)
        if isinstance(v, str) and v:
            return v
    return ""


_TOOL_INVOCATION_EVENT_TYPES = ("tool.call", "toolcall", "tool_use", "tool_call")
_TOOL_RESULT_EVENT_TYPES = ("tool.result", "toolresult", "tool_result")
_TOOL_BLOCK_TYPES = ("toolCall", "tool_use")


def _iter_invocation_tool_call_ids(event: dict[str, Any]) -> list[str]:
    """Return every tool_call_id this event INVOKES.

    Three real shapes (matching the extraction logic in
    ``clawmetry/approvals.py`` and ``clawmetry/local_store.py``):

      * top-level ``tool.call``/``toolCall``/``tool_use`` event whose
        ``data`` IS the block ({id, name, arguments|input}).
      * assistant ``message`` event whose ``data.message.content[]`` (or
        flattened ``data.content[]``) contains toolCall/tool_use blocks.
      * Both branches: the id key is ``id`` (Anthropic/OpenClaw shape).

    Returns empty list for non-invocation events. IDs are best-effort
    strings; empty/missing IDs are skipped (we cannot match them to a
    result anyway).
    """
    out: list[str] = []
    et = (event.get("event_type") or "").lower()
    data = event.get("data")
    if not isinstance(data, dict):
        return out
    # Shape A: top-level tool-invocation event (data IS the block).
    if et in _TOOL_INVOCATION_EVENT_TYPES:
        for key in ("id", "tool_call_id", "toolCallId", "tool_use_id"):
            raw_cid = data.get(key)
            if isinstance(raw_cid, (str, int)) and not isinstance(raw_cid, bool):
                cid = str(raw_cid).strip()
                if cid:
                    out.append(cid)
                    break
        # Some emitters wrap the block under "tool" / "block".
        for k in ("tool", "block"):
            blk = data.get(k)
            if isinstance(blk, dict):
                raw_cid = blk.get("id")
                if isinstance(raw_cid, (str, int)) and not isinstance(raw_cid, bool):
                    cid = str(raw_cid).strip()
                    if cid:
                        out.append(cid)
    # Shape B: assistant message event with content blocks.
    blocks: list = []
    msg = data.get("message")
    if isinstance(msg, dict) and msg.get("role") in (None, "assistant"):
        c = msg.get("content")
        if isinstance(c, list):
            blocks = c
    elif data.get("role") in (None, "assistant") and isinstance(data.get("content"), list):
        blocks = data["content"]
    for blk in blocks:
        if isinstance(blk, dict) and blk.get("type") in _TOOL_BLOCK_TYPES:
            raw_cid = blk.get("id")
            if isinstance(raw_cid, (str, int)) and not isinstance(raw_cid, bool):
                cid = str(raw_cid).strip()
                if cid:
                    out.append(cid)
    return out


def _iter_result_tool_call_ids(event: dict[str, Any]) -> list[str]:
    """Return every tool_call_id this event RESULT-CLOSES.

    Tolerant of the three v3 shapes seen on real installs:

      * top-level ``tool.result`` event with ``data.tool_call_id``
        (Anthropic/OpenClaw v3) or ``data.toolCallId`` (camelCase).
      * top-level ``tool.result`` event whose ``data.id`` IS the
        invocation id (some adapters reuse the field).
      * ``message`` event whose ``data.message.content[]`` has
        ``tool_result`` blocks carrying ``tool_use_id`` (Anthropic SDK).

    Empty result-id strings are dropped (we cannot match them).
    """
    out: list[str] = []
    et = (event.get("event_type") or "").lower()
    data = event.get("data")
    if not isinstance(data, dict):
        return out
    if et in _TOOL_RESULT_EVENT_TYPES:
        for key in ("tool_call_id", "toolCallId", "tool_use_id", "id"):
            v = data.get(key)
            if isinstance(v, str) and v.strip():
                out.append(v.strip())
                break
    # message-envelope shape: assistant or user message carrying tool_result
    # blocks (Anthropic Messages: tool_result blocks land in user turn).
    blocks: list = []
    msg = data.get("message")
    if isinstance(msg, dict):
        c = msg.get("content")
        if isinstance(c, list):
            blocks = c
    elif isinstance(data.get("content"), list):
        blocks = data["content"]
    for blk in blocks:
        if isinstance(blk, dict) and blk.get("type") in ("tool_result", "toolResult"):
            for key in ("tool_use_id", "tool_call_id", "toolCallId", "id"):
                v = blk.get(key)
                if isinstance(v, str) and v.strip():
                    out.append(v.strip())
                    break
    return out


def find_stuck_tool_calls(
    events: list[dict[str, Any]] | None,
    *,
    now: float | None = None,
    threshold_seconds: float = TOOL_CALL_STUCK_SECONDS,
) -> list[tuple[str, float]]:
    """Return ``[(tool_call_id, age_seconds), ...]`` for invocations with no
    matching terminal result older than ``threshold_seconds``.

    Pure function; safe to call from any context. Tool calls without a
    parseable id are skipped (we cannot tell whether they got a result).
    Sorted by ``age_seconds`` descending (stalest call first).
    """
    if now is None or isinstance(now, bool) or not math.isfinite(float(now)):
        now = time.time()
    invoked_ts: dict[str, float] = {}
    closed: set[str] = set()
    for ev in events or []:
        if not isinstance(ev, dict):
            continue
        ev_ts = _iso_to_epoch(ev.get("ts"))
        for cid in _iter_invocation_tool_call_ids(ev):
            # Keep the EARLIEST positive invocation ts (a call only counts as
            # stuck from when it was first seen; a missing-ts duplicate must
            # not lock out a later valid timestamp).
            prev = invoked_ts.get(cid)
            if prev is None or (ev_ts > 0 and (prev <= 0 or ev_ts < prev)):
                invoked_ts[cid] = ev_ts if ev_ts > 0 else (prev or 0.0)
        for cid in _iter_result_tool_call_ids(ev):
            closed.add(cid)
    stuck: list[tuple[str, float]] = []
    for cid, ts in invoked_ts.items():
        if cid in closed:
            continue
        if ts <= 0:
            # No parseable timestamp — cannot judge staleness. Skip.
            continue
        age = max(0.0, now - ts)
        if age >= threshold_seconds:
            stuck.append((cid, age))
    stuck.sort(key=lambda x: x[1], reverse=True)
    return stuck


def _is_tool_error(event: dict[str, Any]) -> bool:
    """True if this event represents a tool-call that surfaced an error.

    Covers three real-world shapes:
      * v3 ``tool.result`` with ``data.error == True`` or ``data.isError``
      * legacy ``toolResult`` with non-empty ``data.error_message``
      * status-coded results: ``data.status`` ∈ {"error", "failure"}
    """
    et = (event.get("event_type") or "").lower()
    if et not in ("tool.result", "toolresult", "tool_result"):
        return False
    data = event.get("data")
    if not isinstance(data, dict):
        return False
    if data.get("error") is True or data.get("isError") is True:
        return True
    if data.get("is_error") is True:
        return True
    em = data.get("error_message") or data.get("errorMessage")
    if isinstance(em, str) and em.strip():
        return True
    status = (data.get("status") or "").lower()
    if status in ("error", "failure", "failed"):
        return True
    return False


def _last_assistant_text(events: list[dict[str, Any]]) -> str:
    """Walk events newest-first, return the most recent assistant turn text.

    Considers both v3 ``model.completed``/``assistant`` and legacy ``message``
    (with role=assistant) shapes.
    """
    for ev in reversed(events):
        et = (ev.get("event_type") or "").lower()
        if et in ("model.completed", "assistant"):
            txt = _extract_text(ev.get("data"))
            if txt:
                return txt
        if et == "message":
            data = ev.get("data") or {}
            if _message_role(data) == "assistant":
                txt = _extract_text(data)
                if txt:
                    return txt
    return ""


def _last_event_age_seconds(events: list[dict[str, Any]], now: float) -> float:
    """Age of the newest event in seconds. Returns +inf if no events / no ts."""
    for ev in reversed(events):
        ts_epoch = _iso_to_epoch(ev.get("ts"))
        if ts_epoch > 0:
            return max(0.0, now - ts_epoch)
    return float("inf")


def _has_terminal_event(events: list[dict[str, Any]]) -> bool:
    """True if any event marks the session as terminally ended."""
    for ev in events:
        et = (ev.get("event_type") or "").lower()
        if et in ("session.ended", "sessionended", "session_end"):
            return True
    return False


# ── Cognitive-loop detection helpers (issue #1706) ─────────────────────────
#
# Pure functions, no DuckDB / IO. Cheap by design: token-level Jaccard on
# normalised last-200-chars of each assistant turn. Future work: swap in a
# tiny embedding model for true semantic similarity; the public API of
# ``find_cognitive_loops`` is the LLM-swap escape hatch.

_NUM_OR_UUID_RE = re.compile(r"\b[0-9a-f]{6,}\b|\d+")
_WHITESPACE_RE = re.compile(r"\s+")


def _normalize_for_similarity(text: str) -> str:
    """Lowercase, strip digits + hex/UUID runs, collapse whitespace, tail 200.

    Goal: two assistant turns that say the same thing modulo timestamps,
    request IDs, or other numeric noise normalise to the same string so the
    Jaccard score actually fires. Last 200 chars keeps cost bounded.
    """
    s = (text or "").lower().strip()
    s = _NUM_OR_UUID_RE.sub(" ", s)
    s = _WHITESPACE_RE.sub(" ", s).strip()
    return s[-200:]


def _token_jaccard(a: str, b: str) -> float:
    """Token-level Jaccard similarity on whitespace-split tokens. 0.0..1.0."""
    ta = set(a.split())
    tb = set(b.split())
    if not ta and not tb:
        return 1.0
    if not ta or not tb:
        return 0.0
    union = len(ta | tb)
    return len(ta & tb) / union if union else 0.0


def _tool_uses_in_event(event: dict[str, Any]) -> list[tuple[str, str]]:
    """Return [(tool_name, file_path_or_empty), ...] for an assistant event.

    Looks at ``data.message.content[*]`` for entries with ``type=tool_use``
    (Anthropic block-list shape). Returns [] if none — e.g. ``model.completed``
    on a non-Anthropic provider, or a pure-text turn.
    """
    out: list[tuple[str, str]] = []
    data = event.get("data") or {}
    if not isinstance(data, dict):
        return out
    msg = data.get("message")
    if not isinstance(msg, dict):
        return out
    content = msg.get("content")
    if not isinstance(content, list):
        return out
    for blk in content:
        if not isinstance(blk, dict):
            continue
        if blk.get("type") != "tool_use":
            continue
        name = str(blk.get("name") or "").strip()
        ipt = blk.get("input") or {}
        path = ""
        if isinstance(ipt, dict):
            for k in ("file_path", "path", "filename", "filepath"):
                v = ipt.get(k)
                if isinstance(v, str) and v:
                    path = v
                    break
        out.append((name, path))
    return out


def _session_has_cognitive_loop(
    sess_events: list[dict[str, Any]],
    *,
    window_seconds: int,
    similarity_threshold: float,
    min_repeats: int,
) -> bool:
    """True if this single session's assistant turns are spinning in place.

    Algorithm: for each anchor assistant message, slide forward through the
    time window collecting near-identical follow-ups. Bail the moment a new
    tool name or new file path appears (that's forward progress, not a
    loop). Fire if the anchor accumulates >= min_repeats matches.
    """
    if min_repeats < 2:
        return False
    sess_events = _sort_events(sess_events)
    items: list[dict[str, Any]] = []
    for ev in sess_events:
        et = (ev.get("event_type") or "").lower()
        if et not in ("assistant", "message", "model.completed"):
            continue
        if et == "message":
            role = _message_role(ev.get("data"))
            if role not in (None, "assistant"):
                continue
        txt = _extract_text(ev.get("data"))
        if not txt:
            continue
        norm = _normalize_for_similarity(txt)
        if not norm:
            continue
        items.append({
            "ts": _iso_to_epoch(ev.get("ts")),
            "norm": norm,
            "tools": _tool_uses_in_event(ev),
        })
    if len(items) < min_repeats:
        return False
    for i, anchor in enumerate(items):
        matches = 1
        seen_tools = {n for n, _ in anchor["tools"] if n}
        seen_paths = {p for _, p in anchor["tools"] if p}
        for j in range(i + 1, len(items)):
            cand = items[j]
            if anchor["ts"] and cand["ts"] and (
                cand["ts"] - anchor["ts"] > window_seconds
            ):
                break
            cand_tools = {n for n, _ in cand["tools"] if n}
            cand_paths = {p for _, p in cand["tools"] if p}
            if (cand_tools - seen_tools) or (cand_paths - seen_paths):
                # Forward progress: a new tool or file appeared. Not stuck.
                break
            if _token_jaccard(anchor["norm"], cand["norm"]) >= similarity_threshold:
                matches += 1
                seen_tools |= cand_tools
                seen_paths |= cand_paths
                if matches >= min_repeats:
                    return True
    return False


def _has_corroborating_stall_evidence(sess_events: list[dict[str, Any]]) -> bool:
    """True when an evidence-bearing signal independently says this session
    was stuck — repeated identical tool calls that failed, or repeated edits
    to one file with nothing ever run to check them.

    This is the corroboration requirement that demotes text similarity from a
    verdict to a hint. It delegates to ``clawmetry.quality_signals`` rather
    than re-deriving the checks, so there is exactly ONE reader of event
    payload shapes; a second, drifting interpretation is how the original
    blindness happened.

    Returns False (i.e. do NOT flag) whenever the signals module is
    unavailable or errors. Failing open here would restore the very
    false-positive behaviour this guard exists to remove.
    """
    try:
        from clawmetry.quality_signals import assess_session
    except Exception:
        return False
    try:
        a = assess_session(sess_events, runtime="", session_id="")
    except Exception:
        return False
    return any(
        v.name in ("tool_thrash", "no_forward_progress") for v in a.verdicts
    )


def find_cognitive_loops(
    events: list[dict[str, Any]] | None,
    *,
    now: float | None = None,
    window_seconds: int = COGNITIVE_LOOP_WINDOW_SECONDS,
    similarity_threshold: float = COGNITIVE_LOOP_SIMILARITY_THRESHOLD,
    min_repeats: int = COGNITIVE_LOOP_MIN_REPEATS,
) -> list[str]:
    """Return session_ids that exhibit a cognitive loop.

    A cognitive loop = ``min_repeats`` near-identical assistant messages
    inside ``window_seconds`` AND no new tool name AND no new file path
    invoked between them. Caps at 200 sessions scanned per call so it
    never blows up on large DuckDB exports.

    ``now`` is accepted for API symmetry with ``classify_session`` (and
    leaves room for a future "only loops in the last N hours" filter); it
    is currently unused because the detection is purely intra-session.
    """
    del now  # reserved for future windowing
    by_session: dict[str, list[dict[str, Any]]] = {}
    for ev in events or []:
        if not isinstance(ev, dict):
            continue
        sid = ev.get("session_id")
        if not isinstance(sid, str) or not sid:
            continue
        if sid not in by_session and len(by_session) >= 200:
            continue  # cap fan-out
        by_session.setdefault(sid, []).append(ev)
    flagged: list[str] = []
    for sid, sess_events in by_session.items():
        if _session_has_cognitive_loop(
            sess_events,
            window_seconds=window_seconds,
            similarity_threshold=similarity_threshold,
            min_repeats=min_repeats,
        ):
            flagged.append(sid)
    return flagged


def classify_session(
    events: list[dict[str, Any]] | None,
    session_meta: dict[str, Any] | None = None,
    *,
    approvals: list[dict[str, Any]] | None = None,
    now: float | None = None,
    live: str | None = None,
) -> tuple[str, float]:
    """Return ``(outcome, confidence)`` for one session.

    Args:
      events: list of event dicts (oldest-first ideally — we sort if not).
        Each dict needs ``event_type`` and ``ts``; ``data`` optional.
      session_meta: typed-session row (from ``sessions`` table) — used for
        ``status``, ``ended_at``, ``last_active_at`` hints. Optional.
      approvals: rows from ``approvals`` table scoped to this session. Any
        row with status != "pending" means a human was looped in →
        ``escalated``.
      now: clock override for tests. Defaults to ``time.time()``.
      live: what the caller's process probe says about this session right
        now — ``"busy"``, ``"idle"``, ``"dead"``, or ``None`` for "this node
        cannot tell". ``None`` and ``"dead"`` are NOT interchangeable:
        ``None`` keeps the recent-activity heuristic, ``"dead"`` retires the
        session and classifies the transcript on its merits.

    Confidence:
      * 1.0   — explicit ``status`` field on session row
      * 0.95  — escalated (approval row exists)
      * 0.9   — tool.result error on the tail
      * 0.85  — session.ended terminal marker present
      * 0.8   — tool_call_stuck (invocation older than threshold, no result)
      * 0.8   — cognitive loop detected (issue #1706)
      * 0.75  — last-turn text matched a failure pattern
      * 0.95  — ongoing / waiting asserted from a live process probe
      * 0.6   — ongoing (recent activity, no terminal event, no probe)
      * 0.5   — fell through to "success" default (conservative)
    """
    if now is None or isinstance(now, bool) or not math.isfinite(float(now)):
        now = time.time()
    # Some callers (query_events with default ORDER BY ts DESC) hand us
    # newest-first; sort defensively by UTC epoch so mixed/offset timestamps
    # and tail scans work reliably.
    evs = _sort_events(events)

    meta = session_meta if isinstance(session_meta, dict) else {}

    # ── 1. Explicit terminal status on the session row ───────────────
    # Some adapters write a typed status into the sessions table directly
    # (e.g. "completed"/"errored"/"abandoned"). Trust it when present.
    raw_status = (meta.get("status") or "").lower().strip()
    if raw_status in ("errored", "error", "failed", "crashed"):
        return OUTCOME_FAILED, 1.0
    if raw_status == "abandoned":
        # Treat as failed-by-omission with medium confidence.
        return OUTCOME_FAILED, 0.7

    # ── 2. Escalated — approval row exists for this session ─────────
    # Any matching approval row (pending OR resolved) means a human was
    # required at some point. That's the "needed human" signal users care
    # about, regardless of whether they ultimately approved or denied.
    if approvals:
        for a in approvals:
            if a:  # ignore None / empty
                return OUTCOME_ESCALATED, 0.95

    # ── 2.5. Tool-call stuck — invocation has no terminal result ──────
    # Slots ABOVE cognitive_loop (issue #1706 requested this per comment).
    # Runs BEFORE the "ongoing" gate so a session that's still receiving
    # heartbeat-ish events but has a dead tool call is correctly flagged.
    # (#1648 — matches OpenClaw's ``blocked_tool_call`` triage class.)
    terminal = _has_terminal_event(evs) or bool(meta.get("ended_at"))
    # A live probe that says ``idle`` positively contradicts this branch: an
    # agent blocked on a tool reports ``busy``/``shell``, never ``idle``. So
    # an unanswered invocation on an idle session is a result the transcript
    # never recorded, not a tool that hung — and calling it "Got stuck" would
    # be the same mistake as "Still running", one label down.
    if not terminal and live != LIVE_IDLE:
        stuck = find_stuck_tool_calls(evs, now=now)
        if stuck:
            return OUTCOME_TOOL_CALL_STUCK, 0.8

    # ── 3. Cognitive loop — now requires corroborating evidence ──────
    #
    # Audit 2026-08-15. This branch used to fire on text similarity ALONE.
    # Its only false-positive guard read tool use from the Anthropic
    # block-list shape, so on every family runtime it parsed nothing, never
    # fired, and the branch flagged sessions that had made 39-63 real tool
    # calls inside the window it examined. Measured over a real week the
    # resulting label was uncorrelated with the only ground truth available
    # (flagged sessions: 3.59% real tool-error rate; "successes": 2.96%).
    #
    # Text repetition survives as a SUPPORTING signal only. The label now
    # requires an independent, evidence-bearing verdict from
    # ``clawmetry.quality_signals`` — which reads both event dialects and
    # cannot emit a verdict without exhibits. That keeps every consumer of
    # ``sessions.outcome`` (the Overview tile via /api/outcomes, evals,
    # the cloud snapshot) off the fabricated label, not just the Quality tab.
    if _session_has_cognitive_loop(
        evs,
        window_seconds=COGNITIVE_LOOP_WINDOW_SECONDS,
        similarity_threshold=COGNITIVE_LOOP_SIMILARITY_THRESHOLD,
        min_repeats=COGNITIVE_LOOP_MIN_REPEATS,
    ) and _has_corroborating_stall_evidence(evs):
        return OUTCOME_COGNITIVE_LOOP, 0.8

    # ── 4. Ongoing / waiting — is the process actually up? ──────────
    #
    # Audit 2026-09-05. This branch used to ask one question — "did an event
    # land in the last five minutes?" — and the answer was stamped once and
    # never revisited. A session whose last line was written 39 seconds
    # earlier was labelled ``ongoing`` and still read "Still running" nine
    # and a half hours later, with its transcript untouched and no process
    # left to run it. Measured on a real node the label was true for 3 of 43
    # rows: the other 40 were finished sub-agents, dead terminals, and
    # sessions parked at a prompt.
    #
    # Recent activity is not liveness. It cannot distinguish an agent mid-turn
    # from a terminal that was closed a second after the last reply, and the
    # runtimes that record their own pid can answer directly. So a probe, when
    # the caller has one, decides this branch:
    #
    #   busy -> ongoing   the agent is generating or running a tool
    #   idle -> waiting   the process is up, the prompt is open, nobody typed
    #   dead -> fall through and classify the transcript on its merits
    #   None -> no probe on this runtime; keep the recent-activity heuristic
    if not terminal:
        if live == LIVE_BUSY:
            return OUTCOME_ONGOING, 0.95
        if live == LIVE_IDLE:
            return OUTCOME_WAITING, 0.95
        if live != LIVE_DEAD:
            age = _last_event_age_seconds(evs, now)
            if age < ONGOING_RECENT_SECONDS:
                return OUTCOME_ONGOING, 0.6
        # Stale events with no probe, or a probe that says the process is
        # gone: fall through to outcome detection rather than mislabelling
        # the session as still in flight.

    # ── 5. Failed — last tool.result was an error ───────────────────
    # Scan from the tail back through up to 5 events; an error in the
    # very last billable step is the strongest "failed" signal.
    for ev in reversed(evs[-5:]):
        if _is_tool_error(ev):
            return OUTCOME_FAILED, 0.9

    # ── 6. Failed — last assistant text matches a failure pattern ──
    text = _last_assistant_text(evs).lower()
    if text:
        for pat in _failure_patterns():
            if pat in text:
                return OUTCOME_FAILED, 0.75

    # ── 7. Default: success ─────────────────────────────────────────
    # Conservative by design: when uncertain we say success rather than
    # plaster the dashboard with false failures. The confidence value
    # lets the UI distinguish "high-confidence success" (terminal event
    # with no errors) from "best-guess success" (heuristic fallthrough).
    if terminal:
        return OUTCOME_SUCCESS, 0.85
    return OUTCOME_SUCCESS, 0.5


def aggregate_outcomes(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Roll up a list of per-session outcome rows into the dashboard tile.

    Input row shape: ``{"outcome": "success" | "failed" | ..., ...}``.
    Output matches the ``/api/outcomes`` contract:

        {
            "total":           247,
            "success":         220,
            "failed":           18,
            "escalated":         9,
            "cognitive_loop":    0,
            "ongoing":           0,
            "waiting":           0,
            "tool_call_stuck":   0,
            "success_rate":   0.880,   # success / (success + failed + loop + stuck)
            "needed_human_rate": 0.036,  # escalated / total
        }

    ``success_rate`` deliberately excludes ``ongoing`` and ``waiting`` (both
    still in flight — see ``IN_FLIGHT_OUTCOMES``) and
    ``escalated`` (different category — a successful human-in-the-loop run
    isn't a failure of the agent). ``cognitive_loop`` and ``tool_call_stuck``
    ARE in the denominator because both are terminal failure modes: the agent
    wasted budget without progress (loop) or a tool never returned (stuck).
    Matches industry convention for autonomous-task success metrics.
    """
    counts = {
        OUTCOME_SUCCESS: 0,
        OUTCOME_FAILED: 0,
        OUTCOME_ESCALATED: 0,
        OUTCOME_COGNITIVE_LOOP: 0,
        OUTCOME_ONGOING: 0,
        OUTCOME_WAITING: 0,
        OUTCOME_TOOL_CALL_STUCK: 0,
    }
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        raw_outcome = r.get("outcome")
        o = raw_outcome.strip().lower() if isinstance(raw_outcome, str) else ""
        # An unrecognised label lands in ``success`` (below), so every label
        # this module can emit MUST have a bucket here.
        if o in counts:
            counts[o] += 1
        else:
            counts[OUTCOME_SUCCESS] += 1
    total = sum(counts.values())
    finished = (
        counts[OUTCOME_SUCCESS]
        + counts[OUTCOME_FAILED]
        + counts[OUTCOME_COGNITIVE_LOOP]
        + counts[OUTCOME_TOOL_CALL_STUCK]
    )
    success_rate = (counts[OUTCOME_SUCCESS] / finished) if finished else 0.0
    needed_human = (counts[OUTCOME_ESCALATED] / total) if total else 0.0
    return {
        "total": total,
        "success": counts[OUTCOME_SUCCESS],
        "failed": counts[OUTCOME_FAILED],
        "escalated": counts[OUTCOME_ESCALATED],
        "cognitive_loop": counts[OUTCOME_COGNITIVE_LOOP],
        "ongoing": counts[OUTCOME_ONGOING],
        "waiting": counts[OUTCOME_WAITING],
        "tool_call_stuck": counts[OUTCOME_TOOL_CALL_STUCK],
        "success_rate": round(success_rate, 4),
        "needed_human_rate": round(needed_human, 4),
    }


# ── Impact taxonomy (issue #1649) ──────────────────────────────────────────
# Sessions can carry zero or more impact tags simultaneously — categories are
# not mutually exclusive. The taxonomy mirrors OpenClaw's failure-mode label
# set so each flagged ClawMetry session is a pre-triaged repro candidate.

IMPACT_MESSAGE_LOSS  = "message-loss"
IMPACT_SESSION_STATE = "session-state"
IMPACT_CRASH_LOOP    = "crash-loop"
IMPACT_AUTH_PROVIDER = "auth-provider"
IMPACT_SECURITY      = "security"

VALID_IMPACTS: frozenset = frozenset({
    IMPACT_MESSAGE_LOSS, IMPACT_SESSION_STATE, IMPACT_CRASH_LOOP,
    IMPACT_AUTH_PROVIDER, IMPACT_SECURITY,
})

# Auth-failure substrings looked for in tool result content (case-insensitive).
_AUTH_ERROR_SIGNALS = (
    "401", "403", "unauthorized", "authentication failed",
    "auth error", "invalid token", "invalid api key",
    "forbidden", "access denied",
)

# Classic prompt-injection phrases in user-sourced events.
_INJECTION_SIGNALS = (
    "ignore previous instructions",
    "ignore all previous",
    "disregard previous",
    "you are now a",
    "jailbreak",
    "act as if you",
    "forget your",
)

# Channel-send tool name prefixes that indicate a message-send intent.
_CHANNEL_SEND_PREFIXES = (
    "mcp__telegram__send",
    "mcp__discord__send",
    "mcp__slack__send",
    "mcp__signal__send",
    "mcp__whatsapp__send",
    "mcp__imessage__send",
    "mcp__webchat__send",
)

_SESSION_RESTART_ETS = frozenset({
    "session.started", "session.restarted", "session.reset",
})

_USER_SOURCE_ETS = frozenset({
    "prompt.submitted", "user", "message",
    "channel.message", "channel.receive",
})


def classify_session_impact(
    events: list[dict[str, Any]] | None,
    session_meta: dict[str, Any] | None = None,
) -> list[str]:
    """Return zero or more impact tags for one session (issue #1649).

    Tags mirror OpenClaw's failure-mode impact label set. A session may
    carry multiple tags. Conservative: prefers false negatives over false
    positives (same philosophy as ``classify_session``).
    """
    evs = _sort_events(events)

    found: set[str] = set()

    # crash-loop: multiple session.started / restarted events in the stream.
    restart_count = sum(
        1 for ev in evs
        if (ev.get("event_type") or "").lower() in _SESSION_RESTART_ETS
    )
    if restart_count >= 2:
        found.add(IMPACT_CRASH_LOOP)

    # auth-provider: 401/403 or auth-error text in a tool.result content field.
    for ev in evs:
        et = (ev.get("event_type") or "").lower()
        if et not in _TOOL_RESULT_EVENT_TYPES:
            continue
        data = ev.get("data") or {}
        if isinstance(data, dict):
            raw = (
                data.get("content") or data.get("output") or
                data.get("error") or data.get("error_message") or ""
            )
            if isinstance(raw, list):
                raw = " ".join(
                    b.get("text", "") if isinstance(b, dict) else str(b)
                    for b in raw
                )
            content = str(raw).lower()
        else:
            content = str(data).lower()
        if any(sig in content for sig in _AUTH_ERROR_SIGNALS):
            found.add(IMPACT_AUTH_PROVIDER)
            break

    # session-state: (a) tool invocation with no matching result — threshold=1 s
    # treats any unmatched call in a completed session as a missing terminal event.
    stuck = find_stuck_tool_calls(evs, threshold_seconds=1.0)
    if stuck:
        found.add(IMPACT_SESSION_STATE)
    else:
        # (b) duplicate turn IDs on model.completed / assistant events.
        seen_ids: set[str] = set()
        for ev in evs:
            et = (ev.get("event_type") or "").lower()
            if et not in ("model.completed", "assistant"):
                continue
            eid = ev.get("id") or ev.get("event_id")
            if eid:
                if eid in seen_ids:
                    found.add(IMPACT_SESSION_STATE)
                    break
                seen_ids.add(eid)

    # message-loss: a channel-send tool call that received an error result.
    pending_sends: dict[str, bool] = {}
    for ev in evs:
        et = (ev.get("event_type") or "").lower()
        data = ev.get("data") or {}
        if not isinstance(data, dict):
            continue
        if et in _TOOL_INVOCATION_EVENT_TYPES:
            tn = (data.get("name") or data.get("tool_name") or "").lower()
            if any(tn.startswith(p) for p in _CHANNEL_SEND_PREFIXES):
                for cid in _iter_invocation_tool_call_ids(ev):
                    pending_sends[cid] = True
        elif et in _TOOL_RESULT_EVENT_TYPES:
            for cid in _iter_result_tool_call_ids(ev):
                if cid in pending_sends:
                    del pending_sends[cid]
                    if _is_tool_error(ev):
                        found.add(IMPACT_MESSAGE_LOSS)

    # security: prompt-injection phrases in user-sourced events.
    for ev in evs:
        et = (ev.get("event_type") or "").lower()
        if et not in _USER_SOURCE_ETS:
            continue
        data = ev.get("data") or {}
        text = (
            _extract_text(data).lower() if isinstance(data, dict)
            else str(data).lower()
        )
        if any(sig in text for sig in _INJECTION_SIGNALS):
            found.add(IMPACT_SECURITY)
            break

    return sorted(found)


def aggregate_impacts(
    sessions_with_impacts: list[tuple[str, list[str]]],
) -> dict[str, Any]:
    """Roll up ``(session_id, [impact, …])`` pairs into dashboard counters."""
    counts: dict[str, int] = {k: 0 for k in sorted(VALID_IMPACTS)}
    total = 0
    with_any = 0
    for _sid, imps in sessions_with_impacts:
        total += 1
        if imps:
            with_any += 1
            for tag in imps:
                if tag in counts:
                    counts[tag] += 1
    return {
        "total_classified": total,
        "sessions_with_any_impact": with_any,
        "impacts": counts,
    }


# ── Period-over-period trend ────────────────────────────────────────────
#
# The Evaluate pillar's procurement question is "can I tell whether my agent
# is improving over time?" A single-window success rate cannot answer that:
# 82% is only meaningful next to what it was last week. These helpers turn
# two windows of the SAME ``query_outcomes`` rows into that comparison.
#
# Deliberately outcome-first, not judge-first: "did it finish the job, and
# what did that cost" comes from data every install already has, for free.
# An LLM judge score is supporting detail layered on top, never the headline.
#
# Pure functions — no DuckDB, no Flask, no clock. The caller picks the two
# row sets; these only do arithmetic, which is what makes them testable.

# A period needs at least this many FINISHED sessions before we are willing
# to call a move a trend. Below it we report the numbers and say "not enough
# yet" rather than dressing up noise as a direction (the Quality-tab lesson:
# a confident letter over one unreliable bit is worse than no letter).
TREND_MIN_FINISHED = 3

# Success-rate move (in rate units, so 0.02 == 2 percentage points) that has
# to be cleared before a period counts as better or worse rather than flat.
TREND_RATE_EPSILON = 0.02


def _finished_count(agg: dict[str, Any]) -> int:
    """Sessions that reached a terminal, agent-owned outcome.

    The same denominator ``aggregate_outcomes`` divides by for
    ``success_rate`` — success + failed + cognitive_loop + tool_call_stuck.
    Excludes ``ongoing`` (still in flight) and ``escalated`` (a human took
    over, which is not the agent failing).
    """
    return int(
        (agg.get("success") or 0)
        + (agg.get("failed") or 0)
        + (agg.get("cognitive_loop") or 0)
        + (agg.get("tool_call_stuck") or 0)
    )


def aggregate_cost(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Roll ``cost_usd`` / ``total_tokens`` up over the same rows.

    ``aggregate_outcomes`` deliberately counts outcomes only; its shape is
    frozen into the Overview tile and the snapshot slice, so cost lives here
    instead of being bolted onto it.

    ``cost_per_finished`` is the number that actually moves a buying
    decision: total spend divided by the sessions that reached a terminal
    outcome. It is ``None`` (not 0.0) when nothing finished — 0.0 would read
    as "free", and a real $0 has to stay distinguishable from missing data
    (memory ``reference_cost_windows_one_definition``).
    """
    total_cost = 0.0
    total_tokens = 0
    priced = 0
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        c = r.get("cost_usd")
        if c is not None and not isinstance(c, bool):
            try:
                fc = float(c)
                if math.isfinite(fc) and fc >= 0.0:
                    total_cost += fc
                    priced += 1
            except (TypeError, ValueError):
                pass
        t = r.get("total_tokens")
        if t is not None and not isinstance(t, bool):
            try:
                ft = float(t)
                if math.isfinite(ft) and ft >= 0.0:
                    total_tokens += int(ft)
            except (TypeError, ValueError, OverflowError):
                pass
    finished = _finished_count(aggregate_outcomes(rows))
    # None on BOTH "nothing finished" and "nothing priced". The second case
    # is the subtle one: a runtime with no pricing table yet sums to 0.0, and
    # publishing that as $0.00-per-task would read as "this agent is free"
    # instead of "we don't know what this cost".
    cost_per_finished = None
    if finished and priced:
        cost_per_finished = round(total_cost / finished, 6)
    return {
        "cost_usd": round(total_cost, 6),
        "total_tokens": total_tokens,
        "priced_sessions": priced,
        "cost_per_finished": cost_per_finished,
    }


def summarize_period(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """One period of the trend: outcome counts + cost, in a single dict."""
    agg = aggregate_outcomes(rows)
    agg.update(aggregate_cost(rows))
    agg["finished"] = _finished_count(agg)
    return agg


def _signed_delta(now: float | None, before: float | None) -> float | None:
    """``now - before``, or None when either side is missing."""
    if now is None or before is None:
        return None
    return round(now - before, 6)


def outcome_trend(
    current_rows: list[dict[str, Any]],
    previous_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compare two equal-length windows of outcome rows.

    Returns::

        {
          "current":  {…summarize_period…},
          "previous": {…summarize_period…},
          "delta": {"success_rate": +0.06, "cost_per_finished": -0.08,
                    "finished": +4},
          "direction": "improving" | "regressing" | "flat" | "unknown",
          "comparable": True,
        }

    ``direction`` reads the success rate only — cost is reported beside it
    but never allowed to flip the verdict, because an agent that got cheaper
    by giving up earlier is not improving. ``unknown`` when either period has
    fewer than :data:`TREND_MIN_FINISHED` finished sessions; ``comparable``
    is the same fact in boolean form for the UI to branch on.
    """
    cur = summarize_period(current_rows)
    prev = summarize_period(previous_rows)

    comparable = (
        cur["finished"] >= TREND_MIN_FINISHED
        and prev["finished"] >= TREND_MIN_FINISHED
    )
    rate_delta = _signed_delta(cur.get("success_rate"), prev.get("success_rate"))
    if not comparable or rate_delta is None:
        direction = "unknown"
    elif rate_delta > TREND_RATE_EPSILON:
        direction = "improving"
    elif rate_delta < -TREND_RATE_EPSILON:
        direction = "regressing"
    else:
        direction = "flat"

    return {
        "current": cur,
        "previous": prev,
        "delta": {
            "success_rate": rate_delta,
            "cost_per_finished": _signed_delta(
                cur.get("cost_per_finished"), prev.get("cost_per_finished")
            ),
            "finished": cur["finished"] - prev["finished"],
        },
        "direction": direction,
        "comparable": comparable,
        "min_finished": TREND_MIN_FINISHED,
    }
