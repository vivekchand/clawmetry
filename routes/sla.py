"""
routes/sla.py — SLA policy CRUD, compliance status, and breach firing.

bp_sla:
  GET/POST /api/sla/policies       — list or create SLA policies
  DELETE   /api/sla/policies/<id>  — remove a policy
  GET      /api/sla/status         — per-policy compliance (green/red/unknown)

``fire_breached_policies`` is called from the dashboard's monitor loop, so a
red policy notifies someone instead of only turning red on a screen nobody is
looking at (the AgentOps scorecard called that "flying blind", 2026-09-11).
"""

import math
import time
import uuid

from flask import Blueprint, jsonify, request

bp_sla = Blueprint("sla", __name__)

_VALID_METRICS = ("p95_completion_sec", "error_rate_pct", "cost_per_session_usd")

# Plain words for the breach notification.
_METRIC_LABELS = {
    "p95_completion_sec":   ("p95 completion time", "s"),
    "error_rate_pct":       ("tool error rate", "%"),
    "cost_per_session_usd": ("cost per session", "USD"),
}


def _parse_positive_float(val):
    if isinstance(val, bool) or val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f) or f <= 0:
        return None
    return f


def _parse_nonneg_float(val):
    if isinstance(val, bool) or val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f) or f < 0:
        return None
    return f


def _parse_window_sec(val, default=3600):
    if val is None:
        return default
    if isinstance(val, bool):
        return None
    if isinstance(val, int):
        n = val
    elif isinstance(val, float):
        if not math.isfinite(val) or not val.is_integer():
            return None
        n = int(val)
    elif isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        try:
            n = int(s)
        except ValueError:
            return None
    else:
        return None
    if n <= 0 or n > (1 << 63) - 1:
        return None
    return max(60, n)


def _parse_enabled(val):
    if isinstance(val, bool):
        return 1 if val else 0
    if isinstance(val, int) and val in (0, 1):
        return val
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return 1
        if low in ("0", "false", "no", "off"):
            return 0
    return None


def _window_minutes(window_sec):
    if isinstance(window_sec, bool) or window_sec is None:
        secs = 3600
    else:
        try:
            f = float(window_sec)
            secs = int(f) if math.isfinite(f) and f > 0 else 3600
        except (TypeError, ValueError):
            secs = 3600
    return max(1, secs // 60)


def _runtime_key(runtime):
    if runtime is None:
        return None
    s = str(runtime).strip().lower()
    return s or None


def _ensure_sla_table(db):
    """Create sla_policies in the fleet SQLite if it doesn't exist yet."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS sla_policies (
            id         TEXT PRIMARY KEY,
            name       TEXT NOT NULL,
            metric     TEXT NOT NULL,
            threshold  REAL NOT NULL,
            window_sec INTEGER NOT NULL DEFAULT 3600,
            agent_id   TEXT,
            enabled    INTEGER NOT NULL DEFAULT 1,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )
    """)


@bp_sla.route("/api/sla/policies", methods=["GET", "POST"])
def api_sla_policies():
    """List or create SLA policies."""
    import dashboard as _d
    if request.method == "POST":
        data = request.get_json(silent=True)
        if data is None:
            data = {}
        elif not isinstance(data, dict):
            return jsonify({"error": "request body must be a JSON object"}), 400
        metric = data.get("metric", "")
        if not isinstance(metric, str) or metric not in _VALID_METRICS:
            return jsonify({"error": f"metric must be one of: {', '.join(_VALID_METRICS)}"}), 400
        threshold = _parse_positive_float(data.get("threshold"))
        if threshold is None:
            return jsonify({"error": "threshold must be a positive number"}), 400
        window_sec = _parse_window_sec(data.get("window_sec"))
        if window_sec is None:
            return jsonify({"error": "window_sec must be a positive integer"}), 400
        raw_enabled = data.get("enabled")
        enabled = 1 if raw_enabled is None else _parse_enabled(raw_enabled)
        if enabled is None:
            return jsonify({"error": "enabled must be a boolean"}), 400
        raw_name = data.get("name")
        if raw_name is not None and not isinstance(raw_name, str):
            return jsonify({"error": "name must be a string"}), 400
        name = (raw_name.strip() if isinstance(raw_name, str) else "") or metric
        raw_agent = data.get("agent_id")
        if raw_agent is not None and not isinstance(raw_agent, str):
            return jsonify({"error": "agent_id must be a string"}), 400
        agent_id = (raw_agent.strip() or None) if isinstance(raw_agent, str) else None
        policy_id = str(uuid.uuid4())[:8]
        now = time.time()
        with _d._fleet_db_lock:
            db = _d._fleet_db()
            try:
                _ensure_sla_table(db)
                db.execute(
                    "INSERT INTO sla_policies"
                    " (id, name, metric, threshold, window_sec, agent_id, enabled, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        policy_id,
                        name,
                        metric,
                        threshold,
                        window_sec,
                        agent_id,
                        enabled,
                        now,
                        now,
                    ),
                )
                db.commit()
            finally:
                db.close()
        return jsonify({"ok": True, "id": policy_id}), 201
    with _d._fleet_db_lock:
        db = _d._fleet_db()
        try:
            _ensure_sla_table(db)
            rows = db.execute(
                "SELECT id, name, metric, threshold, window_sec, agent_id, enabled,"
                " created_at, updated_at FROM sla_policies ORDER BY created_at ASC"
            ).fetchall()
        finally:
            db.close()
    return jsonify({"policies": [dict(r) for r in rows]})


