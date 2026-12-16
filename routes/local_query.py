"""routes/local_query.py — coherent local query API over the DuckDB store.

Implements phase 1A of issue #960 (epic #964). Adds an `/api/local/*` HTTP
surface over `clawmetry.local_store`. Two transports will share these
shapes:

* **Local HTTP** — what's in this file. Bound to `127.0.0.1:8900` by the
  OSS dashboard. Used by the OSS local-only browser experience and by any
  CLI/tooling that wants to introspect the local store.
* **WebSocket relay** (follow-up PR) — the daemon opens a long-lived WS to
  `wss://app.clawmetry.com/api/node/relay`; cloud-side dashboards send
  `{type:"query", shape:"events", args:{...}}` frames; the daemon dispatches
  to the same in-process functions exposed here, returns chunked rows over
  the WS. By keeping the dispatch in `_dispatch()`, both transports stay in
  sync — fix the SQL once, both surfaces benefit.

Response shapes mirror the cloud `/api/cloud/*` JSON so the dashboard can
swap backends with no client edits — see PRD #964 for the design.

Auth: none. Bound to localhost. Cloud sync of these endpoints — when it
happens — goes through the WS relay, which has its own auth (cm_ token +
node_id ownership check).
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any

from flask import Blueprint, jsonify, request

log = logging.getLogger("clawmetry.local_query")

bp_local_query = Blueprint("local_query", __name__)


# ── Allowlist of query shapes (used by both HTTP + future WS relay) ────────

# A "shape" is a named query the relay is allowed to dispatch. Keeping it
# explicit (not raw SQL pass-through) means the cloud relay can never run
# arbitrary SELECT against the user's local DuckDB — only what we've
# whitelisted here.
#
# Issue #2987 (Query Spine P1): the allowlist is now DERIVED from the
# declared q/1 contract registry in ``clawmetry/query_contract.py`` —
# one source of truth shared by this module, ``docs/QUERY_CONTRACT.md``
# (generated), and the drift CI test. Adding a shape means adding a
# "live" registry entry (with its arg schema + trust class) first; a
# shape with no registry entry fails ``tests/test_query_contract_drift.py``.
# The derived dict is byte-identical to the historical literal:
#   events/sessions/aggregates/transcript/spans/traces/external_calls/
#   search -> their LocalStore method names, health -> None (special:
#   ``_dispatch`` calls ``store.health()`` directly).
from clawmetry.query_contract import live_shapes as _qc_live_shapes

_SHAPES = _qc_live_shapes()


def _store():
    """Lazy-import. Avoids paying duckdb's import cost on Flask boot when
    the user never hits these endpoints. Always opens read-only — this
    process is a reader; the daemon process owns the writer lock. When
    daemon + dashboard share a process, ``get_store(read_only=True)``
    transparently shares the writer's connection.

    NOTE: when the daemon runs as a SEPARATE process (the launchd/systemd
    install case), DuckDB's exclusive lock blocks even RO opens. In that
    case ``_dispatch()`` proxies to the daemon's local_server first;
    this fallback only fires in single-process mode.
    """
    from clawmetry import local_store
    return local_store.get_store(read_only=True)


# ── Daemon-hosted proxy (cross-process DuckDB lock fix) ─────────────────────

import json as _json
import os as _os

_DISCOVERY_PATH = _os.path.expanduser("~/.clawmetry/local_query.json")
_PROXY_TIMEOUT_SECS = 5.0
# The daemon's local_server is threaded, but DuckDB serializes queries on its
# single connection — so heavy reads (e.g. query_events) under a page-load
# fan-out can queue past the timeout and surface as a transient EMPTY result
# (urlopen raises → caller returns None → blank tab). Retry on TIMEOUTS only
# (contended DuckDB) with backoff + a longer per-attempt timeout; fail fast on
# connection errors (daemon down → fall through to direct open).
_PROXY_TIMEOUTS = (5.0, 9.0)  # per-attempt seconds; len() == max attempts


def _is_timeout_err(e):
    import socket as _socket
    if isinstance(e, (_socket.timeout, TimeoutError)):
        return True
    return isinstance(getattr(e, "reason", None), (_socket.timeout, TimeoutError))


def _urlopen_retry(req):
    """POST to the daemon with timeout-aware retry. Returns the parsed JSON
    body or raises the last exception. Retries only on timeouts (contended
    DuckDB), not connection errors (which mean the daemon is down)."""
    import urllib.request
    last = None
    n = len(_PROXY_TIMEOUTS)
    for i, t in enumerate(_PROXY_TIMEOUTS):
        try:
            with urllib.request.urlopen(req, timeout=t) as resp:  # nosec B310 - loopback literal
                return _json.loads(resp.read().decode("utf-8"))
        except Exception as e:  # noqa: BLE001 — re-raised below
            last = e
            if _is_timeout_err(e) and i < n - 1:
                time.sleep(0.2 * (i + 1))
                continue
            raise
    raise last


def _read_discovery():
    """Read ``~/.clawmetry/local_query.json`` if present + still valid.
    Returns ``{port, token}`` or None."""
    try:
        with open(_DISCOVERY_PATH) as fh:
            data = _json.load(fh)
        port = int(data.get("port") or 0)
        token = data.get("token") or ""
        pid = int(data.get("pid") or 0)
        if not (port and token and pid):
            return None
        # Cheap liveness check: PID alive? Avoids the ~5s socket
        # connect-refused wait when the daemon was killed but the file
        # wasn't cleaned up (atexit doesn't fire on SIGKILL). Uses the
        # portable probe: os.kill(pid, 0) never raises on Windows, so it
        # would treat every stale discovery file as a live daemon.
        from clawmetry.process_control import is_alive as _pid_alive

        if not _pid_alive(pid):
            return None
        # The daemon only owns ITS DuckDB. A process pointed at a different
        # file (CLAWMETRY_LOCAL_STORE_PATH — pytest fixtures, a scratch DB)
        # must not forward reads OR writes to it: that is how test fixture
        # rows ended up in an operator's live alert_rules table.
        from clawmetry.local_server import discovery_serves_this_db
        if not discovery_serves_this_db(data):
            return None
        return {"port": port, "token": token}
    except (FileNotFoundError, ValueError, OSError):
        return None


def _proxy_dispatch(shape: str, args: dict):
    """Forward the dispatch to the daemon's local_server. Returns the
    response dict on success, raises on failure."""
    # Loop-break: if local_server is running in THIS process we ARE the
    # daemon — proxying would just hit our own handler and recurse.
    try:
        from clawmetry import local_server as _ls
        if _ls.is_running():
            raise RuntimeError("dispatch is in-daemon; skipping proxy")
    except ImportError:
        pass
    disc = _read_discovery()
    if not disc:
        raise FileNotFoundError("daemon local_server not discoverable")
    import urllib.request
    payload = _json.dumps({"shape": shape, "args": args}).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{disc['port']}/api/local/query",
        data=payload,
        headers={
            "Authorization": f"Bearer {disc['token']}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    return _urlopen_retry(req)


def _coerce_args(shape: str, raw: dict) -> dict:
    """Strict per-shape arg coercion. Drops anything not in the per-shape
    allowed-keys set, casts limit/since/until to safe types."""
    if shape in ("error_groups", "session_catalog"):
        args = {key: raw.get(key) or None for key in ("node_id", "runtime", "session_id")}
        args["limit"] = _safe_int(raw.get("limit"), default=500 if shape == "error_groups" else 100,
                                  lo=1, hi=1000 if shape == "error_groups" else 200)
        if shape == "error_groups":
            args["days"] = _safe_int(raw.get("days"), default=7, lo=1, hi=90)
        return args
    if shape == "activity":
        return {"node_id": raw.get("node_id") or None, "runtime": raw.get("runtime") or None,
                "session_id": raw.get("session_id") or None, "cursor": raw.get("cursor") or None,
                "limit": _safe_int(raw.get("limit"), default=100, lo=1, hi=200)}
    if shape == "incidents":
        return {"runtime": raw.get("runtime") or None, "node_id": raw.get("node_id") or None,
                "session_id": raw.get("session_id") or None, "state": raw.get("state") or None,
                "incident_id": raw.get("incident_id") or None,
                "limit": _safe_int(raw.get("limit"), default=100, lo=1, hi=500)}
    if shape == "investigation":
        for key in ("session_id", "runtime", "node_id"):
            if not isinstance(raw.get(key), str) or not raw[key] or len(raw[key]) > 1024:
                raise ValueError("investigation requires session_id, runtime and node_id")
        return {"session_id": raw["session_id"], "runtime": raw["runtime"],
                "node_id": raw["node_id"], "incident_id": raw.get("incident_id") or None,
                "cursor": raw.get("cursor") or None, "event_id": raw.get("event_id") or None,
                "limit": _safe_int(raw.get("limit"), default=100, lo=1, hi=200)}
    if shape in ("physical_ai_runs", "physical_ai_events"):
        from clawmetry.physical_ai.query_args import coerce_query_args
        return coerce_query_args(shape, raw)
    if shape == "robotics_runs":
        return {"limit": _safe_int(raw.get("limit"), default=50, lo=1, hi=100),
                "before_ns": raw.get("before_ns"), "before_run_id": raw.get("before_run_id")}
    if shape == "robotics_events":
        if not raw.get("run_id"):
            raise ValueError("robotics_events requires run_id")
        if type(raw.get("tail", False)) is not bool:
            raise ValueError("robotics_events tail must be a boolean")
        return {"run_id": raw["run_id"],
                "before": raw.get("before"), "tail": raw.get("tail", False),
                "after": _safe_int(raw.get("after"), default=0, lo=0, hi=1000000000),
                "limit": _safe_int(raw.get("limit"), default=500, lo=1, hi=1000)}
    if shape == "robotics_incidents":
        if not isinstance(raw.get("run_id"), str) or not re.fullmatch(r"[0-9a-f]{32}", raw["run_id"]):
            raise ValueError("robotics_incidents requires a valid run_id")
        return {"run_id": raw["run_id"], "before_ns": raw.get("before_ns"), "before_id": raw.get("before_id"),
                "limit": _safe_int(raw.get("limit"), default=64, lo=1, hi=64)}
    if shape == "events":
        return {
            "session_id": raw.get("session_id"),
            "agent_id":   raw.get("agent_id"),
            "event_type": raw.get("event_type"),
            "since":      raw.get("since"),
            "until":      raw.get("until"),
            "limit":      _safe_int(raw.get("limit"), default=200, lo=1, hi=5000),
        }
    if shape == "sessions":
        return {
            "agent_id": raw.get("agent_id"),
            "since":    raw.get("since"),
            "until":    raw.get("until"),
            "limit":    _safe_int(raw.get("limit"), default=100, lo=1, hi=2000),
        }
    if shape == "aggregates":
        return {
            "agent_id": raw.get("agent_id"),
            "since":    raw.get("since"),
            "until":    raw.get("until"),
        }
    if shape == "transcript":
        sid = raw.get("session_id")
        if not sid:
            raise ValueError("transcript shape requires session_id")
        return {
            "session_id": sid,
            "limit":      _safe_int(raw.get("limit"), default=500, lo=1, hi=5000),
        }
    if shape == "transcript_page":
        sid = raw.get("session_id")
        if not sid:
            raise ValueError("transcript_page shape requires session_id")
        bt = raw.get("before_ts")
        try:
            bt = int(bt) if bt is not None and str(bt).strip() != "" else None
        except (TypeError, ValueError):
            bt = None
        return {
            "session_id": sid,
            "before_ts":  bt,
            "limit":      _safe_int(raw.get("limit"), default=150, lo=1, hi=250),
        }
    if shape == "health":
        return {}
    if shape == "similar_sessions":
        sid = raw.get("session_id")
        if not sid:
            raise ValueError("similar_sessions shape requires session_id")
        return {
            "session_id":  sid,
            "window_days": _safe_int(raw.get("window_days"), default=30, lo=1, hi=365),
            "limit":       _safe_int(raw.get("limit"), default=10, lo=1, hi=50),
        }
    if shape == "spans":
        return {
            "trace_id":   raw.get("trace_id"),
            "session_id": raw.get("session_id"),
            "agent_type": raw.get("agent_type"),
            "since":      raw.get("since"),
            "until":      raw.get("until"),
            "limit":      _safe_int(raw.get("limit"), default=200, lo=1, hi=2000),
        }
    if shape == "quality_review":
        from clawmetry.quality_bridge import READS, QualityRequestError
        if not isinstance(raw,dict):
            raise QualityRequestError("read_scope")
        if not isinstance(raw.get("operation","capabilities"),str) or raw.get("operation","capabilities") not in READS:
            raise QualityRequestError("reads_only")
        for key in ("owner_id","node_id","generation","app_id"):
            if not isinstance(raw.get(key),str) or not 1<=len(raw[key])<=256:
                raise QualityRequestError("read_scope")
        return {key:raw.get(key) for key in ("owner_id","node_id","generation","app_id","id","cursor","version","format")} | {
            "operation":raw.get("operation","capabilities"),"limit":_safe_int(raw.get("limit"),default=50,lo=1,hi=100)}
    if shape == "application_history":
        # The store validates semantic bounds. Keep coercion transport-neutral.
        for required in ("agent_type", "since_ms", "until_ms"):
            if raw.get(required) is None:
                raise ValueError("Choose an application and date range.")
        return {
            "agent_type": raw.get("agent_type"), "since_ms": raw.get("since_ms"),
            "until_ms": raw.get("until_ms"), "view": raw.get("view") or "traces",
            "trace_id": raw.get("trace_id"), "span_id": raw.get("span_id"),
            "conversation_id": raw.get("conversation_id"), "cursor": raw.get("cursor"),
            "model": raw.get("model"), "provider": raw.get("provider"),
            "limit": _safe_int(raw.get("limit"), default=50, lo=1, hi=100),
        }
    if shape == "traces":
        return {
            "session_id": raw.get("session_id"),
            "agent_type": raw.get("agent_type"),
            "since":      raw.get("since"),
            "until":      raw.get("until"),
            "limit":      _safe_int(raw.get("limit"), default=100, lo=1, hi=1000),
        }
    if shape == "external_calls":
        return {
            "session_id": raw.get("session_id"),
            "since":      raw.get("since"),
            "until":      raw.get("until"),
            "limit":      _safe_int(raw.get("limit"), default=200, lo=1, hi=2000),
        }
    if shape == "models":
        return {
            "runtime": raw.get("runtime"),
            "since":   raw.get("since"),
            "until":   raw.get("until"),
            "limit":   _safe_int(raw.get("limit"), default=1000, lo=1, hi=10000),
        }
    if shape == "runtimes":
        return {
            "since": raw.get("since"),
            "until": raw.get("until"),
            "limit": _safe_int(raw.get("limit"), default=1000, lo=1, hi=10000),
        }
    if shape == "rollup_sessions":
        return {
            "runtime": raw.get("runtime"),
            "limit":   _safe_int(raw.get("limit"), default=200, lo=1, hi=2000),
        }
    if shape == "search":
        q = (raw.get("q") or "").strip()
        if not q:
            raise ValueError("search shape requires non-empty 'q' parameter")
        return {
            "q":      q,
            "model":  raw.get("model") or None,
            "status": raw.get("status") or None,
            "since":  raw.get("since"),
            "until":  raw.get("until"),
            "limit":  _safe_int(raw.get("limit"), default=50, lo=1, hi=500),
        }
    if shape == "agent_graph":
        return {
            "runtime": raw.get("runtime") or None,
            "since": raw.get("since"),
            "until": raw.get("until"),
            "limit": _safe_int(raw.get("limit"), default=500, lo=1, hi=2000),
        }
    if shape == "replay_events":
        sid = raw.get("session_id")
        if not sid:
            raise ValueError("replay_events shape requires session_id")
        args = {
            "session_id": sid,
            "limit": _safe_int(raw.get("limit"), default=2000, lo=1, hi=10000),
            "after_ts": None,
            "after_span_id": None,
        }
        if raw.get("after_ts") is not None or raw.get("after_span_id") is not None:
            try:
                import math
                stamp = float(raw["after_ts"])
                span = raw["after_span_id"]
                if not math.isfinite(stamp) or not isinstance(span, str) or not span or len(span) > 4096:
                    raise ValueError("Invalid replay continuation")
            except (KeyError, ValueError, TypeError):
                raise ValueError("Invalid replay continuation") from None
            args.update(after_ts=stamp, after_span_id=span)
        return args
    if shape == "session_context":
        sid = raw.get("session_id")
        if not sid:
            raise ValueError("session_context shape requires session_id")
        return {
            "session_id": sid,
            "agent_type": raw.get("agent_type") or None,
            "limit": _safe_int(raw.get("limit"), default=200, lo=1, hi=1000),
        }
    raise ValueError(f"unknown shape: {shape}")


def _safe_int(v: Any, *, default: int, lo: int, hi: int) -> int:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _apply_24h_cap(args: dict) -> bool:
    """OSS / Cloud-Free retention cap for raw event reads (issue #1448).

    Mutates ``args`` in-place: when the caller is not a Pro user we clamp
    ``since`` to ``now - 24h``. Returns True when the cap was enforced so
    the response can surface the upgrade CTA. Pro users (validated via
    ``dashboard._is_pro_user``) bypass the cap entirely. Any failure
    fail-closes to non-Pro — we never leak unlimited history on a missing
    signal.
    """
    try:
        import dashboard as _d
        is_pro = bool(_d._is_pro_user())
    except Exception:
        is_pro = False
    if is_pro:
        return False
    from datetime import datetime, timedelta, timezone
    cap_iso = (
        datetime.now(timezone.utc) - timedelta(hours=24)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    since = args.get("since") or ""
    if not since or since < cap_iso:
        args["since"] = cap_iso
        return True
    return False


def _dispatch(shape: str, args: dict) -> dict:
    """Single-source-of-truth shape→method bridge. Both the HTTP and (future)
    WS transports call this. Returns a JSON-friendly dict ready to ship.

    Routing order:
      1. If a daemon local_server discovery file is present + alive,
         proxy through it (the daemon is the only process that can read
         the DuckDB while it owns the writer lock).
      2. Else fall back to opening the DuckDB directly (single-process
         mode, or daemon temporarily down).

    Arg coercion: callers are NOT required to pre-filter ``args``. Cloud-side
    callers (heartbeat-piggyback ``pending_queries`` from
    ``clawmetry-cloud/routes/cloud.py``) sometimes attach metadata like
    ``node_id`` for cloud-side routing that the local DuckDB-backed
    ``LocalStore`` methods don't accept. Without coercion that surfaced as
    a TypeError per heartbeat (one of the root causes behind the 2026-05-18
    "cloud shows 0 sessions" P0). ``_coerce_args`` runs the per-shape
    allowlist so unknown kwargs are dropped before the store call.
    """
    started = time.monotonic()
    try:
        args = _coerce_args(shape, args or {})
    except ValueError:
        # ``_coerce_args`` raises for required-arg violations (e.g. transcript
        # missing session_id). Let the caller see the original ValueError so
        # the cloud dispatcher logs a meaningful message.
        raise
    # Try the daemon proxy first. If it fails for ANY reason, fall
    # through to direct access — the dashboard never goes blank.
    try:
        body = _proxy_dispatch(shape, args)
        body["_via"] = "daemon_proxy"
        body["_elapsed_ms"] = int((time.monotonic() - started) * 1000)
        if shape == "sessions":
            _attach_nondeterminism(body)
        if shape == "transcript":
            _label_injected_context(body)
        return body
    except Exception:
        pass
    store = _store()
    if shape == "health":
        body = store.health()
    elif shape in ("quality_review", "application_history", "agent_graph", "transcript_page", "similar_sessions", "investigation", "activity", "error_groups", "session_catalog", "robotics_runs", "robotics_events", "robotics_incidents", "physical_ai_runs", "physical_ai_events", "replay_events"):
        # These return a dict directly (nodes/edges/count for agent_graph,
        # rows/has_more/next_before_ts for transcript_page), not a list, so
        # pass them through like health rather than wrapping in {"rows": ...}.
        body = getattr(store, _SHAPES[shape])(**args)
    else:
        method_name = _SHAPES[shape]
        rows = getattr(store, method_name)(**args)
        body = {"rows": rows, "count": len(rows)}
    if shape == "activity":
        from routes.brain import _stored_brain_events
        body["brain_events"] = _stored_brain_events(body.get("rows") or [])
    body["_shape"] = shape
    body["_via"] = "direct"
    body["_elapsed_ms"] = int((time.monotonic() - started) * 1000)
    if shape == "sessions":
        _attach_nondeterminism(body, store=store)
    if shape == "transcript":
        _label_injected_context(body)
    return body


def _label_injected_context(body: dict) -> None:
    """Stamp ``role: "context"`` on raw transcript rows that are harness
    context, not the person: Codex ``developer`` setup messages and user-role
    rows such as its "# AGENTS.md instructions" turn. The hosted session page
    renders these raw rows and labels a row by ``data.role``, so without this
    AGENTS.md showed as "you" and setup as "developer" (founder report
    2026-09-11). Mutates ``body["rows"]`` in place; never raises."""
    try:
        import json as _json
        from clawmetry.injected_context import is_injected_context
        for r in body.get("rows") or []:
            if not isinstance(r, dict):
                continue
            d = r.get("data")
            was_str = isinstance(d, str)
            if was_str:
                try:
                    d = _json.loads(d)
                except (TypeError, ValueError):
                    continue
            if not isinstance(d, dict):
                continue
            role = d.get("role")
            if role == "developer" or (
                    role == "user"
                    and (r.get("event_type") or "") not in ("tool_call", "tool_result")
                    and is_injected_context(d.get("content"))):
                d = dict(d)
                d["role"] = "context"
                r["data"] = _json.dumps(d) if was_str else d
    except Exception:
        log.debug("transcript context labelling failed", exc_info=True)


# Replay agreement is written by an opt-in scheduler and changes at most a
# few times an hour, so one cached read serves every sessions call in the
# window instead of a second store hop per request (perf is a cost).
_ND_CACHE: dict = {"ts": 0.0, "rows": {}}
_ND_TTL_SEC = 60.0


def _replay_stats_map(store=None) -> dict:
    now = time.monotonic()
    if (now - float(_ND_CACHE.get("ts") or 0)) < _ND_TTL_SEC:
        return _ND_CACHE.get("rows") or {}
    rows = None
    try:
        if store is not None:
            rows = store.query_session_replay_stats(limit=2000)
        else:
            rows = local_store_via_daemon("query_session_replay_stats", limit=2000)
            if rows is None:
                rows = _store().query_session_replay_stats(limit=2000)
    except Exception:
        rows = None
    out = {}
    for r in rows or []:
        if isinstance(r, dict) and r.get("session_id"):
            out[str(r["session_id"])] = r
    _ND_CACHE["ts"] = now
    _ND_CACHE["rows"] = out
    return out


def _attach_nondeterminism(body: dict, store=None) -> None:
    """Add ``nondeterminism`` to every session row: ``None`` when never
    measured (the honest default), else ``{runs, agreement_pct}``. Free on
    every plan; the run-by-run compare view stays behind ``per_run_compare``.
    Never raises; a failure leaves the rows untouched except for the null."""
    try:
        rows = body.get("rows") if isinstance(body, dict) else None
        if not isinstance(rows, list) or not rows:
            return
        stats = _replay_stats_map(store)
        for row in rows:
            if not isinstance(row, dict):
                continue
            sid = str(row.get("session_id") or row.get("sessionId") or row.get("id") or "")
            st = stats.get(sid) if sid else None
            if st and st.get("runs"):
                row["nondeterminism"] = {
                    "runs": int(st.get("runs") or 0),
                    "agreement_pct": st.get("agreement_pct"),
                    "measured_at": st.get("updated_at"),
                }
            else:
                row.setdefault("nondeterminism", None)
    except Exception:
        return


# ── HTTP routes ────────────────────────────────────────────────────────────


@bp_local_query.route("/api/local/health", methods=["GET"])
def http_health():
    try:
        return jsonify(_dispatch("health", {}))
    except Exception as e:
        return jsonify({"error": str(e)[:300]}), 503


@bp_local_query.route("/api/local/events", methods=["GET"])
def http_events():
    try:
        args = _coerce_args("events", request.args.to_dict())
        # Issue #1448 surface 4 — OSS / Cloud-Free users get capped to
        # the last 24h of raw events. Pro users bypass entirely. Mirrors
        # the pattern PR #1445 set on /api/flow/runs.
        capped_at_24h = _apply_24h_cap(args)
        body = _dispatch("events", args)
        body["capped_at_24h"] = capped_at_24h
        return jsonify(body)
    except Exception as e:
        return jsonify({"error": str(e)[:300]}), 500


@bp_local_query.route("/api/local/sessions", methods=["GET"])
def http_sessions():
    try:
        args = _coerce_args("sessions", request.args.to_dict())
        return jsonify(_dispatch("sessions", args))
    except Exception as e:
        return jsonify({"error": str(e)[:300]}), 500


def _http_rollup(shape: str):
    """GET for one of the daily rollup shapes of the query contract."""
    try:
        args = _coerce_args(shape, request.args.to_dict())
        return jsonify(_dispatch(shape, args))
    except Exception as e:
        return jsonify({"error": str(e)[:300]}), 500


@bp_local_query.route("/api/local/runtimes", methods=["GET"])
def http_runtimes():
    """Per-runtime daily activity and cost (the contract's ``runtimes`` shape).
    The docs have always shown this URL; only ``POST /api/local/query``
    served the shape, so the documented call returned the 404 page."""
    return _http_rollup("runtimes")


@bp_local_query.route("/api/local/models", methods=["GET"])
def http_models():
    """Per-model daily tokens and cost (the contract's ``models`` shape)."""
    return _http_rollup("models")


@bp_local_query.route("/api/local/aggregates", methods=["GET"])
def http_aggregates():
    try:
        args = _coerce_args("aggregates", request.args.to_dict())
        return jsonify(_dispatch("aggregates", args))
    except Exception as e:
        return jsonify({"error": str(e)[:300]}), 500


@bp_local_query.route("/api/local/transcript/<session_id>", methods=["GET"])
def http_transcript(session_id: str):
    try:
        args = _coerce_args("transcript", {"session_id": session_id, **request.args.to_dict()})
        return jsonify(_dispatch("transcript", args))
    except Exception as e:
        return jsonify({"error": str(e)[:300]}), 500


@bp_local_query.route("/api/local/spans/<span_id>", methods=["GET"])
def http_span_detail(span_id: str):
    """Full OTel span row including BLOB columns (input, output, attributes,
    events, links). Returns 404 for session-derived synthetic spans that do
    not live in the ``spans`` table."""
    try:
        rows = _store().query_spans(span_id=span_id, limit=1)
    except Exception as e:
        return jsonify({"available": False, "error": str(e)[:300]}), 503
    if not rows:
        return jsonify({"available": False}), 404
    return jsonify({"available": True, "span": rows[0]})


@bp_local_query.route("/api/local/spans", methods=["GET"])
def http_spans():
    """List spans. Filters: trace_id, session_id, agent_type, since, until, limit."""
    try:
        args = _coerce_args("spans", request.args.to_dict())
        return jsonify(_dispatch("spans", args))
    except Exception as e:
        return jsonify({"error": str(e)[:300]}), 500


@bp_local_query.route("/api/local/application-history", methods=["GET"])
def http_application_history():
    try:
        return jsonify(_dispatch("application_history", request.args.to_dict()))
    except ValueError as exc:
        return jsonify({"available": False, "message": str(exc)}), 400
    except Exception:
        log.warning("Application history is unavailable", exc_info=True)
        return jsonify({"available": False, "message": "History could not be loaded. Check the collector and try again."}), 503


@bp_local_query.route("/api/local/traces", methods=["GET"])
def http_traces():
    """List traces (one row per trace_id). Filters: session_id, agent_type, since, until, limit."""
    try:
        args = _coerce_args("traces", request.args.to_dict())
        return jsonify(_dispatch("traces", args))
    except Exception as e:
        return jsonify({"error": str(e)[:300]}), 500


@bp_local_query.route("/api/local/external-calls", methods=["GET"])
def http_external_calls():
    """List external (non-LLM) API calls captured by the interceptor.

    Optional query params: session_id, since (ISO), until (ISO), limit (int).
    When session_id is given, results are filtered to calls whose timestamp
    falls within that session's start/end window."""
    try:
        args = _coerce_args("external_calls", request.args.to_dict())
        return jsonify(_dispatch("external_calls", args))
    except Exception as e:
        return jsonify({"error": str(e)[:300]}), 500


@bp_local_query.route("/api/local/search", methods=["GET"])
def http_search():
    """Search sessions by title / eval-reason text.

    Required: ``q`` (search string). Optional: ``model``, ``status``,
    ``since`` (ISO), ``until`` (ISO), ``limit`` (int, default 50, max 500).
    Returns session summary rows matching the query, sorted newest-first.
    """
    try:
        args = _coerce_args("search", request.args.to_dict())
        return jsonify(_dispatch("search", args))
    except ValueError as e:
        return jsonify({"error": str(e)[:300]}), 400
    except Exception as e:
        return jsonify({"error": str(e)[:300]}), 500


@bp_local_query.route("/api/local/agent-graph", methods=["GET"])
def http_agent_graph():
    """Cross-session agent spawn graph. Optional: since, until (unix seconds), limit."""
    try:
        args = _coerce_args("agent_graph", request.args.to_dict())
        return jsonify(_dispatch("agent_graph", args))
    except Exception as e:
        return jsonify({"error": str(e)[:300]}), 500


@bp_local_query.route("/api/local/replay-events/<path:session_id>", methods=["GET"])
def http_replay_events(session_id: str):
    """Flat canonical replay-event rows for one session (#4813).

    Powers ``/api/replay-tree/<session_id>`` (the tree-building endpoint
    lives in ``routes/sessions.py``). Returned rows are ts-ascending; the
    endpoint layer groups them into turns/delegations/workflows.
    Empty ``rows`` is the honest shape until adapter mappers land.
    """
    try:
        raw = dict(request.args.to_dict())
        raw["session_id"] = session_id
        args = _coerce_args("replay_events", raw)
        return jsonify(_dispatch("replay_events", args))
    except ValueError as e:
        return jsonify({"error": str(e)[:300]}), 400
    except Exception as e:
        return jsonify({"error": str(e)[:300]}), 500


@bp_local_query.route("/api/local/sandbox-logs/<sandbox_name>", methods=["GET"])
def http_sandbox_logs(sandbox_name: str):
    """Return OCSF sandbox audit log events for a NemoClaw sandbox.

    Queries ``events WHERE event_type='sandbox.audit_log' AND
    agent_id=<sandbox_name>``. Optional query param: ``limit`` (int,
    default 50, max 200).  Gap #3299.
    """
    try:
        limit = min(int(request.args.get("limit", 50)), 200)
        rows = local_store_via_daemon(
            "query_events",
            event_type="sandbox.audit_log",
            agent_id=sandbox_name,
            limit=limit,
        )
        if rows is None:
            rows = _store().query_events(
                event_type="sandbox.audit_log",
                agent_id=sandbox_name,
                limit=limit,
            )
        return jsonify({"events": rows or [], "sandbox": sandbox_name})
    except Exception as e:
        return jsonify({"error": str(e)[:300]}), 500


@bp_local_query.route("/api/local/query", methods=["POST"])
def http_query():
    """Generic shape-dispatched endpoint. Mirrors the WS relay frame format,
    so the same JSON body works over either transport.
    POST /api/local/query  {"shape": "events", "args": {...}}
    """
    body = request.get_json(silent=True) or {}
    shape = body.get("shape")
    if shape == "quality_review":
        from clawmetry.quality_auth import browser_context, AuthorityError, public_authority_message
        from clawmetry.quality_bridge import daemon_request, request_error_message
        try:
            args=_coerce_args(shape,body.get("args") or {})
            context=browser_context(request)
            scope={key:args.pop(key) for key in ("owner_id","node_id","generation")}
            operation=args.pop("operation")
            return jsonify(daemon_request(operation,args,context,read=True,scope=scope))
        except AuthorityError as exc:
            return jsonify({"message":public_authority_message(exc)}),403
        except ValueError as exc:
            return jsonify({"message":request_error_message(exc)}),403
    if shape not in _SHAPES:
        return jsonify({"error": f"unknown shape: {shape!r}",
                        "allowed_shapes": sorted(_SHAPES.keys())}), 400
    try:
        args = _coerce_args(shape, body.get("args") or {})
        return jsonify(_dispatch(shape, args))
    except Exception as e:
        return jsonify({"error": str(e)[:300]}), 500


# ── Daemon proxy for individual LocalStore methods (issue #1088) ───────────
#
# Why a second endpoint distinct from ``/api/local/query``:
#   * ``/api/local/query`` is a STABLE public contract used by browsers, the
#     CLI, and the future WS relay. Its shapes are deliberately frozen.
#   * ``/__local_query__/<method>`` is an INTERNAL daemon-to-dashboard RPC.
#     It exposes a wider allowlist of LocalStore methods so the legacy
#     ``_try_local_store_*`` fast-paths in ``routes/`` can keep working
#     unchanged when the dashboard runs in a separate process from the sync
#     daemon (the launchd / systemd install case, where DuckDB's exclusive
#     writer lock blocks the dashboard from opening the file even read-only).
#   * The double-underscore prefix is a hint that the surface is private —
#     not a public API, not part of the WS relay protocol.
#
# Allowlist enforcement: every method must be named in ``_DAEMON_METHODS``.
# Returning a generic ``getattr(store, method)(**kwargs)`` would let an
# attacker who already had the bearer token call ``store._fetch("DROP …")``,
# which is a smaller foot-gun but still a foot-gun.

_DAEMON_METHODS = frozenset({
    "query_asimov_runs",
    "query_asimov_events",
    "query_physical_ai_runs",
    "query_physical_ai_events",
    "robotics_query",
    "robotics_runs",
    "robotics_events",
    "robotics_incidents",
    # `clawmetry maintenance rescrub-spans` (REQ-OBS-OTG-001): the operator's
    # explicit rescrub of spans stored before scrubbing existed. A dry run
    # unless apply=True; pages by span_id so each call stays bounded.
    "rescrub_spans",
    # Activity heatmap (day x hour event counts), aggregated in SQL. The
    # route used to pull 50k raw event rows through this proxy and bucket
    # them in Python; on a busy node the cap silently emptied the oldest
    # days of the 30-day grid.
    "activity_heatmap",
    # Cohort compare + similar runs (WO-60): routes/cohort.py reads both
    # through the proxy; the similarity walk runs in the daemon process.
    "query_cohort_sessions",
    "query_similar_sessions",
    "query_events",
    # Custom runtime ingest (clawmetry/custom_runs.py): the writes and the
    # read-back behind /api/v1/runs/*, each answered from what is stored.
    "custom_run_start",
    "custom_run_append",
    "custom_run_end",
    "custom_run_get",
    # Periodic OTLP exporter: ingest-ordered page, oldest first (P-021).
    "query_events_ingest_page",
    "query_improve_candidates",
    # Same rows as query_events with the two bulk ``data`` keys dropped
    # (content / tool_calls). The Cost-tab roll-ups scan 20k-50k events and
    # the full shape marshals ~38 MB per call, which is what starves sibling
    # reads until they trip _PROXY_TIMEOUTS and render a false empty tab.
    "query_events_slim",
    # Inputs & context: /api/sessions/<id>/context reads the session_context
    # table (system prompt, tools, runtime setup) through the daemon.
    "query_session_context",
    # Trail (schema v15): per-session intent + git outcome join. Read by
    # routes/sessions.py (/api/transcript, /api/sessions/<id>/git-outcomes)
    # from the dashboard process while the daemon holds the writer lock.
    "get_session_intent",
    "query_session_intents",
    "query_session_git_outcomes",
    # Delivery attribution: the per-pull-request roll-up and one session's
    # own artifact rows. Read by routes/attribution.py from the dashboard
    # process while the daemon holds the writer lock.
    "query_delivery",
    "query_session_artifacts",
    "query_session_git_counts",
    # Runtime event counts. NemoClawAdapter.detect() used to run
    # ``store._fetch("SELECT COUNT(*) ...")``, which _ProxyStore refuses
    # (private helpers would be arbitrary SQL over the RPC), so on every
    # standard install -- where the daemon owns the writer lock -- the call
    # returned None and NemoClaw, a FREE runtime, was never detected.
    "query_event_count",
    # Emergency-stop cwd lookup: routes/sessions.py:api_session_stop routes
    # family sids through process_control and needs the session's working
    # directory (sessions.cwd) to resolve the pid — read via the daemon so
    # the dashboard process never opens DuckDB itself.
    "get_session_location",
    # "Needs you" state. The hook receiver (routes/hooks.py) runs in the
    # DASHBOARD process while the daemon owns the writer lock, so these must
    # be proxied — an unlisted method is a silent no-op and the badge would
    # simply never appear.
    "set_session_attention",
    "clear_session_attention",
    # Lifecycle facts from runtime hooks (WO-61). The intake in
    # routes/hooks.py runs in the DASHBOARD process; an unlisted writer is a
    # silent no-op, so the trail would simply never show a denial.
    "ingest_lifecycle_events",
    "upsert_session_instructions",
    "get_session_instructions",
    "query_lifecycle_events",
    # Agent-Inventory roster (#task-12): ``sync._build_runtime_summary`` runs
    # in the DASHBOARD process when /api/inventory composes locally; without
    # this method the proxy returned None, ``by_runtime``/``by_runtime_model``
    # came back empty, and every roster row showed 0 conversations / $0 even
    # though the store had real sessions (live-hit 2026-07-29).
    "query_model_rollup",
    # #5643: fair per-runtime session picks for the cloud snapshot's
    # transcript slots. Also read by tests/diagnostics from the
    # dashboard process, which has no writer lock.
    "query_recent_sessions_by_runtime",
    "query_sessions",
    "query_sessions_table",
    "query_aggregates",
    # Issue #1394: per-day input/output/cache-read/cache-write token
    # split for the Tokens-tab daily chart. Replaces the legacy fast-path
    # that returned 0 for every split on real OpenClaw v3 installs.
    "query_daily_usage_splits",
    # Issue #5936: one usage fact per billable turn (tokens, model, Azure
    # deployment), valued at read time by the local /api/usage handler.
    # Read-only, and it returns no cost: the valuation is never stored.
    "query_usage_facts",
    # Issue #5289: Fish Audio TTS cost breakdown for /api/usage attribution.
    # TTS events store cost_usd in ``events``; this rollup surfaces per-provider
    # spend alongside the LLM model breakdown so audio synthesis costs are visible.
    "query_tts_provider_rollup",
    "query_heartbeats",
    "query_channels",
    # MOAT Tier-1 sweep (refs #1565): /api/flow/runs was opening DuckDB
    # directly via ``local_store.get_store(read_only=True)`` — fails on
    # multi-process installs because DuckDB's exclusive lock blocks even
    # read-only opens (per memory ``reference_duckdb_process_lock.md``).
    # Routed through the daemon proxy so the Flow tab "Past flow runs"
    # list serves fast on the standard launchd / systemd install.
    "query_flow_runs",
    # Issue #1256 follow-up: alert_rules + channel_config_status. PR #1258
    # routed /api/alerts/rules and /api/channels/status through the daemon
    # proxy but missed adding the methods to the allowlist — every call
    # 400'd, fell back to direct DuckDB open (lock contention), then to
    # gateway RPC (down), surfacing as the same 6 s timeout the PR was
    # supposed to fix. Adding both here closes the loop.
    "query_alert_rules",
    # Founder 2026-08-15: locally-created alert rules live in the fleet
    # SQLite DB, but ``sync._evaluate_alerts_local`` only ever reads DuckDB.
    # Nothing bridged the two (``ingest_alert_rule`` was cloud-relay-only),
    # so a rule created from the Alerts tab on a no-cloud node was evaluated
    # by nobody and sat on "never triggered" forever. routes/alerts.py now
    # mirrors on write/update/delete through these two.
    "ingest_alert_rule",
    # ── Guard: live session control + enforcement policies ──────────────
    # The Guard tab authors policies from the dashboard process, but the
    # daemon owns the DuckDB writer lock, so every one of these has to be
    # reachable through the proxy. Without them the reads return None and the
    # tab renders an empty state that looks like "no policies" rather than
    # "could not reach the store" — and the writes silently no-op.
    "query_session_policies",
    "upsert_session_policy",
    "delete_session_policy",
    "query_policy_actions",
    "delete_alert_rule",
    "query_channel_config_status",
    "query_crons",
    # Issue #605 DuckDB follow-up: per-job cron-run timeline. Read by
    # ``routes/crons.py:_cron_runs_from_duckdb`` via the daemon proxy.
    "query_cron_runs",
    "query_subagents",
    # Orchestration capture: events-join-free subagent rows (kind / workflow
    # run / prompt / reply / nowTool live in the data blob). Read by
    # /api/session-orchestration and the Brain feed's per-run header.
    "query_subagents_lite",
    # Context graph: decision-lineage tree (recursive subagent fan-out) for a session.
    "query_session_lineage",
    # Context graph: per-parent sub-agent cost rollup (true-cost-of-an-ask chip).
    "query_subagent_cost_rollup",
    # Context graph: the error->cause edge (failed spans + their parent).
    "query_session_errors",
    # OpenClaw run ledger (tasks/runs.sqlite mirror): sub-agents + crons +
    # CLI turns with status/timing/parent-child. Powers the Scheduler lane
    # monitor + sub-agent fan-out tree + cron run log off one source.
    "query_run_ledger",
    "query_run_ledger_lanes",
    # PRD P1-1 (governance): effective sandbox + tool policy per agent,
    # mirrored from `openclaw sandbox explain --json`. Powers the Tool Policy
    # tab (routes/policy.py:/api/tool-policy). Read-only; daemon owns writer.
    "query_tool_policy",
    # Issue #1597: parent session tool-timeline rollup needs to merge in
    # events from every child sub-agent session (the events table has no
    # parent_session_id column; the link lives on the subagents table). The
    # helper UNIONs parent + child query_events() results and tags child
    # rows with ``data._via_subagent_id``.
    "query_events_with_subagents",
    "query_memory_blobs",
    "query_system_snapshots",
    # Phase 3 (issue #1088 follow-up, 2026-05-13): per-feature aggregation
    # helpers powering the next batch of Bypass-Medium fast-paths.
    "query_compactions",
    "query_cost_split",
    # Issue #1597 class drain: sister helpers that UNION parent + child
    # sub-agent rows on per-session reads. Same pattern as
    # query_events_with_subagents — without these a parent that delegated
    # cost / model transitions to a Task-tool sub-agent reported zero on
    # the cost-split + session-model-journey routes.
    "query_cost_split_with_subagents",
    "query_session_model_journey",
    "query_session_model_journey_with_subagents",
    # Tier-1 (2026-05-15): /api/context-anatomy session-history bucket
    # off the JSONL scanner. Returns last non-zero usage.input_tokens
    # from the most-recent active session.
    "query_context_window_peek",
    # PRD P1-2 (Context Economics): per-turn context utilization over time +
    # compaction events tagged proactive/overflow + reclaimed tokens +
    # repeatedly-overflow-then-retry session flag. Powers the Context
    # Economics tab (routes/context_economics.py:/api/context-economics).
    "query_context_economics",
    # Per-runtime blowout-signal coverage (routes/context_economics.py:
    # /api/context-coverage).
    "query_context_coverage",
    # Phase 4 (issue #1088 follow-up, 2026-05-13): channel-message
    # foundation. Three helpers proved out the schema; the remaining 18
    # per-provider channel routes follow once these go green.
    "query_channel_messages",
    "query_channel_threads",
    "query_channel_summary",
    # Connector liveness (incident: node deaf ~37h, no alarm). health.py
    # reads connector.health signals via the proxy to classify each enabled
    # channel ok/degraded/down. Read-only; daemon owns the writer.
    "query_connector_health",
    # Issue #1282: NeMoClaw approvals fast-path was opening DuckDB writable
    # in routes/nemoclaw.py — collided with the daemon's writer lock.
    # Routed through proxy so /api/nemoclaw/pending-approvals stays fast.
    "query_approvals",
    # Accuracy-harness #1395 follow-up (approvals): drives ground truth
    # by calling LocalStore.ingest_approval / update_approval_decision via
    # the daemon proxy (the daemon owns the writer lock — same reason
    # query_approvals was added). Both methods are read-then-write under
    # the daemon's _write_lock, so concurrent dashboard / cloud-relay
    # decisions stay serialized.
    "ingest_approval",
    "update_approval_decision",
    # Issue #2201: asset registry (Self-Evolve findings → reviewable assets).
    # query_/get_ are reads; ingest_asset + update_asset_status are read-then-
    # write under the daemon's _write_lock — same pattern as approvals above.
    "query_assets",
    "get_asset",
    "ingest_asset",
    "update_asset_status",
    # Issue #1364: surface clawmetry/proxy.py LoopDetector signals on the
    # dashboard. Read by routes/health.py:/api/loop-signals via the daemon
    # proxy so the dashboard process never opens DuckDB writable.
    "query_recent_loop_signals",
    # WO-5 (repo AI-readiness): sessions joined to their loop signals by the
    # directory they ran in, so the Harness tab can put a repo's readiness
    # grade next to the stuck rate that repo actually produced. Read by
    # routes/readiness.py through this proxy -- the dashboard process never
    # opens DuckDB writable.
    "query_repo_activity",
    # Issue #1364 (MOAT 1.b): surface OTel spans we already persist.
    # Powers /api/spans + the Brain-tab "Spans" table.
    "query_recent_spans",
    # Issue #853: OTLP trace export. Full-filter variant used by
    # /api/export/traces when session_id / since / until are supplied.
    "query_spans",
    # Issue #1013: Trace 7 — one row per trace_id with aggregate stats.
    # Powers /api/local/traces + the cloud relay query.traces shape.
    "query_traces",
    "query_application_history",
    "query_quality_review",
    # Foreign OTLP / OpenLLMetry apps (#2822 stamps agent_type from
    # service.name): a single GROUP BY agent_type rollup so the runtime
    # switcher + Agent Inventory surface a bring-your-own-agent app that only
    # ever sent OTLP traces. Daemon snapshot-path use; allowlisted so the
    # local Inventory route can read it through the proxy too.
    "query_otlp_app_rollup",
    # OTLP span WRITE-through. The /v1/traces receiver runs in the dashboard
    # process, which does not own the DuckDB writer; get_store() returns a
    # _ProxyStore that forwards put_span here so the daemon (the writer) does
    # the real INSERT. Without this allowlist entry the proxy 400s and the span
    # silently vanishes, so a "bring your own agent" OTLP app never persists or
    # appears in the switcher / Inventory. Same write-through-proxy pattern as
    # set_agent_meta. The handler calls put_span(span=...) by keyword (the proxy
    # only forwards kwargs).
    "put_span",
    # REQ-OBS-OIA-001: the /v1/traces receiver writes a whole export in ONE
    # call and needs to know it landed. put_span returns None on success AND
    # when the proxy could not reach the daemon, so a lost span was
    # acknowledged as received; ingest_spans_batch returns a row count, and
    # only a failed call returns None. Keyword-only: ingest_spans_batch(spans=[...]).
    "ingest_spans_batch",
    # WO-7 daemon-free intake. The OTLP /v1/logs receiver runs in the
    # DASHBOARD process, which does not own the DuckDB writer lock, so its
    # batch write has to come through here or it silently no-ops on every
    # real install (the same trap put_span hit above). Call it by KEYWORD:
    # put_otlp_batch(records=[...], events=[...]) — the proxy forwards
    # **kwargs only. One call per OTLP export batch, not per record.
    "put_otlp_batch",
    # WO-55: sessions materialized from OTLP spans. The /v1/traces receiver
    # (dashboard process, no writer lock) recomputes the touched sessions'
    # rollups from the spans table and upserts sessions rows through the
    # daemon, so a span-only app (AgentCore, OpenLLMetry) shows in the
    # Sessions tab + runtime switcher. Keyword-only through the proxy:
    # materialize_otlp_sessions(session_ids=[...], environments={...}).
    "materialize_otlp_sessions",
    # Read side of the same table: per-team / per-repo / per-person rollups
    # over the daemon-free path, and the persisted-row count /api/otel-status
    # shows so an operator can tell durable storage from the in-memory cache.
    "query_otlp_records",
    "query_otlp_rollup",
    "count_otlp_records",
    # REQ-OBS-GWY-001: a LiteLLM proxy's usage by team / user / key, the
    # separate subtotal inside /api/usage/by-team. Read-only.
    "query_gateway_usage",
    # latest_otlp_record(service_name=..., agent_type=...) — WO-57 status.
    "latest_otlp_record",
    # Issue #1364 (Tier-1 2026-05-15): /api/fallbacks model/provider
    # transition aggregator. Replaces a JSONL walker that opened up to 100
    # transcript files per request — multi-second on a busy workspace.
    "query_model_fallbacks",
    # Issue #1364 (MOAT Tier-1): /api/skills fidelity counts. Replaces a
    # 7d × N-session JSONL scan (re-walks every transcript on every
    # /api/skills render). Returns Read-tool calls so the route can
    # bucket per-skill body-fetch + linked-file-read counts via the
    # in-memory skill-paths map.
    "query_recent_read_tool_calls",
    # Issue #1364 (MOAT Tier-1): /api/plugins per-plugin invocation
    # counts. Replaces a 60-file × all-lines JSONL walk on every
    # Plugins-tab render. Returns one row per tool-call so the route can
    # bucket per-plugin counts via substring matching.
    "query_tool_call_invocations",
    # Issue #1707 — forward-progress signal. Tokens-per-state-delta per
    # session, computed off the events table. Powers /api/forward-progress
    # + the Brain-tab Progress badge.
    "query_forward_progress",
    # Weekly Insights Digest (feat/insights-v1): one allowlisted entry-point
    # for the 10 hand-authored canned-query templates in clawmetry/insights.py.
    # SQL goes through clawmetry/dives_sql_safety.validate_sql() inside the
    # method — SELECT/WITH only, no DDL/DML, no file/HTTP/attach functions.
    "raw_select_safe",
    # Persistent user-authored dashboard panels. Definitions and mutations
    # stay behind the daemon writer lock; panel SQL is validated by the route.
    "query_dashboard_panels",
    "query_dashboard_panel",
    "upsert_dashboard_panel",
    "delete_dashboard_panel",
    # Bounded assistant chat persistence and read-only SQL. The SQL method
    # performs its own validation, table resolution, row cap, and timeout.
    "query_assistant_conversations",
    "query_assistant_conversation",
    "save_assistant_conversation",
    "query_assistant_sql",
    "query_assistant_session_evidence",
    "start_assistant_job",
    "read_assistant_job",
    "cancel_assistant_job",
    # Issue #1615 — decision sampling workflow. Four review-queue methods
    # exposed through the daemon proxy so /api/review/* in the dashboard
    # process can hit the writer-locked DuckDB.
    "ingest_review_sample",
    "update_review_decision",
    "query_review_queue",
    "query_review_accuracy",
    # AgentOps scorecard (routes/agentops.py, routes/sla.py): the quality
    # window the alert evaluator reads, with latency / handoff / guardrail /
    # review / ground-truth figures merged in, and the ground-truth outcome
    # a system of record posts for a session.
    "query_session_quality_window",
    "ingest_ground_truth",
    "query_ground_truth",
    # Issue #1614 — per-session outcome labels (success/failed/escalated/
    # ongoing) for the Overview tile + /api/outcomes endpoint. Inline-
    # classifies any unlabeled rows so the dashboard never paints "0%".
    "query_outcomes",
    # Quality tab (2026-08-15 rebuild). Scopes by the REAL runtime (session-id
    # prefix) and returns metadata, which carries both the true runtime label
    # and the persisted quality verdicts. Deliberately separate from
    # query_outcomes, which filters on the hardcoded agent_type column.
    "query_quality_sessions",
    # Drive-by: `make lint-daemon-allowlist` was red on main. Session replay
    # (routes/sessions.py:3010) calls this through the proxy, but the entry
    # was never added — so on daemon installs the replay tree silently came
    # back empty. Same failure mode as the query_cache_metrics drive-by below.
    "query_replay_events",
    "query_replay_page",
    "query_replay_presence",
    "reclassify_session_outcome",
    # Issue #1619 Phase 1: LLM-as-judge eval surface. Reads + the persist
    # write all go via the daemon (writer-lock owner) so the dashboard
    # process can render scores without opening DuckDB itself.
    "query_unscored_sessions",
    "query_recent_evals",
    "query_eval_summary",
    "persist_eval_score",
    # Issue #2862 (resurrected) — per-metric eval verdicts (deterministic
    # checks now, named metric engines later). Same daemon-proxy rationale
    # as the judge surface above.
    "query_eval_metrics",
    "query_sessions_missing_eval_metrics",
    "persist_eval_metric",
    # Drive-by (make lint-daemon-allowlist was red on main): both methods
    # exist on LocalStore and are already called through the proxy from
    # routes/usage.py and routes/channels.py; the allowlist entries were
    # simply never added, so those proxy calls silently returned None on
    # daemon installs.
    "query_cache_metrics",
    "query_channel_delivery_health",
    # Eval->monitor loop: per-session eval/outcome fields for the two runs in
    # /api/run-compare's quality rows. Read-only; routed through the daemon
    # proxy so the dashboard process never opens the writer-locked DuckDB.
    "query_session_quality",
    # Evals drill-down (feat/evals-simplify): one-shot per-session eval detail
    # for the Recently Scored row-click drawer. Read-only through the daemon
    # so the dashboard never opens the writer-locked DuckDB itself.
    "query_session_eval_detail",
    "health",
    # Issue #876 — NemoClaw guardrail enforcement events + metrics.
    # Routed through the daemon proxy so /api/nemoclaw/events and
    # /api/nemoclaw/metrics never open DuckDB writable in the dashboard
    # process (same pattern as query_approvals above).
    "query_guardrail_events",
    "ingest_guardrail_event",
    "query_nemoclaw_metrics",
    # Issue #2200 — tamper-evident hash chain verifier. `clawmetry
    # verify-integrity` calls this through the daemon proxy when a daemon
    # is running (the daemon holds DuckDB's process-level writer lock so
    # the CLI cannot open the file directly, even read-only). Without
    # this entry the proxy returns None and the CLI crashed on
    # `result["status"]`. Read-only walk over the events table.
    "verify_integrity",
    # Issue #2196 item #5 — per-event resolved-error triage. Writes need the
    # daemon's writer connection; the read returns a {event_id: {...}} map
    # used by /api/error-triage/resolved + future "exclude resolved from
    # error counts" filtering.
    "mark_error_resolved",
    "unmark_error_resolved",
    "query_resolved_errors",
    # Issue #883: external API tracing. Read-only; the daemon owns the writer
    # connection so the proxy is required for multi-process installs.
    "query_external_calls",
    # Agent Inventory tab: owner/notes labels per runtime. query_ is a read,
    # set_ is a read-then-write under the daemon's _write_lock (same pattern as
    # ingest_approval above). Without these the inventory owner read/write
    # returns None and the proxy 400s (memory feedback_cli_methods_need_daemon_allowlist).
    "query_agent_meta",
    "set_agent_meta",
    # Node settings. Retention is the one that matters: the daemon prunes to
    # this value, so the dashboard has to write it through the daemon rather
    # than into a store the daemon never reads.
    "get_node_setting",
    "set_node_setting",
    "archive_configure",
    "archive_begin_setup",
    "archive_pause",
    "archive_status",
    "list_node_settings",
    "query_guard_checks",
    "set_guard_check",
    # Agent identity: one principal per AGENT (node + runtime + agent_id),
    # derived from sessions and overlaid with the agent_meta labels above.
    # Read-only; the daemon owns the writer, and ownership writes reuse
    # set_agent_meta (already allowlisted) keyed by principal id.
    "query_agent_principals",
    # Issue #2860: session full-text search. Read-only; routed through the
    # daemon proxy so the dashboard process never opens DuckDB writable.
    "query_search",
    # #2988 (Query Spine P2): materialized rollup reads. The daemon writes
    # the rollup tables at ingest; these are the read methods backing the
    # q/1 "models" / "runtimes" / "rollup_sessions" contract shapes.
    "query_rollup_model_daily",
    "query_rollup_runtime_daily",
    "query_rollup_sessions",
    # Issue #999 DIVES-6: log Dives query telemetry via the daemon's writer
    # connection so the dashboard process can fire-and-forget without opening
    # DuckDB writable itself.
    "ingest_dive_run",
    # Efficiency grade + measured savings (feat/efficiency-grade): trailing-
    # window per-(runtime, model) aggregate over rollup_model_daily, read by
    # routes/usage.py:/api/efficiency through the daemon proxy (read-only;
    # the daemon owns the writer lock).
    "query_efficiency_rollup",
    # Spend flow (feat/spend-flow): the cached event-content walk behind
    # GET /api/spend-flow (input categories -> runtime -> output categories).
    # Read-only; computed + TTL-cached inside the daemon (writer-lock owner).
    "query_spend_flow",
    # Issue #2861 -- version-aware health regression. Read-only join of
    # sessions + heartbeats; routed through the daemon proxy so the
    # dashboard process never opens DuckDB writable.
    "query_version_health",
    # Issue #3302 — security threat events. ingest_ is a write (called from
    # /api/security/threats after each scan); query_ is read-only (serves
    # /api/security-threats on the Health tab). Both routed through the daemon
    # proxy so the dashboard process never opens DuckDB writable.
    "ingest_security_event",
    "query_security_events",
    # Severity rollup for the Security tab's tiles — counted in SQL so the
    # numbers survive the list cap.
    "count_security_events",
    # Undo for findings that should not have been recorded (engine-prefixed
    # ids, so one engine's output can be removed without touching another's).
    # A write, so it must go through the daemon like every other write.
    "delete_security_events_by_id_prefix",
    # Undo for an unwanted ingest (e.g. a numbat at-rest scan backfilling the
    # live activity feed). Write under the daemon's _write_lock, so it must
    # go through the proxy like every other write.
    "delete_events_by_type",
    # Issue #3306 — audit log read path. ingest_ is called from operator
    # actions; query_ serves /api/audit-log. Both routed through the daemon
    # proxy so the dashboard process never opens DuckDB writable.
    "ingest_audit_log_entry",
    "query_audit_log",
    # Issue #3438 — smart model routing savings attribution. Read-only
    # aggregation of auto_downgraded events; routed through the daemon
    # proxy so the dashboard process never opens DuckDB writable.
    "query_routing_savings",
    # Issue #3443 — authority-violation counts per session. Also adds
    # query_authority_violations which was missing (causing /api/authority-violations
    # to silently fall back to direct DuckDB open on multi-process installs).
    "query_authority_violations",
    "query_session_authority_counts",
    # Issue #1713 — Agent Resources (AR) framework data layer. Routed through
    # the daemon proxy so the dashboard process never grabs the DuckDB writer lock.
    "persist_ar_rule",
    "delete_ar_rule",
    "log_ar_history",
    "list_ar_rules",
    "query_ar_history",
    # Issue #3696 — OpenClaw backup/snapshot lifecycle observability.
    "query_backups",
    # Agent CLI Phase 1 (docs/CLI.md): `clawmetry usage --by team`
    # reads the per-team rollup through the daemon proxy. Every other method
    # the agent CLI calls was already allowlisted; guards-in-same-PR rule.
    "query_usage_by_team",
    # Project attribution + per-project budgets (REQ-OBS-PRJ-001,
    # routes/projects.py). Writes validate inside the store, so the
    # proxy never carries an unchecked assignment or budget.
    "query_project_usage",
    "add_project_assignment",
    "query_project_assignments",
    "upsert_project_budget",
    "delete_project_budget",
    "query_project_budgets",
    "project_budget_status",
    "query_project_budget_alerts",
    # Guard baselines (learned normal per cohort). The daemon writes them on
    # every detector tick and a dashboard read needs the same proxy, because
    # the daemon holds the DuckDB writer lock
    # (memory: feedback_cli_methods_need_daemon_allowlist).
    "record_guard_observation",
    "query_guard_baseline",
    "record_action_fingerprints",
    "query_action_fingerprints",
    "query_subagent_parents",
    "prune_guard_baseline",
    # Session phase (clawmetry/adapters/phase.py). The daemon stamps a
    # transition on every ingest pass and the dashboard reads it back to say
    # how long a session has been waiting; both sides need the proxy because
    # the daemon holds the writer lock
    # (memory: feedback_cli_methods_need_daemon_allowlist).
    "record_session_phase",
    "query_session_phases",
    # Git outcomes (REQ-OBS-CEA-022). The daemon writes a repository scan and
    # the dashboard reads the joined answer; both cross the process boundary
    # because the daemon holds the DuckDB writer lock. An unlisted method here
    # 400s and the surface silently reports nothing, which is exactly the
    # failure mode this feature exists to stop
    # (memory: feedback_cli_methods_need_daemon_allowlist).
    "ingest_git_scan",
    "query_git_repos",
    "query_git_outcomes",
    # Harness Engineering tab (routes/bench.py): per-runtime sub-agent
    # fan-out stats. Unlisted -> the proxy 400s, the fast path returns
    # None, and the bench silently shows every harness as unseen.
    "query_subagent_stats_by_runtime",
    # Behaviour Signals (WO-58, clawmetry/behaviour_signals.py). The daemon
    # writes turns + matches on its tick; the Signals tab, the alert rule
    # and the snapshot read grouped counts back through the same proxy
    # because the daemon holds the writer lock. Unlisted -> 400 -> the tab
    # shows "no daemon" instead of numbers.
    "record_signal_turns",
    "query_signal_grouped",
    "query_signal_coverage",
    "query_signal_sessions",
    "query_signal_rate_window",
    # Signal shifts + briefs (WO-62, clawmetry/signal_shifts.py, briefs.py).
    # Issues are written by the daemon tick and transitioned by the operator
    # from the Signals tab; briefs are edited from the tab and run by the
    # daemon scheduler. Same proxy for the same reason as above.
    "query_signal_shift_inputs",
    "query_signal_shift_breakdown",
    "upsert_signal_issue",
    "get_signal_issue",
    "query_signal_issues",
    "set_signal_issue_status",
    "list_briefs",
    "get_brief",
    "upsert_brief",
    "delete_brief",
    "mark_brief_run",
    "dives_table_columns",
    # Non-determinism (replay agreement) + silent-failure delivery latch.
    # Read by routes/guard.py and the sessions-shape enrichment below.
    "query_session_replay_stats",
    "query_incident_alerts",
    # ── Agent self-diagnostics (WO-59) ───────────────────────────────────
    # The MCP ``report_to_operator`` tool runs in the agent's own process
    # and writes through the daemon (which owns the writer lock); the
    # dashboard's /api/self-reports and the MCP read tools read the same
    # way. An unlisted method here is a silent 400 -> "no reports".
    "ingest_self_report",
    "query_self_reports",
    "query_self_report_counts",
    "query_self_report_honesty",
    "query_guard_incidents",
    "query_incidents",
    "query_investigation",
    "query_activity",
    "query_error_groups",
    "query_session_catalog",
    "acknowledge_incident",
    # Agent supply chain inventory (#5947), read by /api/guard/inventory.
    "query_agent_inventory",
    "query_node_activity",
    "query_node_activity_live",
    "set_node_activity_preferences",
    "review_node_activity_event",
    "query_session_denials",
    "find_session_by_cwd",
    # Issue #5680 — onboarding ingest-status strip. Polled every 2 s by
    # GET /api/onboarding/ingest-status; must go through the daemon proxy so
    # the dashboard process never opens the writer-locked DuckDB directly.
    "query_ingest_status",
})


@bp_local_query.route("/__local_query__/<method>", methods=["POST"])
def http_local_method(method: str):
    """Dispatch a single LocalStore method call. POST body is
    ``{"kwargs": {...}}``; response is ``{"result": <jsonable>}`` on
    success, ``{"error": "..."}`` with a 4xx/5xx status on failure.
    """
    if method not in _DAEMON_METHODS:
        return jsonify({
            "error": f"method not allowed: {method!r}",
            "allowed": sorted(_DAEMON_METHODS),
        }), 400
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "body must be an object"}), 400
    kwargs = body.get("kwargs", {})
    if not isinstance(kwargs, dict):
        return jsonify({"error": "kwargs must be an object"}), 400
    operation = kwargs.get("operation")
    if method == "robotics_query" and not isinstance(operation, str):
        return jsonify({"error": "operation must be a string"}), 400
    # Every detailed-trace operation is token-gated by its ``trace_`` prefix
    # rather than by name. Naming them individually made this a second list to
    # keep in step with the private package's own ``OPERATIONS``, and a read
    # added there but not here was served without the daemon's private token.
    # A prefix fails closed: a new trace operation is gated the day it exists.
    if method in {"query_quality_review", "query_node_activity", "query_node_activity_live", "set_node_activity_preferences", "review_node_activity_event",
                  "query_asimov_runs", "query_asimov_events", "query_physical_ai_runs", "query_physical_ai_events",
                  # Custom run writes: the ingest routes own authentication
                  # and the entitlement gate, so this RPC must not be a way
                  # around them from the dashboard port.
                  "custom_run_start", "custom_run_append", "custom_run_end", "custom_run_get"} or (
            method == "robotics_query" and (operation.startswith("trace_")
                or operation in {"guard_ack", "set_observation_only", "control_plane"})):
        # This Blueprint also exists on the dashboard. Its internal RPC route
        # must not bypass route authentication or local-origin/CSRF checks. Only
        # the actual daemon owns this private token; the dashboard has none.
        import hmac
        from clawmetry.local_server import get_token
        token = get_token()
        provided = request.headers.get("Authorization", "")
        if not token or not hmac.compare_digest(provided.encode("utf-8"), ("Bearer " + token).encode("utf-8")):
            return jsonify({"error": "unauthorized"}), 401
    try:
        store = _store()
        fn = getattr(store, method)
        result = fn(**kwargs)
        return jsonify({"result": result})
    except TypeError as e:
        # Most likely a kwargs-mismatch (caller passed an unsupported arg).
        return jsonify({"error": f"call failed: {str(e)[:200]}"}), 400
    except Exception as e:
        return jsonify({"error": str(e)[:300]}), 500


# ── Cross-process helper used by routes/* fast-paths ───────────────────────

# Cache the discovery so we don't read+stat the JSON file on every request.
# Invalidated when the call fails (daemon restarted → new port + token).
_DAEMON_CACHE: dict = {"disc": None, "ts": 0.0}
_DAEMON_CACHE_TTL_SECS = 30.0


def _cached_discovery():
    """Discovery file lookup with a 30s in-memory cache. The dashboard
    serves dozens of requests per page-load; reading + json-parsing the
    file every time is wasted work."""
    import time as _t
    now = _t.monotonic()
    if _DAEMON_CACHE["disc"] and (now - _DAEMON_CACHE["ts"]) < _DAEMON_CACHE_TTL_SECS:
        return _DAEMON_CACHE["disc"]
    disc = _read_discovery()
    _DAEMON_CACHE["disc"] = disc
    _DAEMON_CACHE["ts"] = now
    return disc


def _invalidate_daemon_cache():
    _DAEMON_CACHE["disc"] = None
    _DAEMON_CACHE["ts"] = 0.0


class _ProxyUnavailable:
    """Sentinel for "the daemon proxy could not answer".

    Distinct from ``None``, which is what a *successful* call to any void
    method (every ``ingest_*`` writer, ``mark_*``, ``log_*``) returns, and
    from ``{}`` / ``[]``, which are successful empty reads. Callers that
    treated those as failure re-ran the call against a direct store — the
    source of both the duplicate 400s in sync.log and ``_ls_write``
    reporting a successful write as failed.
    """

    __slots__ = ()

    def __repr__(self):  # pragma: no cover - debugging aid
        return "<PROXY_UNAVAILABLE>"

    def __bool__(self):
        return False


PROXY_UNAVAILABLE = _ProxyUnavailable()


# ── "Could the local store be read?" — one fact, one name (#5534) ─────────
#
# ``local_store_via_daemon`` flattens :data:`PROXY_UNAVAILABLE` to ``None``
# so its ~490 callers can fall through to a direct open. That flattening is
# right for control flow and wrong for the ANSWER: a handler that gets
# ``None`` from every path emits ``{"models": []}`` / "no sessions have a
# transcript yet" — a positive claim about the user's own work — when the
# truth is "I could not reach the store". A spinner says wait, an error says
# something is wrong; an empty state says YOU HAVE NO DATA, and when that is
# false it is indistinguishable from data loss to the person reading it.
#
# The Cost and Efficiency Analytics blueprint already names the field that
# carries the distinction: ``store_available``. Rather than convert 493 call
# sites (the reason this sat unfixed), record the fact ONCE, here, on the
# request, and let ``dashboard.py``'s ``after_request`` stamp it onto every
# JSON object that did not answer the question itself. New fast paths are
# then correct by default — there is no helper to remember to use.
#
# Deliberately narrow, so the flag means what it says:
#   * only a round trip we actually ATTEMPTED and lost counts (timeout,
#     stale port, or a daemon that refused the shape). No daemon at all, or
#     being the daemon, is not unreachability — the direct open is the
#     supported path there and it works;
#   * a successful direct-open fallback CLEARS it, because the store demonstrably
#     was readable from this process (dev boots, tests, a just-exited daemon).
_STORE_UNREACHABLE_ATTR = "_cm_store_unreachable"


def _request_g():
    """Flask ``g`` when there is a request to scope to, else ``None``.

    Outside a request there is no response to annotate and no natural
    lifetime for the flag, so the trackers below no-op rather than leak
    state across a worker thread's next job.
    """
    try:
        from flask import g, has_request_context
        if has_request_context():
            return g
    except Exception:
        pass
    return None


def note_store_unreachable() -> None:
    """Record that a read against the local store found it unreadable."""
    g = _request_g()
    if g is not None:
        setattr(g, _STORE_UNREACHABLE_ATTR, True)


def note_store_read_ok() -> None:
    """Record that a read against the local store succeeded after all.

    Call this from a fast path whose direct-open fallback answered: the
    proxy hop may have failed, but the data reached the handler, so the
    response is not the false-empty this flag exists to prevent.
    """
    g = _request_g()
    if g is not None:
        setattr(g, _STORE_UNREACHABLE_ATTR, False)


def store_available() -> bool:
    """False when a read in THIS request could not reach the local store.

    The one name for the distinction between an EMPTY result and an
    UNREADABLE one. Defaults to True: silence means nothing failed.
    """
    g = _request_g()
    if g is None:
        return True
    return not getattr(g, _STORE_UNREACHABLE_ATTR, False)


# ── Page-load fan-out collapse for the heavy event scans ──────────────────
#
# The Cost tab's roll-ups (token split, per-plugin, per-model, per-skill,
# runtime summary) live behind SEPARATE endpoints that the browser fires
# concurrently, and each one independently asks the daemon for the newest
# 20k-50k events. Ten such scans per page load, every one marshalled as JSON
# across the RPC, is what saturates the daemon's single DuckDB connection
# until sibling reads exceed ``_PROXY_TIMEOUTS`` and their handlers return
# ``None`` — which the tabs render as a confident EMPTY ("no sessions have a
# transcript yet" over a store holding thousands).
#
# The daemon's own ``_READ_CACHE`` cannot fix this: it spares the SQL, not
# the per-call marshalling, and the dashboard still pays a round trip each
# time. So memoise HERE, and single-flight it — concurrent callers asking
# for the same scan share one in-flight RPC instead of queueing N of them.
#
# Deliberately narrow: only shapes named in ``_RPC_MEMO_METHODS`` are
# eligible, so this can never serve a stale answer to a shape that did not
# opt in. TTL matches the store's own ``CLAWMETRY_AGG_CACHE_TTL`` contract
# (a roll-up may lag by seconds; a wrong number is worse than a late one).
import threading as _threading

_RPC_MEMO_METHODS = frozenset({"query_events_slim"})
try:
    _RPC_MEMO_TTL = float(_os.environ.get("CLAWMETRY_RPC_MEMO_TTL", "10") or "0")
except ValueError:
    _RPC_MEMO_TTL = 10.0
_RPC_MEMO_MAX = 8
_RPC_MEMO: dict = {}
_RPC_MEMO_LOCK = _threading.Lock()
_RPC_INFLIGHT: dict = {}


def _rpc_memo_key(method_name: str, kwargs: dict):
    return (method_name, tuple(sorted((k, repr(v)) for k, v in kwargs.items())))


def invalidate_rpc_memo() -> None:
    """Drop every memoised scan. For tests and for callers that just wrote."""
    with _RPC_MEMO_LOCK:
        _RPC_MEMO.clear()


def _rpc_memoized(method_name: str, kwargs: dict, compute):
    """Serve ``compute()`` from the bounded per-shape memo, single-flighted."""
    if _RPC_MEMO_TTL <= 0 or method_name not in _RPC_MEMO_METHODS:
        return compute()
    key = _rpc_memo_key(method_name, kwargs)
    with _RPC_MEMO_LOCK:
        hit = _RPC_MEMO.get(key)
        if hit is not None and (time.monotonic() - hit[0]) < _RPC_MEMO_TTL:
            return hit[1]
        flight = _RPC_INFLIGHT.get(key)
        if flight is None:
            flight = _threading.Lock()
            if len(_RPC_INFLIGHT) < _RPC_MEMO_MAX:
                _RPC_INFLIGHT[key] = flight
    # One caller runs the RPC; the rest block here and then read the memo the
    # leader just filled, rather than firing duplicate 8 MB round trips.
    with flight:
        with _RPC_MEMO_LOCK:
            hit = _RPC_MEMO.get(key)
            if hit is not None and (time.monotonic() - hit[0]) < _RPC_MEMO_TTL:
                return hit[1]
        result = compute()
        # Never memoise the unavailable sentinel: the daemon being down for
        # one call must not blind the next one for the whole TTL.
        if result is not PROXY_UNAVAILABLE:
            with _RPC_MEMO_LOCK:
                if len(_RPC_MEMO) >= _RPC_MEMO_MAX:
                    oldest = min(_RPC_MEMO, key=lambda k: _RPC_MEMO[k][0])
                    _RPC_MEMO.pop(oldest, None)
                _RPC_MEMO[key] = (time.monotonic(), result)
        return result


def local_store_via_daemon(method_name: str, **kwargs):
    """Cross-process LocalStore call.

    Routes a ``LocalStore.<method_name>(**kwargs)`` invocation through the
    sync daemon's ``local_server`` HTTP endpoint, which holds the DuckDB
    writer lock. Use this from any ``_try_local_store_*`` fast-path in
    ``routes/*`` so the helpers fire under the standard install (daemon +
    dashboard as separate processes) instead of silently failing the
    direct-open with an ``IOException: Could not set lock``.

    Returns the call's return value on success.

    Returns ``None`` when the daemon is unreachable / the method isn't
    allowlisted / anything else fails — the caller is expected to fall
    through to the legacy direct-open path (``get_store()`` works fine in
    single-process boots, e.g. tests + dev mode).
    """
    result = local_store_call_via_daemon(method_name, **kwargs)
    return None if result is PROXY_UNAVAILABLE else result


def local_store_call_via_daemon(method_name: str, **kwargs):
    """Same call as :func:`local_store_via_daemon`, but returns the
    :data:`PROXY_UNAVAILABLE` sentinel — not ``None`` — when the daemon
    could not be reached, the method is not allowlisted, or the call
    errored. Use this whenever ``None`` / ``{}`` / ``[]`` is a legitimate
    result and you need to know whether to fall back to a direct store.
    """
    return _rpc_memoized(
        method_name, kwargs,
        lambda: _local_store_call_via_daemon_uncached(method_name, **kwargs),
    )


def _local_store_call_via_daemon_uncached(method_name: str, **kwargs):
    """The real round trip. Split out so :func:`_rpc_memoized` can wrap it."""
    # Loop-break: when local_server is hosted in THIS process (the daemon)
    # the proxy hop is pointless — talk to the LocalStore directly.
    try:
        from clawmetry import local_server as _ls_srv
        if _ls_srv.is_running():
            return PROXY_UNAVAILABLE
    except ImportError:
        pass
    disc = _cached_discovery()
    if not disc:
        return PROXY_UNAVAILABLE
    import urllib.request
    import urllib.error
    payload = _json.dumps({"kwargs": kwargs}).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{disc['port']}/__local_query__/{method_name}",
        data=payload,
        headers={
            "Authorization": f"Bearer {disc['token']}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        body = _urlopen_retry(req)
    except (urllib.error.URLError, OSError, ValueError):
        # Stale port / daemon restarted / network gremlin (after retrying
        # timeouts) — drop the cache so the next call re-reads discovery.
        # This is the timeout that used to render as a confident empty tab
        # (#5534): we asked the process that owns the store and lost.
        _invalidate_daemon_cache()
        note_store_unreachable()
        return PROXY_UNAVAILABLE
    if "error" in body:
        log.warning(
            "local_query: daemon refused %s(): %s",
            method_name, str(body.get("error"))[:200],
        )
        # A daemon on an older build that has never heard of this shape is
        # just as unreadable to the handler as a timeout — and reproduced
        # the same false zeros on Cost (#5534).
        note_store_unreachable()
        return PROXY_UNAVAILABLE
    return body.get("result")


# ── Public hook for the future WS relay (#960 phase B) ─────────────────────

def relay_dispatch(shape: str, args: dict) -> dict:
    """Same-process entry point the WS relay client will call when it
    receives a `{type:"query"}` frame from the cloud. Importing this from
    the relay module keeps the SQL/coercion logic in one place."""
    if shape not in _SHAPES:
        return {"error": f"unknown shape: {shape!r}"}
    args = _coerce_args(shape, args or {})
    return _dispatch(shape, args)
