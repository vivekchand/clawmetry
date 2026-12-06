"""routes/inventory.py — Agent Inventory tab API.

A single-pane control-tower roster of every agent on the node: what it runs,
what it costs, whether it is alive, and who owns it. One row per runtime (the
``_runtime_of_session`` prefix bucket; ``openclaw`` is always present as the
default bucket), enriched with the local owner label.

  GET  /api/inventory                  — the node-wide roster (or a single
                                         runtime's row when ?runtime=<rt> is set)
  POST /api/inventory/<agent_key>/owner — set the owner/notes label (local only)

The roster is composed from the SAME rollups the daemon ships in the snapshot
(``sync._build_runtime_summary`` + ``sync._build_agent_inventory``), so the
local dashboard and the hosted dashboard render identical numbers. Reads go
through the daemon proxy (``local_store_via_daemon``) so the dashboard process
never opens the writer-locked DuckDB.

CLOUD CONTRACT: this handler MUST never-raise and return
``{"agents": [], "total": 0}`` HTTP 200 on the store-less cloud container, so
the ``cm-cloud-inventory`` interceptor can cold-fall-through to it gracefully
(no silent blank card). The interceptor serves the real data from the snapshot
slice; this handler is the cold floor.
"""
from __future__ import annotations

import math
import time
from datetime import datetime

from flask import Blueprint, jsonify, request
from clawmetry.config import is_local_store_read_enabled

bp_inventory = Blueprint("inventory", __name__)


def _ls_call(method_name, **kwargs):
    """Cross-process LocalStore call with single-process fallback (issue #1088).

    Copied from routes/agents.py so the inventory route stays decoupled from
    dashboard.py."""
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


def _zero():
    return {"agents": [], "total": 0}


def _daemon_running() -> bool:
    try:
        from routes.local_query import _cached_discovery
        return _cached_discovery() is not None
    except Exception:
        return False


def _inventory_node_id() -> str:
    try:
        # The daemon uses this configured identity for heartbeat persistence.
        # LocalStore and its RPC proxy have no private _node_id accessor.
        from clawmetry.sync import load_config
        node_id = load_config().get("node_id")
        return node_id if isinstance(node_id, str) else ""
    except Exception:
        return ""


def _inventory_heartbeat(node_id) -> dict:
    """Read one current-node payload; expired billing is unavailable."""
    if not node_id:
        return {}
    try:
        rows = _ls_call("query_heartbeats", node_id=node_id, limit=1, include_data=True)
        if not rows or rows[0].get("node_id") != node_id:
            return {}
        data = rows[0].get("data")
        if not isinstance(data, dict) or data.get("node_id", node_id) != node_id:
            return {}
        data = dict(data)
        try:
            at = datetime.fromisoformat(rows[0]["ts"].replace("Z", "+00:00")).timestamp()
            fresh = 0 <= time.time() - at <= 90
        except (KeyError, TypeError, ValueError, OverflowError, AttributeError):
            fresh = False
        billing = data.get("billing")
        if not fresh or not isinstance(billing, dict) or billing.get("node_id", node_id) != node_id:
            data.pop("billing", None)
        return data
    except Exception:
        return {}


def _detected_runtimes(node_id=None, *, heartbeat=None) -> list:
    """Consume persisted collector observations, never request-time discovery."""
    node_id = node_id or _inventory_node_id()
    try:
        data = _inventory_heartbeat(node_id) if heartbeat is None else heartbeat
        runtimes = data.get("detected_runtimes")
        if not isinstance(runtimes, list):
            return []
        detected = []
        now = time.time()
        for row in runtimes[:100]:
            if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:
                continue
            original = row.get("presence")
            original = original if isinstance(original, dict) else {}
            at = original.get("observed_at")
            numeric = isinstance(at, (int, float)) and not isinstance(at, bool) and math.isfinite(at)
            fresh = numeric and 0 <= now - at <= 90
            state = original.get("state") if fresh else "unknown"
            if state not in ("present", "not_observed", "unknown"):
                state = "unknown"
            roles = original.get("roles")
            roles = [r for r in roles if r in ("app", "cli", "service")] if isinstance(roles, list) and state == "present" else []
            try:
                sessions = max(0, int(row.get("sessions") or 0))
            except (TypeError, ValueError, OverflowError):
                sessions = 0
            detected.append({
                "name": row["id"], "displayName": row.get("label") or row["id"],
                "sessionCount": sessions, "dataPresent": sessions > 0,
                "running": state == "present" if state != "unknown" else None,
                "runningKnown": state != "unknown",
                "presence": {"state": state, "roles": roles, "observed_at": at if numeric else None},
            })
        return detected
    except Exception:
        return []


