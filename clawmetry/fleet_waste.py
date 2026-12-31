"""Fleet loop and retry cost roll-up (REQ-EVD-WASTE-001).

The per-session detectors answer "was this session stuck". This
module answers the question teams actually get asked, across every
recorded session in a window: what did loops, retries and
no-progress sessions cost us, per node and per runtime?

It is pure reporting over records the product already keeps. It runs
the three trajectory detectors (``stuck_loop``, ``no_progress``,
``repeated_tool_failure``) over each session's recorded events,
attributes a wasted-call count to each incident by a stated rule,
and apportions the session's recorded cost by the wasted share of
its tool calls:

- ``stuck_loop`` (identical): repeats minus one. The first call was
  work; the repeats were not. Cycle pattern: cycle length times
  (repeats minus one).
- ``repeated_tool_failure``: failures minus one, the same rule.
- ``no_progress``: every tool call in the flagged tail, because the
  detector's claim is that the whole tail advanced nothing.

Apportioning a session cost by call share assumes spend is spread
evenly across calls, so per ``clawmetry.provenance`` the money
figure is stamped ``estimated`` with the formula written out, even
when the session cost itself is measured. The counts are
``measured``. A session with no recorded cost contributes its
counts and is counted as unpriced; its money figure is absent,
never zero, and a bucket with no priced sessions reports its money
figure as ``unknown``.

Per-kind counts can overlap on the same calls (a call that loops
and fails is both a repeat and a failure; the detectors are
independent by design). The money figure never double-counts: a
session's waste share is capped at its whole recorded cost.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable, Optional

from clawmetry import detectors, provenance
from clawmetry.detector_calibration import resolve_thresholds

WASTE_KINDS = ("stuck_loop", "no_progress", "repeated_tool_failure")
_SOURCE = "clawmetry.fleet_waste"
_FORMULA = ("session cost x wasted tool calls / total tool calls, "
            "per incident kind rule; assumes spend is spread evenly "
            "across a session's calls")


def _parse_time(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(value, timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str) and value.strip():
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return None


def wasted_calls_for(incident: dict) -> int:
    """Wasted tool calls for one incident, by the per-kind rule.

    Reads only the incident's evidence block, so it works the same
    for incidents computed here and incidents a caller computed
    earlier. An incident whose evidence cannot support the rule
    contributes zero, never a guess.
    """
    if not isinstance(incident, dict):
        return 0
    ev = incident.get("evidence") or {}
    kind = incident.get("kind")
    try:
        if kind == "stuck_loop":
            repeats = int(ev.get("repeats") or 0)
            if repeats < 1:
                return 0
            if ev.get("pattern") == "cycle":
                cycle = ev.get("cycle") or []
                return max(0, len(cycle) * (repeats - 1))
            return repeats - 1
        if kind == "repeated_tool_failure":
            failures = int(ev.get("failures") or 0)
            return max(0, failures - 1)
        if kind == "no_progress":
            return max(0, int(ev.get("tool_calls") or 0))
    except (TypeError, ValueError):
        return 0
    return 0


def _detect(events: list, session_id: str, runtime: str) -> list:
    """The three trajectory detectors over one session's events.

    Same plumbing as ``detectors.run_all`` (one shared
    normalisation, cohort thresholds), restricted to the waste
    kinds. Never raises: a session that cannot be inspected
    contributes no incidents, which is a gap the counts show, not a
    crash the report dies of.
    """
    try:
        steps = detectors.normalize_events(list(events))
    except Exception:
        return []
    th = resolve_thresholds(runtime, None)
    out = []
    for fn in (detectors.stuck_loop, detectors.no_progress,
               detectors.repeated_tool_failure):
        try:
            inc = fn(events, session_id, runtime, thresholds=th, steps=steps)
        except Exception:
            inc = None
        if inc:
            out.append(inc)
    return out


def session_waste(bundle: dict) -> dict:
    """Waste figures for one session bundle.

    A bundle is ``{session_id, runtime, node_id, started_at,
    cost_usd, cost_basis, events}`` or the same with precomputed
    ``incidents`` instead of ``events``. ``cost_usd`` of None means
    the session's cost was not recorded: the session contributes
    counts and no money.
    """
    session_id = str(bundle.get("session_id") or "")
    runtime = str(bundle.get("runtime") or "unknown")
    events = bundle.get("events")
    incidents = bundle.get("incidents")
    total_calls: Optional[int] = bundle.get("tool_calls")
    if incidents is None:
        incidents = _detect(list(events or []), session_id, runtime)
        if total_calls is None and events is not None:
            try:
                steps = detectors.normalize_events(list(events))
                total_calls = sum(1 for s in steps
                                  if s.get("kind") == "tool_call")
            except Exception:
                total_calls = None
    per_kind: dict = {}
    wasted = 0
    for inc in incidents or []:
        if not isinstance(inc, dict) or inc.get("kind") not in WASTE_KINDS:
            continue
        w = wasted_calls_for(inc)
        if w <= 0:
            continue
        per_kind[inc["kind"]] = per_kind.get(inc["kind"], 0) + w
        wasted += w
    cost = bundle.get("cost_usd")
    if not isinstance(cost, (int, float)) or isinstance(cost, bool):
        cost = None
    waste_usd: Optional[float] = None
    if cost is not None and total_calls:
        # Per-kind counts may overlap on the same calls; the money
        # share is capped at the session's whole cost.
        waste_usd = round(cost * min(wasted, total_calls) / total_calls, 4)
    return {
        "session_id": session_id,
        "runtime": runtime,
        "node_id": bundle.get("node_id"),
        "started_at": bundle.get("started_at"),
        "flagged": bool(per_kind),
        "wasted_calls": wasted,
        "total_tool_calls": total_calls,
        "by_kind": per_kind,
        "cost_usd": cost,
        "cost_basis": bundle.get("cost_basis"),
        "waste_usd": waste_usd,
    }


def _bucket(rows: list) -> dict:
    sessions_flagged = sum(1 for r in rows if r["flagged"])
    wasted = sum(r["wasted_calls"] for r in rows)
    priced = [r for r in rows if r["waste_usd"] is not None]
    waste_usd: Optional[float] = None
    if priced:
        waste_usd = round(sum(r["waste_usd"] for r in priced), 4)
    bucket = {
        "sessions": len(rows),
        "sessions_flagged": sessions_flagged,
        "wasted_calls": wasted,
        "waste_usd": waste_usd,
        "sessions_priced": len(priced),
        "sessions_unpriced": len(rows) - len(priced),
    }
    money = provenance.estimated(_FORMULA, _SOURCE) if priced else \
        provenance.unknown("no session in this bucket has a recorded cost",
                           formula=_FORMULA, source=_SOURCE)
    return provenance.stamp(bucket, {
        "wasted_calls": provenance.measured(
            "sum of per-incident wasted calls by the per-kind rules",
            _SOURCE),
        "sessions_flagged": provenance.measured(
            "count of sessions with at least one waste incident", _SOURCE),
        "waste_usd": money,
    })


def rollup(sessions: Iterable[dict], *, since: Any = None,
           until: Any = None) -> dict:
    """Aggregate waste over session bundles in a window.

    ``since`` / ``until`` filter on each session's ``started_at``;
    a session with no parseable start time is included only when no
    window is given. Returns fleet totals plus ``by_node``,
    ``by_runtime`` and ``by_kind`` buckets, every money figure
    carrying its provenance stamp.
    """
    since_dt, until_dt = _parse_time(since), _parse_time(until)
    rows = []
    for bundle in sessions or []:
        if not isinstance(bundle, dict):
            continue
        started = _parse_time(bundle.get("started_at"))
        if since_dt is not None or until_dt is not None:
            if started is None:
                continue
            if since_dt is not None and started < since_dt:
                continue
            if until_dt is not None and started > until_dt:
                continue
        rows.append(session_waste(bundle))

    by_node: dict = {}
    by_runtime: dict = {}
    by_kind: dict = {}
    for row in rows:
        by_node.setdefault(str(row["node_id"] or "unknown"), []).append(row)
        by_runtime.setdefault(row["runtime"], []).append(row)
        for kind, calls in row["by_kind"].items():
            slot = by_kind.setdefault(kind, {"sessions": 0, "wasted_calls": 0})
            slot["sessions"] += 1
            slot["wasted_calls"] += calls
    fleet = _bucket(rows)
    fleet["window"] = {"since": since if isinstance(since, str) else None,
                       "until": until if isinstance(until, str) else None}
    fleet["by_node"] = {k: _bucket(v) for k, v in sorted(by_node.items())}
    fleet["by_runtime"] = {k: _bucket(v)
                           for k, v in sorted(by_runtime.items())}
    fleet["by_kind"] = by_kind
    return fleet


# ── store glue ──────────────────────────────────────────────────────────────

def sessions_from_store(store: Any, *, limit: int = 200,
                        events_limit: int = 2000, call: Any = None) -> list:
    """Build roll-up bundles from a local store.

    Session rows and their recorded costs come from
    ``query_sessions_table``; each session's events come from
    ``query_events``. ``call`` is the caller's store-invocation
    helper (the CLI passes ``cli_cmds._common.call``, which routes
    through the daemon proxy and its allowlist); absent, methods are
    called on the store directly. A row is priced when it carries a
    recorded cost, or when it recorded no tokens at all (a genuinely
    free session); a row with tokens but no cost is unpriced,
    because a zero there is a hole, not a measurement.
    """
    if call is None:
        def call(store_, method, **kwargs):
            return getattr(store_, method)(**kwargs)
    bundles = []
    rows = call(store, "query_sessions_table", limit=limit) or []
    for row in rows:
        if not isinstance(row, dict):
            continue
        sid = row.get("session_id")
        if not sid:
            continue
        events = call(store, "query_events", session_id=sid,
                      limit=events_limit) or []
        cost = row.get("cost_usd")
        tokens = row.get("total_tokens") or 0
        priced = isinstance(cost, (int, float)) and not isinstance(cost, bool) \
            and (cost > 0 or not tokens)
        runtime = str(sid).split(":", 1)[0] if ":" in str(sid) \
            else str(row.get("agent_type") or "unknown")
        bundles.append({
            "session_id": sid,
            "runtime": runtime,
            "node_id": row.get("node_id"),
            "started_at": row.get("started_at"),
            "cost_usd": float(cost) if priced else None,
            "cost_basis": "measured" if priced else None,
            "events": events,
        })
    return bundles
