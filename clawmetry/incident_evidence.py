"""Stable detector evidence and conservative, positive recovery proofs.

No I/O in normalization or proof construction. The daemon reconciler uses its
existing store handle; it never reads a transcript or changes a policy latch.
"""
from __future__ import annotations

import json
import math

from clawmetry.incident_store import DURABLE_KINDS, LIFECYCLE_KINDS, clean_refs, epoch_ms


def _finite_ts(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) else None


def call_id(data, *, include_id=False, _depth=0):
    if not isinstance(data, dict) or _depth > 4:
        return ""
    keys = ("tool_call_id", "tool_use_id", "call_id", "callId", "toolCallId", "toolUseId",
            "gen_ai.tool.call.id", "tool.call.id") + (("id",) if include_id else ())
    for key in keys:
        value = data.get(key)
        if isinstance(value, str) and value.strip() and len(value) <= 1024:
            return value
    for key in ("message", "extra"):
        value = call_id(data.get(key), include_id=include_id, _depth=_depth + 1)
        if value:
            return value
    return ""


def enrich_steps(steps, events):
    """Attach source IDs and match results by native ID before inference.

    The caller passes the SAME chronological window used to assign ``i``.
    No result is guessed to belong to the last of several pending calls.
    """
    pending = []
    by_id = {}
    last_tool_failed = False
    progress_context_at = None
    for step in steps:
        if not isinstance(step, dict):
            continue
        idx = step.get("i")
        if type(idx) is not int or not 0 <= idx < len(events):
            continue
        ev = events[idx]
        if not isinstance(ev, dict):
            ev = {}
        data = ev.get("data")
        if isinstance(data, (bytes, bytearray, memoryview, str)):
            try:
                raw = data if isinstance(data, str) else bytes(data).decode("utf-8", "replace")
                data = json.loads(raw)
            except (TypeError, ValueError):
                data = {}
        if not isinstance(data, dict):
            data = {}
        step["event_id"] = ev.get("id") or ""
        step["ts"] = epoch_ms(ev.get("ts"))
        step["event_type"] = ev.get("event_type") or ""
        span_id = data.get("span_id")
        trace_id = data.get("trace_id")
        step["span_id"] = span_id if isinstance(span_id, str) else ""
        step["trace_id"] = trace_id if isinstance(trace_id, str) else ""
        # A retry explanation after a failed tool is narration, not proof
        # that the loop made progress. Preserve that uncertainty until a
        # known tool outcome or a new user turn provides another fact.
        if step["kind"] == "user":
            last_tool_failed = False
            progress_context_at = step["ts"]
        elif step["kind"] == "tool_result":
            if step["is_error"]:
                last_tool_failed = True
                progress_context_at = None
            elif step.get("outcome_known"):
                last_tool_failed = False
                progress_context_at = step["ts"]
        step["progress_text"] = (step["kind"] == "text" and step.get("has_text")
                                 and not last_tool_failed)
        step["progress_context_at"] = progress_context_at
        if step["kind"] == "tool_call":
            pending.append(step)
            if step.get("tool_call_id"):
                by_id[step["tool_call_id"]] = step
        elif step["kind"] == "tool_result":
            cid = step.get("tool_call_id") or call_id(data)
            step["tool_call_id"] = cid
            match = by_id.get(cid) if cid else None
            relationship = "native" if match else "unavailable"
            if not cid:
                possible = [s for s in pending if not step["tool"] or s["tool"] == step["tool"]]
                if len(possible) == 1:
                    match, relationship = possible[0], "inferred_single_pending"
            if match:
                # The native identity is authoritative even when the result
                # mislabels the name. Keep inference explicitly labelled.
                step["tool"] = match["tool"]
                step["call_event_id"] = match["event_id"]
                step["call_args_hash"] = match["args_hash"]
                step["call_mutates"] = bool(match.get("mutates"))
                if match in pending:
                    pending.remove(match)
                if match.get("tool_call_id"):
                    by_id.pop(match["tool_call_id"], None)
            step["relationship"] = relationship
    return steps


def reference(step):
    return {k: step.get(k) for k in ("event_id", "ts", "tool_call_id", "span_id", "trace_id")}


def attach_evidence(incident, steps):
    """Resolve window-relative localization before that window moves."""
    if not isinstance(incident, dict) or incident.get("kind") not in DURABLE_KINDS:
        return incident
    first = incident.get("first_bad_step")
    if type(first) is not int or first < 0:
        return incident
    if incident.get("kind") in LIFECYCLE_KINDS:
        selected = [s for s in steps if s["i"] >= first]
    else:
        indices = incident.pop("_evidence_step_indices", None)
        indices = {i for i in indices if type(i) is int and i >= 0} if isinstance(indices, (list, tuple, set)) else set()
        selected = [s for s in steps if s.get("i") in indices]
    if incident["kind"] == "repeated_tool_failure":
        ev_map = incident.get("evidence")
        tool = ev_map.get("tool") if isinstance(ev_map, dict) else None
        selected = [s for s in selected if s["kind"] == "tool_result"
                    and s["is_error"] and (s["tool"] or "tool") == tool]
    elif incident["kind"] == "stuck_loop":
        selected = [s for s in selected if s["kind"] == "tool_call"]
        if not isinstance(incident.get("evidence"), dict):
            incident["evidence"] = {}
        incident["evidence"]["call_signatures"] = list(dict.fromkeys(
            (s["tool"], s["args_hash"]) for s in selected))[:16]
    incident["evidence_refs"] = clean_refs([reference(s) for s in selected])
    if incident["evidence_refs"]:
        incident["first_bad_event_id"] = incident["evidence_refs"][0]["event_id"]
    return incident