def _build_local_inventory():
    """Compose the node-wide roster locally, reusing the daemon's builder so the
    shape matches the snapshot byte-for-byte. Never raises; returns the
    node-wide dict (``{nodeId, agents, nodeWideToolGroups, nodeWideEval,
    total}``) or ``None`` when there is no store to read."""
    try:
        from clawmetry import sync as _sync
    except Exception:
        return None

    try:
        runtime_summary = _sync._build_runtime_summary() or {}
    except Exception:
        runtime_summary = {}
    if not isinstance(runtime_summary, dict):
        runtime_summary = {}

    # Per-runtime outcome + activity, same helpers the snapshot uses.
    outcomes_by_rt: dict = {}
    activity_by_rt: dict = {}
    for rt in list(runtime_summary.keys()):
        try:
            o = _sync._outcomes_slice_for_snapshot(runtime=rt)
            if o:
                outcomes_by_rt[rt] = o
            a = _sync._collect_activity_counters_today(runtime=rt)
            if a:
                activity_by_rt[rt] = a
        except Exception:
            continue

    # Node-wide tool provenance + eval summary (header strip, NOT per-row).
    tool_groups = {}
    eval_summary = {}
    try:
        tc = _sync._build_tool_catalog_slice() or {}
        tool_groups = tc.get("groups", {}) or {}
    except Exception:
        tool_groups = {}
    try:
        es = _ls_call("query_eval_summary", window_hours=24)
        eval_summary = es if isinstance(es, dict) else {}
    except Exception:
        eval_summary = {}

    # Owner labels (local DuckDB) + node id.
    agent_meta = _ls_call("query_agent_meta") or {}
    if not isinstance(agent_meta, dict):
        agent_meta = {}
    node_id = _inventory_node_id()
    heartbeat = _inventory_heartbeat(node_id)
    detected = _detected_runtimes(node_id, heartbeat=heartbeat)
    # A fresh process observation can establish a row without saved sessions.
    runtime_summary = dict(runtime_summary)
    for row in detected:
        if row["presence"]["state"] == "present":
            runtime_summary.setdefault(row["name"], {"sessions": 0})

    # Recency liveness, read from the SAME typed sessions table
    # ``/api/live-sessions`` uses so the Agents tab and the Home hero can never
    # disagree about what is working right now. ``None`` (not ``{}``) when the
    # read fails, so the roster renders "unknown" instead of a confident zero.
    live_by_rt = None
    try:
        rows = _ls_call("query_sessions_table", limit=200)
        if rows is not None:
            live_by_rt = _sync._live_counts_by_runtime(rows)
    except Exception:
        live_by_rt = None

    try:
        node_wide, _by_rt = _sync._build_agent_inventory(
            runtime_summary,
            outcomes_by_rt,
            activity_by_rt,
            tool_groups,
            eval_summary,
            detected,
            agent_meta,
            node_id,
            live_by_rt=live_by_rt,
            probe_processes=False,
            billing_payload=heartbeat.get("billing"),
        )
        return node_wide
    except Exception:
        return None


@bp_inventory.route("/api/inventory")
def api_inventory():
    """Agent-Inventory roster. Never-raises; returns ``{agents:[],total:0}`` HTTP
    200 when there is no local store (the cloud cold-fallthrough contract)."""
    # Store-less / cloud: honest zero, HTTP 200 (NOT a 500).
    if not is_local_store_read_enabled():
        return jsonify(_zero())

    try:
        node_wide = _build_local_inventory()
    except Exception:
        node_wide = None
    if not node_wide or not isinstance(node_wide, dict) or not node_wide.get("agents"):
        # Local store enabled but roster empty — surface detected runtimes so
        # the UI can render an honest "daemon not ingesting yet" state instead
        # of the misleading "No agents yet" copy (issue #3917).
        detected = _detected_runtimes()
        if detected:
            return jsonify({
                "agents": [],
                "total": 0,
                "detectedRuntimes": detected,
                "daemonRunning": _daemon_running(),
            })
        return jsonify(_zero())

    # Per-runtime no-leak: when a specific runtime is requested, return ONLY
    # that runtime's row (or zero), never the node-wide set.
    rt = (request.args.get("runtime") or "").strip().lower()
    if rt and rt != "all":
        for a in node_wide.get("agents", []):
            if a.get("agentKey") == rt:
                out = {
                    "nodeId": node_wide.get("nodeId", ""),
                    "agents": [a],
                    "total": 1,
                }
                return jsonify(out)
        return jsonify(_zero())

    return jsonify(node_wide)


@bp_inventory.route("/api/inventory/<agent_key>/owner", methods=["POST"])
def api_inventory_set_owner(agent_key: str):
    """Set the owner (and optional note) label for a runtime. Local-only: the
    write goes through the daemon proxy to the writer-locked DuckDB; cloud
    cold-falls-through (the cloud relay is read-only)."""
    if not is_local_store_read_enabled():
        return jsonify({"ok": False, "error": "local store disabled"}), 200
    key = (agent_key or "").strip().lower()
    if not key:
        return jsonify({"ok": False, "error": "missing agent_key"}), 400
    body = request.get_json(silent=True) or {}
    owner = body.get("owner")
    notes = body.get("notes")
    # Normalise empty owner to a stored empty string (client renders "me");
    # None means "don't touch" so a notes-only update keeps the owner.
    if owner is not None:
        owner = str(owner).strip()
    if notes is not None:
        notes = str(notes)
    try:
        _ls_call("set_agent_meta", agent_key=key, owner=owner, notes=notes)
    except Exception:
        return jsonify({"ok": False, "error": "write failed"}), 200
    return jsonify({"ok": True, "agentKey": key, "owner": owner})