@bp_sla.route("/api/sla/policies/<policy_id>", methods=["DELETE"])
def api_sla_policy_delete(policy_id):
    """Delete an SLA policy by id."""
    import dashboard as _d
    with _d._fleet_db_lock:
        db = _d._fleet_db()
        try:
            _ensure_sla_table(db)
            if not db.execute("SELECT 1 FROM sla_policies WHERE id = ?", (policy_id,)).fetchone():
                return jsonify({"error": "not found"}), 404
            db.execute("DELETE FROM sla_policies WHERE id = ?", (policy_id,))
            db.commit()
        finally:
            db.close()
    return jsonify({"ok": True})


def _quality_slice(window_sec, runtime):
    """The quality window the alert evaluator reads, via the daemon proxy.

    This used to open DuckDB here and read ``store._conn``. In a normal
    install the dashboard's store handle is a proxy to the daemon, which has
    no ``_conn``, so every metric raised, was swallowed, and every policy
    reported ``unknown``. The daemon method is the one path that works in
    both a daemon-backed and a single-process install."""
    window_minutes = _window_minutes(window_sec)
    kwargs = {"window_minutes": window_minutes}
    rt = _runtime_key(runtime)
    if rt:
        kwargs["runtime"] = rt
    try:
        from routes.local_query import local_store_via_daemon
        q = local_store_via_daemon("query_session_quality_window", **kwargs)
        if isinstance(q, dict):
            return q
    except Exception:
        pass
    try:
        from clawmetry import local_store
        store = local_store.get_store(read_only=True)
        q = store.query_session_quality_window(**kwargs)
        return q if isinstance(q, dict) else None
    except Exception:
        return None


def metric_from_slice(metric, q):
    """One SLA metric off a quality slice; ``None`` when not measurable."""
    if not isinstance(q, dict):
        return None
    if metric == "p95_completion_sec":
        return _parse_nonneg_float(q.get("session_duration_p95_sec"))
    if metric == "error_rate_pct":
        v = _parse_nonneg_float(q.get("tool_error_rate"))
        return v * 100.0 if v is not None else None
    if metric == "cost_per_session_usd":
        raw_n = q.get("classified_total")
        if isinstance(raw_n, bool) or raw_n is None:
            return None
        try:
            n_f = float(raw_n)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(n_f) or n_f <= 0 or not n_f.is_integer():
            return None
        raw_spend = q.get("window_spend_usd")
        if raw_spend is None:
            spend = 0.0
        else:
            spend = _parse_nonneg_float(raw_spend)
            if spend is None:
                return None
        return spend / int(n_f)
    return None


def _compute_metric(metric, window_sec, agent_id):
    """Current value of one SLA metric; float or None when not measurable.
    ``agent_id`` scopes to a runtime (``claude_code``, ``openclaw``, ...)."""
    return metric_from_slice(metric, _quality_slice(window_sec, agent_id))


def _enabled_policies():
    import dashboard as _d
    with _d._fleet_db_lock:
        db = _d._fleet_db()
        try:
            _ensure_sla_table(db)
            policies = [dict(r) for r in db.execute(
                "SELECT id, name, metric, threshold, window_sec, agent_id"
                " FROM sla_policies WHERE enabled = 1 ORDER BY created_at ASC"
            ).fetchall()]
        finally:
            db.close()
    return policies


def sla_statuses():
    """Per-policy compliance: ``green`` / ``red`` / ``unknown``."""
    statuses = []
    slices = {}
    for p in _enabled_policies():
        window_sec = p.get("window_sec", 3600)
        agent_id = p.get("agent_id")
        key = (_window_minutes(window_sec), _runtime_key(agent_id))
        if key not in slices:
            slices[key] = _quality_slice(window_sec, agent_id)
        actual = metric_from_slice(p["metric"], slices[key])
        threshold = _parse_positive_float(p.get("threshold"))
        if actual is None or threshold is None:
            colour = "unknown"
        else:
            colour = "green" if actual <= threshold else "red"
        statuses.append({
            "id": p["id"],
            "name": p["name"],
            "metric": p["metric"],
            "threshold": threshold,
            "window_sec": window_sec,
            "agent_id": agent_id,
            "actual": round(actual, 4) if actual is not None else None,
            "colour": colour,
        })
    return statuses


def breach_message(status):
    """Plain-words notification for one red policy."""
    label, unit = _METRIC_LABELS.get(status["metric"], (status["metric"], ""))
    raw_agent = status.get("agent_id")
    agent = raw_agent.strip() if isinstance(raw_agent, str) else (str(raw_agent).strip() if raw_agent else "")
    scope = f" on {agent}" if agent else ""
    minutes = _window_minutes(status.get("window_sec"))
    return (f"SLA breached: {status['name']}{scope}. {label} is "
            f"{status['actual']:g} {unit} against a target of "
            f"{status['threshold']:g} {unit} over the last {minutes} min.")


def fire_breached_policies(fire):
    """Call ``fire(rule_id=, alert_type=, message=, channels=)`` for each red
    policy. Cooldown and delivery are the caller's (``_fire_alert``).
    Returns the number of breaches found. Never raises."""
    try:
        statuses = sla_statuses()
    except Exception:
        return 0
    n = 0
    for s in statuses:
        if s["colour"] != "red":
            continue
        n += 1
        try:
            fire(rule_id=f"sla:{s['id']}", alert_type="sla_breach",
                 message=breach_message(s), channels=["banner", "telegram"])
        except Exception:
            continue
    return n


@bp_sla.route("/api/sla/status")
def api_sla_status():
    """Return per-policy SLA compliance: green / red / unknown."""
    return jsonify({"statuses": sla_statuses()})