def positive_recovery(episode, steps, *, before_index=None):
    """Find later positive progress; absence of a detector is never proof."""
    if not isinstance(episode, dict):
        return None
    last = _finite_ts(episode.get("last_evidence_at"))
    if last is None:
        return None
    before_i = before_index if type(before_index) is int else None
    raw_evidence = episode.get("evidence")
    evidence = raw_evidence if isinstance(raw_evidence, dict) else {}
    raw_sigs = evidence.get("call_signatures")
    signatures = set()
    if isinstance(raw_sigs, (list, tuple)):
        for s in raw_sigs:
            if isinstance(s, (list, tuple)) and len(s) == 2:
                if (s[0] is None or isinstance(s[0], str)) and (s[1] is None or isinstance(s[1], str)):
                    signatures.add((s[0], s[1]))
    for step in steps:
        if not isinstance(step, dict):
            continue
        step_ts = _finite_ts(step.get("ts"))
        step_i = step.get("i")
        if (not step.get("event_id") or step_ts is None or step_ts <= last
                or (before_i is not None and type(step_i) is int and step_i >= before_i)):
            continue
        success = (step.get("kind") == "tool_result" and not step.get("is_error")
                   and step.get("outcome_known"))
        if episode.get("kind") == "repeated_tool_failure":
            if success and step.get("tool") and step.get("tool") == evidence.get("tool"):
                return dict(reference(step), reason="tool_succeeded")
        elif episode.get("kind") == "stuck_loop":
            # A bounded window may start after the implicated failure.
            # Text alone cannot establish that the missing context changed.
            context_at = _finite_ts(step.get("progress_context_at"))
            progressed = bool(step.get("progress_text") and context_at is not None
                              and context_at > last)
            progressed = progressed or step.get("event_type") == "session.completed"
            if success and step.get("call_event_id"):
                changed = signatures and (step.get("tool"), step.get("call_args_hash")) not in signatures
                progressed = progressed or step.get("call_mutates") or changed
            if progressed:
                return dict(reference(step), reason="progress_observed")
    return None


def reconcile_session(store, incidents, events, steps, *, session_id, runtime,
                      node_id, completed=True, disabled=(), observed_at=None):
    """Reconcile one successfully inspected window; returns kind -> episode.

    A recovery before a newly implicated stretch closes the previous episode
    first, so recurrence in the same read window still gets a fresh identity.
    """
    if not completed or not events or not steps or not node_id:
        return {}
    enabled = DURABLE_KINDS.difference(disabled or ())
    current = {
        inc["kind"]: inc for inc in (incidents or ())
        if isinstance(inc, dict) and inc.get("kind") in enabled
    }
    previous = store.query_incident_heads(session_id=session_id, runtime=runtime,
                                          node_id=node_id)
    for episode in previous:
        kind = episode["kind"]
        if kind not in enabled.intersection(LIFECYCLE_KINDS) or episode["state"] == "recovered":
            continue
        raw_before = current.get(kind, {}).get("first_bad_step")
        proof = positive_recovery(episode, steps,
                                  before_index=raw_before if type(raw_before) is int else None)
        if proof:
            store.recover_incident(incident_id=episode["incident_id"], recovery_ref=proof,
                                   observed_at=observed_at)
    out = {}
    for kind, inc in current.items():
        episode = store.record_incident_observation(incident=inc, node_id=node_id,
                                                    observed_at=observed_at)
        if episode:
            inc["incident_id"] = episode["incident_id"]
            inc["incident_state"] = episode["state"]
            out[kind] = episode
    return out


def reconcile_ended_sessions(store, active_session_ids, *, disabled=(), observed_at=None):
    """Recently completed sessions still need their final positive proof read.

    This does not run detectors or controls on a completed session. Bounded by
    the open-head read and the existing detector event window. Each inactive
    session is read once even if it has two open kinds.
    """
    from clawmetry import detectors
    active = active_session_ids or ()
    disabled_set = disabled or ()
    windows = {}
    for episode in store.query_incident_heads():
        if episode["kind"] not in LIFECYCLE_KINDS:
            continue
        if episode["session_id"] in active or episode["kind"] in disabled_set:
            continue
        key = (episode["session_id"], episode["runtime"], episode["node_id"])
        if key not in windows:
            events = store.query_incident_window(session_id=key[0], runtime=key[1], node_id=key[2])
            windows[key] = detectors.normalize_events(events) if events else []
        proof = positive_recovery(episode, windows[key])
        if proof:
            store.recover_incident(incident_id=episode["incident_id"], recovery_ref=proof,
                                   observed_at=observed_at)
