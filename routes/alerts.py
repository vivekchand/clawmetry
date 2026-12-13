"""
routes/alerts.py — Budget + Alerts endpoints.

Extracted from dashboard.py as Phase 5.6 of the incremental modularisation.
Owns the 6 routes registered on ``bp_budget`` plus the 10 routes registered on
``bp_alerts``:

  bp_budget:
    GET/POST /api/budget/config         — get or update budget configuration
    GET      /api/budget/status         — current budget status with spending totals
    POST     /api/budget/auto-pause     — set absolute daily auto-pause threshold
    POST     /api/budget/pause          — manually pause the gateway
    POST     /api/budget/resume         — resume the gateway after a budget pause
    POST     /api/budget/test-telegram  — send a test Telegram notification

  bp_alerts:
    GET/POST /api/alerts/rules                     — list or create alert rules
    PUT/DEL  /api/alerts/rules/<rule_id>           — update or delete a rule
    GET      /api/alerts/history                   — alert history
    POST     /api/alerts/history/<int>/ack         — acknowledge an alert
    GET      /api/alerts/active                    — active (unacknowledged) alerts
    GET/POST /api/alerts/webhook                   — get/update outgoing webhook config
    POST     /api/alerts/webhook/test              — test payload to configured webhooks
    GET      /api/alerts/velocity                  — real-time token velocity status
    GET/POST /api/alert-channels                   — alert channel configuration (GH#204)
    POST     /api/alert-channels/test              — test alert to configured channels

Module-level helpers (``_get_budget_config``, ``_set_budget_config``,
``_get_budget_status``, ``_pause_gateway``, ``_resume_gateway``,
``_budget_paused``, ``_budget_paused_at``, ``_budget_paused_reason``,
``_fleet_db``, ``_fleet_db_lock``, ``_get_alert_rules``, ``_get_alert_history``,
``_get_active_alerts``, ``_load_alerts_webhook_config``,
``_save_alerts_webhook_config``, ``_send_webhook_alert``, ``_send_slack_alert``,
``_send_discord_alert``, ``_compute_velocity_status``) stay in ``dashboard.py``
and are reached via late ``import dashboard as _d``. Pure mechanical move —
zero behaviour change.
"""

import json
import os
import time
from pathlib import Path

from flask import Blueprint, jsonify, request
from clawmetry.config import is_local_store_read_enabled


def _audit(action, **kwargs):
    """Best-effort Enterprise audit-log producer. Never raises into the
    request path (the audit store itself never raises, but the import could)."""
    try:
        from clawmetry import audit as _a
        _a.audit_event(action, **kwargs)
    except Exception:
        pass


def _actor():
    """Best-effort actor string for a dashboard-originated state change."""
    try:
        return (request.headers.get("X-Cm-User")
                or request.remote_addr or "dashboard")
    except Exception:
        return "dashboard"

bp_budget = Blueprint('budget', __name__)

from clawmetry._gate import gate
bp_alerts = Blueprint('alerts', __name__)


# ── Local-store fast path (Phase 3 of epic #1032) ────────────────────────────
# Opt-in via CLAWMETRY_LOCAL_STORE_READ=1. Mirrors the same pattern used by
# routes/crons.py and routes/sessions.py: gate the DuckDB read on the env flag,
# return ``None`` to fall through to the legacy fleet-DB path on any error or
# empty result. Cloud-authored rules land in this DuckDB table via the
# heartbeat relay's pending_queries channel; the local evaluator picks them
# up on its next pass.


def _try_local_store_alert_rules():
    """Return alert rules from the local DuckDB.

    Returns ``None`` to defer to the legacy fleet-DB path if:
      - the ``local_store`` module isn't importable
      - the ``alert_rules`` table is empty (fresh install / no cloud sync)
      - any unexpected error happens (we'd rather degrade than 500)

    Tagged with ``_source: "local_store"`` so callers (browser, integration
    tests, the cloud relay) can tell which path served them.
    """
    # Issue #1256: route through daemon HTTP proxy. Direct get_store()
    # raises IOException on multi-process installs (DuckDB's file lock is
    # exclusive across processes; read_only=True doesn't bypass it).
    try:
        from routes.local_query import local_store_via_daemon
        rows = local_store_via_daemon("query_alert_rules", limit=500)
        if rows is None:
            # Daemon unreachable → single-process fallback (tests/dev mode).
            from clawmetry import local_store
            store = local_store.get_store(read_only=True)
            rows = store.query_alert_rules(limit=500)
    except Exception:
        return None
    # Issue #1265: an EMPTY result set is a successful local-store hit
    # (user has no alert rules configured yet). Returning None here makes
    # the handler fall through to the legacy fleet-DB path, which hangs
    # ~3 s on this user's box. Return [] tagged with the local_store
    # source instead — the dashboard JS handles an empty list cleanly.
    #
    # DuckDB keeps the rule body (alert_type / threshold_value / channel_ids
    # / runtime) inside ``condition_json``; the top level is id / name /
    # enabled / timestamps. Promote body keys the top level lacks so the
    # evaluator-provenance stamp below, the mirror repair, and the Alerts
    # tab all see ``alert_type`` where they read it. Without this every
    # DuckDB-backed rule was an "unrecognized" orphan with no evaluator,
    # even a valid daily_spend rule. ``condition_json`` stays intact.
    flat = []
    for r in rows or []:
        if isinstance(r, dict):
            body = r.get("condition_json")
            if isinstance(body, dict) and body:
                merged = dict(body)
                merged.update(r)
                r = merged
        flat.append(r)
    return {"rules": flat, "_source": "local_store"}


def _mirror_rule_to_duckdb(rule_id, *, alert_type, threshold, runtime,
                           channels, cooldown_min, enabled, name="",
                           extra=None):
    """Mirror a locally-created alert rule into the DuckDB ``alert_rules``
    table so the sync daemon's evaluator can actually see it.

    The dashboard's POST writes the fleet SQLite DB; the daemon's
    ``_evaluate_alerts_local`` reads DuckDB via ``query_alert_rules``. Before
    this, nothing bridged the two — ``ingest_alert_rule`` was only ever called
    from the cloud pending-action path — so a rule created from the Alerts tab
    on a no-cloud node was never evaluated by anything.

    ``condition_json`` keeps the CLOUD vocabulary (alert_type /
    threshold_value / runtime), which is what ``clawmetry.alert_evaluator``
    parses via its ``_LEGACY_ALERT_TYPE_MAP``.

    Best-effort: the daemon may be down (dashboard-only boot) and the rule
    still has to save. Returns True when the mirror landed.
    """
    payload = {
        "id": str(rule_id),
        "name": name or alert_type,
        "enabled": bool(enabled),
        "condition_json": {
            "alert_type":      alert_type,
            "threshold_value": threshold,
            "runtime":         runtime,
            "channel_ids":     list(channels or []),
            "cooldown_min":    cooldown_min,
        },
    }
    # Type-specific fields (a signal_rate_above rule's signal / window /
    # min_turns) live only in the mirror. On create the caller passes them;
    # on a re-mirror (toggle, edit, repair) they come from the existing row.
    if alert_type == "signal_rate_above":
        carried = extra if isinstance(extra, dict) else {}
        if not carried.get("signal"):
            prev = _duckdb_rule_condition(rule_id)
            carried = {k: prev.get(k) for k in _SIGNAL_RULE_EXTRA_KEYS
                       if prev.get(k) is not None}
        for k in _SIGNAL_RULE_EXTRA_KEYS:
            if carried.get(k) is not None:
                payload["condition_json"][k] = carried[k]
    elif alert_type in _AGENTOPS_TYPES:
        carried = extra if isinstance(extra, dict) else None
        if carried is None:
            prev = _duckdb_rule_condition(rule_id) or {}
            carried = {k: prev.get(k) for k in _AGENTOPS_RULE_EXTRA_KEYS
                       if prev.get(k) is not None}
        for k in _AGENTOPS_RULE_EXTRA_KEYS:
            if carried.get(k) is not None:
                payload["condition_json"][k] = carried[k]
    if not _write_via_store("ingest_alert_rule", rule=payload):
        return False
    # Read back before claiming success. ``ingest_alert_rule`` returns None,
    # and ``local_store_via_daemon`` also returns None when the proxy call
    # FAILED — the two are indistinguishable at the call site, so a bare
    # "no exception" check reports a mirror that never happened. That matters
    # most on exactly the install this bridges: a daemon running an older
    # wheel does not allowlist the method, the call 400s, and the operator
    # would be told their rule is armed on an evaluator that cannot see it.
    return _rule_in_duckdb(rule_id)


def _duckdb_rule_ids():
    """Ids currently in the DuckDB alert_rules table, or None if unreadable."""
    try:
        from routes.local_query import local_store_via_daemon
        rows = local_store_via_daemon("query_alert_rules", limit=500)
        if rows is None:
            from clawmetry import local_server as _ls_srv
            if not _ls_srv.is_running():
                return None
            from clawmetry import local_store as _ls_mod
            rows = _ls_mod.get_store().query_alert_rules(limit=500)
        return {str(r.get("id")) for r in (rows or [])}
    except Exception:
        return None


def _duckdb_rule_condition(rule_id):
    """The DuckDB mirror's ``condition_json`` for ``rule_id``, or ``{}``.

    The fleet SQLite row has no column for rule-type-specific fields (the
    behaviour signal a ``signal_rate_above`` rule watches, its window, its
    minimum sample), so a re-mirror from that row would drop them. Reading
    the current mirror lets a PUT carry them across."""
    try:
        from routes.local_query import local_store_via_daemon
        rows = local_store_via_daemon("query_alert_rules", limit=500)
        if rows is None:
            from clawmetry import local_server as _ls_srv
            if not _ls_srv.is_running():
                return {}
            from clawmetry import local_store as _ls_mod
            rows = _ls_mod.get_store().query_alert_rules(limit=500)
        for r in (rows or []):
            if str(r.get("id")) != str(rule_id):
                continue
            cond = r.get("condition_json")
            if isinstance(cond, str):
                cond = json.loads(cond)
            return cond if isinstance(cond, dict) else {}
    except Exception:
        return {}
    return {}


#: Rule-type-specific condition fields the SQLite row cannot hold; carried
#: across re-mirrors from the existing DuckDB row.
_SIGNAL_RULE_EXTRA_KEYS = ("signal", "window_minutes", "min_turns")


def _rule_in_duckdb(rule_id):
    """True when ``rule_id`` is present in the DuckDB alert_rules table."""
    ids = _duckdb_rule_ids()
    return bool(ids) and str(rule_id) in ids


# Rules whose mirror we've already reconciled this process. Bounds the repair
# below to one attempt per rule per boot — it exists to close an upgrade-skew
# window, not to run on every page load forever.
_MIRROR_REPAIRED = set()


def _repair_missing_mirrors(rules):
    """Re-mirror evaluator-owned rules that never reached DuckDB.

    The dashboard and daemon ship in one wheel but restart independently, so
    there is a window where a NEW dashboard writes a rule that an OLD daemon
    cannot accept (its method allowlist predates the bridge). Without repair
    that rule stays stranded after the daemon upgrades: the create path is
    long over, and nothing else would ever mirror it — the same permanently
    inert rule this whole change exists to eliminate, just arriving by a
    different route.

    One DuckDB read, and only when an evaluator-owned rule exists at all.
    Idempotent upsert, at most one attempt per rule per process.
    """
    candidates = [
        r for r in rules
        if (r.get("alert_type") or "") in _EVALUATOR_ONLY
        and str(r.get("id")) not in _MIRROR_REPAIRED
    ]
    if not candidates:
        return
    present = _duckdb_rule_ids()
    if present is None:
        return  # store unreadable; try again next boot rather than guess
    for r in candidates:
        rid = str(r.get("id"))
        _MIRROR_REPAIRED.add(rid)
        if rid in present:
            continue
        try:
            _chans = json.loads(r.get("channels") or "[]")
        except (TypeError, ValueError):
            _chans = []
        _mirror_rule_to_duckdb(
            rid, alert_type=r.get("alert_type"),
            threshold=(r.get("threshold_value")
                       if r.get("threshold_value") is not None
                       else r.get("threshold")),
            runtime=r.get("runtime") or "all", channels=_chans,
            cooldown_min=r.get("cooldown_min"),
            enabled=bool(r.get("enabled")), name=r.get("name") or "",
        )


def _write_via_store(method, **kwargs):
    """Run a LocalStore write, through the daemon proxy where one exists.

    Returns False rather than raising. Only touches the store directly when
    ``local_server`` is hosted in THIS process — i.e. we are the daemon and
    already hold the writer lock. Opening a writer from the dashboard process
    while the daemon holds the lock is the documented brick-lock hazard, and
    where DuckDB allows it the write lands somewhere the daemon never reads,
    which is worse than not writing at all.
    """
    try:
        from routes.local_query import local_store_via_daemon
        local_store_via_daemon(method, **kwargs)
        return True
    except Exception:
        pass
    try:
        from clawmetry import local_server as _ls_srv
        if not _ls_srv.is_running():
            return False
        from clawmetry import local_store as _ls_mod
        getattr(_ls_mod.get_store(), method)(**kwargs)
        return True
    except Exception:
        return False


def _unmirror_rule_from_duckdb(rule_id):
    """Drop a mirrored rule from DuckDB. Best-effort, never raises.

    Unlike the create path this does not verify: a rule that was never
    mirrored (older daemon, or a type the local loop owns) is simply absent,
    and reporting that as a failed delete would be noise.
    """
    return _write_via_store("delete_alert_rule", rule_id=str(rule_id))


# ── Cloud alert_type -> local evaluator routing ────────────────────────────
#
# The Alerts tab speaks the cloud vocabulary (``alert_type``); a self-hosted
# node has two evaluators, and every type must be routed to one of them or
# rejected. Silently storing an unroutable type is what produced the zombie
# rules fixed on 2026-08-15 (see the block comment in ``api_alert_rules``).
#
# _CLOUD_TO_LOCAL: has a real ``rtype`` branch in dashboard.py's
# ``_budget_monitor_loop``. Keep this in lockstep with the ``rtype ==``
# branches there — a key here with no branch there is a zombie rule.
_CLOUD_TO_LOCAL = {
    "daily_spend":    "threshold",
    "cost_daily":     "threshold",      # legacy alias, pre-0.12.711 clients
    "session_cost":   "session_cost",
    "token_velocity": "token_spike",
    "node_offline":   "agent_down",
    "agent_offline":  "agent_down",     # legacy alias, pre-0.12.711 clients
}

# _EVALUATOR_ONLY: no in-process branch, but ``clawmetry.alert_evaluator``
# genuinely implements these over the DuckDB event/quality slices. Rules of
# these types are mirrored into DuckDB on write so the daemon evaluates them.
_EVALUATOR_ONLY = frozenset({
    "error_rate",
    "eval_score_below",
    "outcome_failure_rate",
    # Harness Engineering "Watch $/done": cost per finished job for a
    # runtime crossed a dollar threshold (clawmetry/alert_evaluator.py
    # _eval_dollars_per_done, quality-window fed).
    "dollars_per_done_above",
    # Behaviour Signals (WO-58): a named signal's rate (frustration,
    # refusals, ...) over a window crossed a threshold with a minimum sample
    # (clawmetry/alert_evaluator.py _eval_signal_rate_above, fed by the
    # daemon's signal_turns / signal_matches tables).
    "signal_rate_above",
})

# AgentOps scorecard rules (latency SLOs and rates you can alert on) are all
# evaluator-only: clawmetry.alert_evaluator reads them off the quality slice.
# The table lives with the evaluator so the two lists cannot drift.
try:
    from clawmetry.alert_evaluator import AGENTOPS_RULES as _AGENTOPS_RULES
except Exception:  # pragma: no cover - the evaluator ships in the same wheel
    _AGENTOPS_RULES = {}
_AGENTOPS_TYPES = frozenset(_AGENTOPS_RULES)
_AGENTOPS_RATE_TYPES = frozenset(
    t for t, spec in _AGENTOPS_RULES.items() if spec.get("rate"))
_AGENTOPS_RULE_EXTRA_KEYS = ("window_minutes", "min_sessions", "tool_name")
_EVALUATOR_ONLY = _EVALUATOR_ONLY | _AGENTOPS_TYPES

# Local ``type`` values with a real ``rtype ==`` branch in dashboard.py's
# ``_budget_monitor_loop``. Anything stored outside this set is evaluated by
# the daemon (if mirrored) or by nobody. Note the deliberate absence of
# "anomaly": it has no branch and never had one — it was the silent
# dumping ground for unmapped cloud types.
_LOCAL_EVALUABLE_TYPES = frozenset({
    "threshold",
    "spike",
    "token_spike",
    "agent_down",
    "session_cost",
    "unproductive_burn",
})

# Types the UI can offer but nothing can evaluate on a self-hosted node yet.
# Surfaced (not hidden) so the tab can render an honest "cloud only" state
# instead of a green toggle that never fires. ``cron_failure`` maps to
# alert_evaluator's ``count_over_threshold`` TODO stub, which under-fires by
# design — that is a no-op, not an evaluator.
UNSUPPORTED_ALERT_TYPES = frozenset({
    "cron_failure",
    "session_duration",
    "subagent_depth",
})


# ── Always-on monitors ─────────────────────────────────────────────────────
#
# Founder-reported 2026-08-15, looking at two red banners above an Alerts tab
# with every rule switched off: "how did it alert when all of the alerts are
# disabled?? are those default alerts??"
#
# Fair question, and the tab gave no answer. These monitors are hardcoded in
# ``dashboard.py``'s ``_budget_monitor_loop`` and in ingest handlers. They
# call ``_fire_alert`` directly — no rule lookup, no enabled check — so they
# fire regardless of what the Alerts tab shows, and the tab listed none of
# them. An alert the operator cannot find, explain, or silence is not
# governance; it is noise with a red background.
#
# Surfaced via /api/alerts/builtins. ``alert_type`` values must match the
# ``_fire_alert(alert_type=...)`` call sites — tests/test_builtin_monitors.py
# greps for drift.
BUILTIN_MONITORS = [
    {
        # Guard detector incidents delivered to a human (clawmetry/
        # incident_alerts.py). Free on every plan for in-app + Telegram, the
        # same pair the budget monitor has always used; Slack/Discord/webhook
        # ride the alert_webhooks entitlement. The daemon fires it, so this
        # row is what lets the Alerts tab explain a banner nobody configured.
        "alert_type": "agent_attention",
        "label": "Agent needs attention",
        "watches": "Stuck, rate limited, crashed, or waiting on you (Guard detectors)",
        "source": "daemon",
    },
    {
        "alert_type": "heartbeat_silent",
        "label": "Agent went quiet",
        "watches": "No heartbeat for 1.5x the expected interval",
        "source": "dashboard",
    },
    {
        "alert_type": "agent_down",
        "label": "Telemetry feed stopped",
        "watches": "No OTLP data received for the agent-down window",
        "source": "dashboard",
    },
    {
        "alert_type": "anomaly",
        "label": "Cost spike",
        "watches": "Today's spend above 2x the 7-day average",
        "source": "dashboard",
    },
    {
        "alert_type": "token_velocity",
        "label": "Token burst",
        "watches": "Sustained tokens/min above the built-in ceiling",
        "source": "dashboard",
    },
    {
        "alert_type": "agent_error_rate",
        "label": "Errors climbing",
        "watches": "A runtime's error rate over its recent baseline",
        "source": "dashboard",
    },
    {
        "alert_type": "error_spike",
        "label": "Error spike",
        "watches": "A burst of errors in a short window",
        "source": "dashboard",
    },
    {
        "alert_type": "security_threat",
        "label": "Threat signature matched",
        "watches": "Built-in signatures matching recent agent activity",
        "source": "security-scan",
    },
    {
        "alert_type": "numbat_finding",
        "label": "Security tool finding",
        "watches": "A critical or high finding from a connected scanner",
        "source": "numbat-ingest",
    },
    {
        "alert_type": "security",
        "label": "Security posture changed",
        "watches": "A drop in the node's security posture score",
        "source": "dashboard",
    },
    {
        "alert_type": "threshold",
        "label": "Budget threshold",
        "watches": "Daily spend crossing the budget you configured",
        "source": "dashboard",
    },
]


def _builtin_monitor_view(m, _d):
    """One monitor as the Alerts tab renders it: the STATIC catalog entry
    plus the LIVE delivery answer from the same resolver ``_fire_alert``
    uses. ``channels`` is what will actually deliver; the hardcoded catalog
    value is deliberately not exposed (founder 2026-08-17: it advertised
    Telegram on nodes that never configured it)."""
    view = {k: v for k, v in m.items() if k != "channels"}
    try:
        r = _d._resolve_builtin_delivery(m["alert_type"])
    except Exception:
        r = {"enabled": True, "channels": ["banner"], "mode": "auto"}
    view["enabled"] = r["enabled"]
    view["channels"] = r["channels"]
    view["channels_mode"] = r["mode"]
    return view


@bp_alerts.route("/api/alerts/builtins")
def api_alerts_builtins():
    """The always-on monitors that fire without an alert rule.

    Read by the Alerts tab so the operator can see WHY a banner appeared
    when every rule on the page is switched off. No ``@gate``: knowing what
    is watching you is not a paid feature.

    ``channels`` on each monitor is the live delivery list (in-app plus any
    channel this node can actually deliver to right now, minus anything
    the operator unpinned); ``channels_available`` is the picker menu.
    """
    import dashboard as _d
    monitors = [_builtin_monitor_view(m, _d) for m in BUILTIN_MONITORS]
    try:
        available = _d._builtin_channels_available()
    except Exception:
        available = [{"id": "banner", "label": "In-app", "configured": True}]
    return jsonify({"monitors": monitors,
                    "count": len(monitors),
                    "channels_available": available})


@bp_alerts.route("/api/alerts/builtins/<alert_type>", methods=["PATCH"])
def api_alerts_builtin_update(alert_type):
    """Mute/unmute a built-in monitor or pin its channels.

    Body: ``{"enabled": bool}`` and/or ``{"channels": [...] | "auto"}``.
    In-app is always kept; to silence a monitor set ``enabled: false``.
    Local prefs, no ``@gate`` — silencing noise on your own node is not
    a paid feature.
    """
    import dashboard as _d
    known = {m["alert_type"]: m for m in BUILTIN_MONITORS}
    if alert_type not in known:
        return jsonify({"error": "unknown built-in monitor",
                        "alert_type": alert_type}), 404
    data = request.get_json(silent=True) or {}
    enabled = data.get("enabled")
    channels = data.get("channels", None)
    if channels is not None and channels != "auto" and not isinstance(channels, list):
        return jsonify({"error": "channels must be a list or \"auto\""}), 400
    if enabled is None and channels is None:
        return jsonify({"error": "nothing to update"}), 400
    try:
        _d._save_builtin_monitor_pref(alert_type, enabled=enabled, channels=channels)
    except Exception as e:
        return jsonify({"error": f"could not save: {e}"}), 500
    return jsonify({"ok": True,
                    "monitor": _builtin_monitor_view(known[alert_type], _d)})


# ── Default alert-rule seed list (issue #1707) ─────────────────────────────
#
# Templates the dashboard offers as one-click seed rules on the Alerts
# tab. Each entry mirrors the POST /api/alerts/rules body, plus a
# ``pro_only`` gate the UI uses to render the upsell. The cloud
# dashboard hits ``/api/alerts/defaults`` on first paint for Pro users
# and installs any missing rules via the standard POST path.

DEFAULT_ALERT_RULES = [
    # Silent failure -> human. The rule form of the always-on
    # ``agent_attention`` built-in monitor above. On a Free install the
    # built-in monitor already delivers (banner + Telegram) with no rule at
    # all, because custom alert RULES are a paid feature
    # (entitlements.PRO_ONLY_FEATURES: custom_alerts); this seed exists so a
    # licensed node can scope it per runtime, change the window, or add a
    # webhook. Not pro_only: the template is free to read and the daemon's
    # entitlement check decides whether rules evaluate.
    {
        "id":           "agent_attention_default",
        "type":         "agent_attention",
        "threshold":    1,
        "window_minutes": 30,
        "min_severity": "warning",
        "channels":     ["banner", "telegram"],
        "cooldown_min": 30,
        "enabled":      True,
        "pro_only":     False,
        "label":        "Agent needs attention",
        "description": (
            "Fires when a Guard detector finds an agent that is stuck, "
            "rate limited by its provider, crashed and restarted, or waiting "
            "on a person. In-app banner and Telegram are free; this rule "
            "lets you scope it per runtime or add a webhook."
        ),
    },
    {
        "id":           "unproductive_burn_default",
        "type":         "unproductive_burn",
        "threshold":    50_000,
        "channels":     ["banner", "telegram"],
        "cooldown_min": 15,
        "enabled":      True,
        "pro_only":     True,
        "label":        "Unproductive burn > 50k tok / 10min",
        "description": (
            "Fires when any session burns 50,000+ tokens with zero new "
            "tools, files, or error types in the last 10 minutes. "
            "Catches genuine spinning, not just busy productive burn."
        ),
    },
    # #3305 (authority tracking): fires when the proxy detects a tool
    # declaration outside the operator's allowed_tools list. Off by default
    # because allowed_tools is empty (= no restriction) until explicitly
    # configured. Pro-only because it requires the enforcement proxy.
    {
        "id":           "authority_violation_default",
        "type":         "authority_violation",
        "event_type":   "authority_violation",
        "window_hours": 24,
        "threshold":    1,
        "channels":     ["banner"],
        "cooldown_min": 60,
        "enabled":      False,
        "pro_only":     True,
        "label":        "Agent exceeded declared authority",
        "description": (
            "Fires when the proxy detects a tool declaration not in the "
            "session's allowed_tools list. Configure allowed_tools in "
            "proxy.json to activate. Observe-only: requests are never blocked."
        ),
    },
    # numbat integration (Perplexity agent-EDR): the sync daemon tails
    # ~/.numbat/*.ndjson and ingests findings as events rows with
    # event_type "numbat_finding" (clawmetry/numbat_ingest.py), so this
    # standard count-over-threshold rule lights up with zero new alert
    # machinery — the loop_detected precedent. Off by default: it only
    # matters once the user installs numbat, and numbat publishes no
    # false-positive rates yet. OSS (no proxy or Pro adapter required).
    {
        "id":           "numbat_finding_default",
        "type":         "numbat_finding",
        "event_type":   "numbat_finding",
        "window_hours": 24,
        "threshold":    1,
        "channels":     ["banner", "telegram"],
        "cooldown_min": 60,
        "enabled":      False,
        "pro_only":     False,
        "label":        "numbat security finding",
        "description": (
            "Fires when Perplexity's numbat agent-security tool reports a "
            "finding (secret exfiltration, permission bypass, persistence, "
            "…) on this node. Install numbat and point it at ClawMetry to "
            "activate — see docs/NUMBAT.md."
        ),
    },
    # G3 of #1708 (Wolfgang burnout): the proxy now emits a structured
    # BUDGET_EXCEEDED abort signal when the daily cap is hit. This seed
    # rule surfaces those aborts in the alerts UI as an opt-in template
    # so a user who configured a budget sees a one-click way to be
    # notified when their agent actually got halted. NOT default-enabled
    # because most users don't run the proxy yet.
    {
        "id":           "agent_halted_budget_default",
        "type":         "budget_abort",
        "event_type":   "budget_blocked",
        "window_hours": 24,
        "threshold":    1,
        "channels":     ["banner", "telegram"],
        "cooldown_min": 60,
        "enabled":      False,
        "pro_only":     True,
        "label":        "Agent halted by budget",
        "description": (
            "Fires when the Pro proxy emits at least one BUDGET_EXCEEDED "
            "abort in the last 24 hours. Use this to confirm the daily "
            "cap actually stopped a runaway agent, not just logged a "
            "warning."
        ),
    },
]


@bp_alerts.route("/api/alerts/defaults")
def api_alerts_defaults():
    """Default seed-rule templates (issue #1707).

    Surfaced in the Alerts tab so the dashboard can offer one-click
    install. Pro-only rules carry ``pro_only: true`` so the UI can
    render the Cloud Pro upsell instead of the install button for free
    users.
    """
    return jsonify({"rules": DEFAULT_ALERT_RULES})


# ── PR #1410 comms envelope (issue #1419) ─────────────────────────────────
# Before PR #1410, the alert evaluator only saw ``daily_spent`` from the
# OTLP metrics buffer — installs without ``[otel]`` had ``daily_spent=0``
# forever, so "alert when spend > $X" rules never fired on real spend.
# Now the evaluator falls back to DuckDB-aggregated events (cost_source=
# "duckdb"). We piggyback three signals on the /api/alerts/rules GET
# response so the dashboard can surface the silent fix as a visible win:
#   - show_alerts_comms_banner: one-time "your rules will fire now" notice
#   - show_cloud_pro_cta:       upsell when on the DuckDB path (lower fidelity)
#   - per-rule last_fired_at:   "Last fired: 5m ago" pill or "Not yet fired"
_RULE_AGE_THRESHOLD_SECS = 86400  # 24h


def _enrich_rules_with_comms(rules):
    """Decorate ``rules`` with ``last_fired_at`` and compute comms flags.

    Returns ``(rules_with_last_fired, comms_dict)``. Never raises — bad
    state degrades to empty comms (no banner, no CTA) so the legacy alerts
    list keeps rendering.
    """
    import dashboard as _d
    enriched = list(rules or [])
    # Fan the alert_history table into a {rule_id: max(fired_at)} map. One
    # query, then dict.get — keeps the per-rule path O(1).
    last_fired = {}
    try:
        for hist in _d._get_alert_history(limit=500) or []:
            rid = hist.get("rule_id")
            ts = hist.get("fired_at")
            if rid and ts and ts > last_fired.get(rid, 0):
                last_fired[rid] = ts
    except Exception:
        last_fired = {}
    for r in enriched:
        rid = r.get("id")
        if rid and rid in last_fired:
            r["last_fired_at"] = last_fired[rid]
        # Don't inject ``last_fired_at: None`` when the rule has never
        # fired — keeps the legacy response shape byte-stable for callers
        # that do strict-equality asserts (see test_alert_rules_local_store).
        #
        # Evaluator provenance (founder 2026-08-15): which process, if any,
        # actually evaluates this rule. The UI renders "never triggered" for
        # a rule with no evaluator identically to one that is armed and
        # simply hasn't tripped — indistinguishable, and one of them is a
        # lie. Only stamp when we can tell; absent key = legacy/unknown, so
        # the byte-stable-shape guarantee above still holds for old rows.
        _at = (r.get("alert_type") or "").strip()
        _lt = (r.get("type") or "").strip()
        if _at in UNSUPPORTED_ALERT_TYPES:
            r["evaluator"] = "none"
        elif _at in _EVALUATOR_ONLY:
            r["evaluator"] = "daemon"
        elif _lt in _LOCAL_EVALUABLE_TYPES:
            r["evaluator"] = "dashboard"
        elif _lt == "anomaly" and not _at:
            # Pre-0.12.711 zombie: created before the alert_type column and
            # before the mapping fix, so nothing can evaluate it and nothing
            # can reconstruct what it meant. Surfaced, not hidden.
            r["evaluator"] = "none"
            r["needs_recreate"] = True

    # Comms flags. All three predicates need to be True for the banner:
    # 1+ rules configured, 0 historical fires across all of them, oldest
    # rule is >24h old (so we're not nagging a user who just configured
    # alerts five minutes ago).
    now = time.time()
    has_rules = len(enriched) > 0
    has_any_fire = len(last_fired) > 0
    oldest_rule_age = 0.0
    for r in enriched:
        created = r.get("created_at") or 0
        try:
            age = now - float(created)
        except (TypeError, ValueError):
            age = 0.0
        if age > oldest_rule_age:
            oldest_rule_age = age
    is_stale_rule_cohort = (
        has_rules and not has_any_fire and oldest_rule_age > _RULE_AGE_THRESHOLD_SECS
    )

    # cost_source comes from /api/budget/status (set in dashboard.py:799).
    # "duckdb" = no OTLP installed — the cohort PR #1410 unbroke and the
    # right audience for the Cloud-Pro telemetry upsell.
    cost_source = "unknown"
    try:
        cost_source = str(_d._get_budget_status().get("cost_source") or "unknown")
    except Exception:
        pass

    is_pro = False
    try:
        is_pro = bool(_d._is_pro_user())
    except Exception:
        is_pro = False

    show_cloud_pro_cta = (
        is_stale_rule_cohort and cost_source == "duckdb" and not is_pro
    )

    return enriched, {
        "show_alerts_comms_banner": is_stale_rule_cohort,
        "show_cloud_pro_cta": show_cloud_pro_cta,
        "cost_source": cost_source,
    }


# ── Budget API Routes ───────────────────────────────────────────────────


@bp_budget.route("/api/budget/config", methods=["GET", "POST"])
@gate("budget_limits")
def api_budget_config():
    """Get or update budget configuration."""
    import dashboard as _d
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        allowed = [
            "daily_limit",
            "weekly_limit",
            "monthly_limit",
            "auto_pause_enabled",
            "auto_pause_threshold_pct",
            "auto_pause_threshold_usd",
            "auto_pause_action",
            "warning_threshold_pct",
            "telegram_bot_token",
            "telegram_chat_id",
            # Issue #555 Phase 1 — hard budget cap fields.
            "daily_cap_usd",
            "monthly_cap_usd",
            "session_cap_usd",
        ]
        updates = {k: v for k, v in data.items() if k in allowed}
        if not updates:
            return jsonify({"error": "No valid fields provided"}), 400
        # Issue #1169: refuse to enable auto-pause for non-Pro users.
        # We accept the rest of the payload so the user can still tune
        # warning thresholds + limits, but strip the gated toggle and
        # tell the UI to render the upsell. Free users keep the warning
        # banner; only the hard kill switch is gated.
        # Capture the prior values of the fields being changed so the audit
        # entry carries old -> new for each budget knob.
        try:
            _old_cfg = dict(_d._get_budget_config() or {})
        except Exception:
            _old_cfg = {}
        _changed = {k: {"old": _old_cfg.get(k), "new": v}
                    for k, v in updates.items()}
        if updates.get("auto_pause_enabled") and not _d._auto_pause_allowed():
            updates["auto_pause_enabled"] = False
            _changed["auto_pause_enabled"] = {"old": _old_cfg.get("auto_pause_enabled"),
                                              "new": False}
            _d._set_budget_config(updates)
            _audit("budget.config", actor=_actor(), target="budget",
                   result="updated", source="dashboard",
                   metadata={"changed": _changed, "auto_pause_pro_required": True})
            return jsonify({
                "ok": True,
                "auto_pause_pro_required": True,
                "message": (
                    "Auto-pause is a Cloud Pro feature. Start a 7-day "
                    "free trial at https://app.clawmetry.com/upgrade"
                ),
            })
        _d._set_budget_config(updates)
        _audit("budget.config", actor=_actor(), target="budget",
               result="updated", source="dashboard",
               metadata={"changed": _changed})
        return jsonify({"ok": True})
    cfg = _d._get_budget_config()
    try:
        cfg = dict(cfg)
        cfg["auto_pause_pro_enabled"] = bool(_d._auto_pause_allowed())
    except Exception:
        pass
    return jsonify(cfg)


@bp_budget.route("/api/budget/status")
@gate("budget_limits")
def api_budget_status():
    """Get current budget status with spending totals."""
    import dashboard as _d
    return jsonify(_d._get_budget_status())


@bp_budget.route("/api/budget/auto-pause", methods=["POST"])
@gate("budget_limits")
def api_budget_auto_pause():
    """Set absolute daily auto-pause/alert threshold."""
    import dashboard as _d
    data = request.get_json(silent=True) or {}
    threshold = data.get("threshold_usd")
    action = str(data.get("action", "pause")).strip().lower()
    if action not in ("pause", "alert"):
        return jsonify({"ok": False, "error": "action must be 'pause' or 'alert'"}), 400
    try:
        threshold_val = float(threshold)
    except Exception:
        return jsonify({"ok": False, "error": "threshold_usd must be a number"}), 400
    if threshold_val < 0:
        return jsonify({"ok": False, "error": "threshold_usd must be >= 0"}), 400
    _d._set_budget_config(
        {"auto_pause_threshold_usd": threshold_val, "auto_pause_action": action}
    )
    _audit("budget.auto_pause", actor=_actor(), target="budget",
           result="updated", source="dashboard",
           metadata={"threshold_usd": threshold_val, "action": action})
    return jsonify({"ok": True, "threshold_usd": threshold_val, "action": action})


@bp_budget.route("/api/budget/pause", methods=["POST"])
@gate("budget_limits")
def api_budget_pause():
    """Manually pause the gateway."""
    import dashboard as _d
    _d._budget_paused = True
    _d._budget_paused_at = time.time()
    _d._budget_paused_reason = "Manually paused from dashboard"
    _d._pause_gateway()
    _audit("gateway.pause", actor=_actor(), target="gateway",
           result="paused", source="dashboard",
           metadata={"reason": "Manually paused from dashboard"})
    return jsonify({"ok": True, "paused": True})


@bp_budget.route("/api/budget/resume", methods=["POST"])
@gate("budget_limits")
def api_budget_resume():
    """Resume the gateway after budget pause."""
    import dashboard as _d
    _d._resume_gateway()
    _audit("gateway.resume", actor=_actor(), target="gateway",
           result="resumed", source="dashboard")
    return jsonify({"ok": True, "paused": False})


# ── Hard budget cap endpoints (issue #555 Phase 1) ─────────────────────
# Distinct from ``/pause`` / ``/resume`` above (which the dashboard's
# Telegram banner button already uses) so the cap-banner POST target is
# unambiguous and Phase 2 can swap the body for gateway-RPC without
# touching the existing manual-pause flow.


@bp_budget.route("/api/budget/pause-gateway", methods=["POST"])
@gate("budget_limits")
def api_budget_pause_gateway():
    """Set the daemon-level paused flag for the cap-reached banner.

    Phase 1: only persists the paused state so the banner renders.
    Phase 2 will wire the actual gateway-RPC stop.
    """
    import dashboard as _d
    data = request.get_json(silent=True) or {}
    reason = str(data.get("reason") or "Budget cap reached, gateway paused.")
    _d._budget_paused = True
    _d._budget_paused_at = time.time()
    _d._budget_paused_reason = reason
    _audit("gateway.pause", actor=_actor(), target="gateway",
           result="paused", source="dashboard", metadata={"reason": reason})
    return jsonify({"ok": True, "paused": True, "reason": reason})


@bp_budget.route("/api/budget/resume-gateway", methods=["POST"])
@gate("budget_limits")
def api_budget_resume_gateway():
    """Clear the daemon-level paused flag and reach into the gateway-stop
    fallback in case the user's tap is recovering from an auto-pause.
    """
    import dashboard as _d
    _d._resume_gateway()
    _audit("gateway.resume", actor=_actor(), target="gateway",
           result="resumed", source="dashboard")
    return jsonify({"ok": True, "paused": False})


# ── Emergency stop (issue #3439) ──────────────────────────────────────────
# Global halt: writes a flag file that proxy.py reads on every request.
# File-based (matching the HITL pause pattern) so the proxy and Flask
# processes share state without IPC even across restarts.

_ESTOP_FLAG = Path.home() / ".clawmetry" / "hitl" / "emergency_stop"


@bp_budget.route("/api/emergency-stop/status", methods=["GET"])
def api_emergency_stop_status():
    """Return whether the global emergency stop is currently active."""
    active = _ESTOP_FLAG.exists()
    activated_at = None
    if active:
        try:
            activated_at = json.loads(_ESTOP_FLAG.read_text()).get("activated_at")
        except Exception:  # noqa: BLE001 — missing/corrupt flag: report active, no ts
            pass
    return jsonify({"active": active, "activated_at": activated_at})


@bp_budget.route("/api/emergency-stop", methods=["POST"])
def api_emergency_stop():
    """Activate global emergency stop — all proxy requests return 503 immediately."""
    _ESTOP_FLAG.parent.mkdir(parents=True, exist_ok=True)
    meta = {"activated_at": time.time(), "actor": _actor()}
    _ESTOP_FLAG.write_text(json.dumps(meta))
    _audit("emergency_stop.activate", actor=_actor(), target="all_sessions",
           result="stopped", source="dashboard")
    return jsonify({"ok": True, "active": True, "activated_at": meta["activated_at"]})


@bp_budget.route("/api/emergency-stop/clear", methods=["POST"])
def api_emergency_stop_clear():
    """Deactivate emergency stop — proxy resumes forwarding requests."""
    try:
        _ESTOP_FLAG.unlink(missing_ok=True)
    except OSError:
        pass
    _audit("emergency_stop.clear", actor=_actor(), target="all_sessions",
           result="cleared", source="dashboard")
    return jsonify({"ok": True, "active": False})


@bp_budget.route("/api/budget/is-over-cap")
@gate("budget_limits")
def api_budget_is_over_cap():
    """Reflect ``_is_over_cap(scope)`` so the dashboard banner can decide
    whether to render without recomputing the cap math in JS."""
    import dashboard as _d
    scope = (request.args.get("scope") or "daily").strip().lower()
    tripped, info = _d._is_over_cap(scope)
    out = {"over_cap": bool(tripped)}
    out.update(info)
    return jsonify(out)


# ── Per-agent budget overrides (issue #951) ────────────────────────────


@bp_budget.route("/api/budget", methods=["GET"])
@gate("budget_limits")
def api_budget_root():
    """Unified GET — global config + per-agent overrides map.

    Issue #951: the existing ``/api/budget/config`` keeps its shape so old
    clients don't break; this new collapsed endpoint is convenient for the
    Budget Settings page which renders both panels in one render.
    """
    import dashboard as _d
    cfg = _d._get_budget_config()
    overrides_list = _d._list_agent_budgets()
    overrides = {
        row.get("agent_id"): {
            "daily_limit_usd": row.get("daily_limit_usd"),
            "monthly_limit_usd": row.get("monthly_limit_usd"),
            "updated_at": row.get("updated_at"),
        }
        for row in overrides_list
        if row.get("agent_id")
    }
    # Issue #1168: per-agent LIMITS are OSS table-stakes, but Telegram
    # dispatch on per-agent thresholds is Cloud-Pro only. Surface the
    # gate so the UI can show an upsell row instead of pretending alerts
    # will fire when they will not.
    try:
        pro_dispatch_enabled = bool(_d._is_pro_user())
    except Exception:
        pro_dispatch_enabled = False
    return jsonify({
        "config": cfg,
        "agents": overrides,
        "pro_dispatch_enabled": pro_dispatch_enabled,
    })


@bp_budget.route("/api/agents/<agent_id>/budget", methods=["GET"])
@gate("budget_limits")
def api_agent_budget_get(agent_id):
    """Return one agent's effective budget + current MTD/daily spend.

    Always returns 200 with a populated payload — when the agent has no
    override row we still report the global limits with
    ``daily_limit_source`` / ``monthly_limit_source`` of ``global``
    (or ``none`` when no global is set either)."""
    import dashboard as _d
    return jsonify(_d._get_agent_budget_status(agent_id))


@bp_budget.route("/api/agents/<agent_id>/budget", methods=["PUT"])
@gate("budget_limits")
def api_agent_budget_put(agent_id):
    """Upsert a per-agent budget override row.

    Body: ``{"daily_limit_usd": 5.0, "monthly_limit_usd": 100.0}``
    (``daily_usd`` / ``monthly_usd`` are accepted as the same fields).
    A field set to null falls back to global on that side; a field the
    body does not name keeps its stored value. The body must name at least one of them: a body with no budget
    field used to be accepted and stored as "no limit on either side",
    which silently removed an existing budget. Non-numeric, non-finite and
    conflicting inputs are rejected."""
    import math
    import dashboard as _d
    if not agent_id:
        return jsonify({"ok": False, "error": "agent_id required"}), 400
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"ok": False, "error": "body must be a JSON object"}), 400

    def _pick(name, alias):
        """The value sent for one side, under either spelling."""
        if name in data and alias in data and data[name] != data[alias]:
            return None, f"{name} and {alias} disagree; send one"
        return data.get(name, data.get(alias)), None

    names = ("daily_limit_usd", "daily_usd", "monthly_limit_usd", "monthly_usd")
    if not any(key in data for key in names):
        return jsonify({
            "ok": False,
            "error": "no budget field in the body; nothing was changed",
            "fields": ["daily_limit_usd", "monthly_limit_usd"],
        }), 400
    raw_daily, err = _pick("daily_limit_usd", "daily_usd")
    if err:
        return jsonify({"ok": False, "error": err}), 400
    raw_monthly, err = _pick("monthly_limit_usd", "monthly_usd")
    if err:
        return jsonify({"ok": False, "error": err}), 400

    def _norm(v, name):
        if v is None or v == "":
            return None, None
        if isinstance(v, bool):
            return None, f"{name} must be a number"
        try:
            f = float(v)
        except (TypeError, ValueError, OverflowError):
            return None, f"{name} must be a number"
        if not math.isfinite(f):
            return None, f"{name} must be a finite number"
        if f < 0:
            return None, f"{name} must be >= 0"
        return f, None

    daily, err = _norm(raw_daily, "daily_limit_usd")
    if err:
        return jsonify({"ok": False, "error": err}), 400
    monthly, err = _norm(raw_monthly, "monthly_limit_usd")
    if err:
        return jsonify({"ok": False, "error": err}), 400
    # A side the body does not name keeps what is stored. The store's
    # upsert writes both columns, so passing None for an unnamed side used
    # to clear it: {"daily_usd": 7} removed an existing monthly limit.
    existing = _d._get_agent_budget(agent_id) or {}
    if not any(k in data for k in ("daily_limit_usd", "daily_usd")):
        daily = existing.get("daily_limit_usd")
    if not any(k in data for k in ("monthly_limit_usd", "monthly_usd")):
        monthly = existing.get("monthly_limit_usd")
    ok = _d._set_agent_budget(
        agent_id, daily_limit_usd=daily, monthly_limit_usd=monthly
    )
    if not ok:
        return jsonify({"ok": False, "error": "local store unavailable"}), 500
    _audit("budget.agent_set", actor=_actor(), target=agent_id,
           result="updated", source="dashboard",
           metadata={"daily_limit_usd": daily, "monthly_limit_usd": monthly})
    return jsonify({"ok": True, "budget": _d._get_agent_budget_status(agent_id)})


@bp_budget.route("/api/agents/<agent_id>/budget", methods=["DELETE"])
@gate("budget_limits")
def api_agent_budget_delete(agent_id):
    """Remove the per-agent override row — agent falls back to global."""
    import dashboard as _d
    if not agent_id:
        return jsonify({"ok": False, "error": "agent_id required"}), 400
    deleted = _d._delete_agent_budget(agent_id)
    _audit("budget.agent_delete", actor=_actor(), target=agent_id,
           result="deleted", source="dashboard",
           metadata={"deleted": int(deleted)})
    return jsonify({"ok": True, "deleted": int(deleted)})


@bp_budget.route("/api/budget/test-telegram", methods=["POST"])
@gate("budget_limits")
def api_budget_test_telegram():
    """Send a test Telegram notification using saved config."""
    import dashboard as _d
    cfg = _d._get_budget_config()
    token = str(cfg.get("telegram_bot_token", "")).strip()
    chat_id = str(cfg.get("telegram_chat_id", "")).strip()
    if not token or not chat_id:
        return jsonify(
            {"ok": False, "error": "Set Telegram bot token and chat ID first"}
        ), 400
    try:
        import urllib.request

        url = f"https://api.telegram.org/bot{token}/sendMessage"
        payload = json.dumps(
            {
                "chat_id": chat_id,
                "text": "\u2705 *ClawMetry Budget Alerts* - Test notification successful!",
                "parse_mode": "Markdown",
            }
        ).encode()
        req = urllib.request.Request(
            url, data=payload, headers={"Content-Type": "application/json"}
        )
        urllib.request.urlopen(req, timeout=10)  # nosec B310 - api.telegram.org https literal
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


# ── Alerts API Routes ───────────────────────────────────────────────────


@bp_alerts.route("/api/alerts/rules", methods=["GET", "POST"])
@gate("custom_alerts")
def api_alert_rules():
    """List or create alert rules."""
    import dashboard as _d
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        rtype = data.get("type", "")
        threshold = data.get("threshold", 0)
        channels = data.get("channels", ["banner"])
        cooldown = data.get("cooldown_min", 30)
        enabled = data.get("enabled", True)
        # Per-runtime scope (founder 2026-08-03): rules are runtime-scoped by
        # default — the Alerts tab sends the active runtime filter — and
        # "all" is the explicit node-wide opt-in. Unknown runtime ids are
        # rejected rather than silently widened to node-wide.
        runtime = str(data.get("runtime") or "all").strip().lower()
        if runtime != "all":
            try:
                from clawmetry.entitlements import ALL_RUNTIMES
                if runtime not in ALL_RUNTIMES:
                    return jsonify({"error": f"Unknown runtime '{runtime}'"}), 400
            except ImportError:
                pass
        # Self-hosted bridge (founder 2026-07-28: "alerts should work in the
        # self-hosted setup"): the Alerts tab speaks the cloud vocabulary
        # (alert_type / threshold_value / channel_ids). A locally-entitled
        # install (self-hosted Trial/Pro key) saves those rules HERE instead
        # of at the cloud; map the fields onto the local schema.
        #
        # Founder 2026-08-15: the old map keyed on "cost_daily"/"agent_offline"
        # while the Alerts tab has always POSTed "daily_spend"/"node_offline"
        # (static/js/alerts.js EXAMPLE_RULES). Neither key matched, so BOTH
        # fell through to the ``.get(..., "anomaly")`` default — and the
        # in-process evaluator has no ``anomaly`` branch, so the rule rendered
        # green, said "never triggered", and never could. Zombie rules are
        # worse than no rules: the user believes they are covered.
        #
        # The mapping is now explicit and total. Every type the UI can send
        # lands in exactly one bucket:
        #   _CLOUD_TO_LOCAL — a real branch in dashboard.py's monitor loop
        #   _EVALUATOR_ONLY — no local branch, but clawmetry.alert_evaluator
        #                     implements it; mirrored to DuckDB below so the
        #                     daemon evaluates it for real
        #   anything else   — rejected with 422, never silently stored
        _cloud_type = (data.get("alert_type") or "").strip()
        _mirror_to_duckdb = False
        if _cloud_type and not rtype:
            rtype = _CLOUD_TO_LOCAL.get(_cloud_type, "")
            if not rtype:
                if _cloud_type in _EVALUATOR_ONLY:
                    # Parked as "anomaly" on purpose: the fleet-loop has no
                    # such branch, so it skips the row and only the daemon's
                    # alert_evaluator (DuckDB) fires it. Both write the same
                    # alert_history table and it already dedupes by rule_id
                    # inside the cooldown window, so there is no double-fire.
                    rtype = "anomaly"
                    _mirror_to_duckdb = True
                else:
                    return jsonify({
                        "error": f"Alert type '{_cloud_type}' has no evaluator "
                                 f"on a self-hosted node yet",
                        "alert_type": _cloud_type,
                        "unsupported": True,
                    }), 422
            if not threshold:
                threshold = data.get("threshold_value", 0)
            if data.get("channel_ids") and channels == ["banner"]:
                channels = list(data.get("channel_ids") or []) or ["banner"]
        if rtype not in ("threshold", "spike", "token_spike", "anomaly",
                         "agent_down", "session_cost", "unproductive_burn"):
            return jsonify({"error": "Invalid alert type"}), 400
        if not isinstance(threshold, (int, float)) or threshold <= 0:
            return jsonify({"error": "Threshold must be a positive number"}), 400
        # A behaviour-signal rule must name a preset signal; the threshold
        # is a rate (percent from the form, fraction accepted) so 100 is the
        # ceiling. Window and minimum sample are optional with evaluator
        # defaults (24h, 20 turns).
        _signal_extra = None
        if _cloud_type == "signal_rate_above":
            try:
                from clawmetry.behaviour_signals import SIGNALS as _SIG
            except Exception:
                _SIG = {}
            _sig_name = str(data.get("signal") or "").strip()
            if _sig_name not in _SIG:
                return jsonify({"error": "Unknown signal", "signal": _sig_name,
                                "allowed": sorted(_SIG)}), 400
            if threshold > 100:
                return jsonify({"error": "Threshold is a rate: 0 to 100 percent"}), 400
            _signal_extra = {"signal": _sig_name}
            for _k in ("window_minutes", "min_turns"):
                _v = data.get(_k)
                if _v is not None:
                    try:
                        _signal_extra[_k] = max(1, int(_v))
                    except (TypeError, ValueError):
                        pass
        # AgentOps rules (latency SLOs, rates) take an optional window, a
        # sample floor and, for tool latency, one tool name. Rates are a
        # percent, so 100 is the ceiling. ``_signal_extra`` carries every
        # type-specific field to the DuckDB mirror (the name predates these).
        if _cloud_type in _AGENTOPS_TYPES:
            if _cloud_type in _AGENTOPS_RATE_TYPES and threshold > 100:
                return jsonify({"error": "Threshold is a rate: 0 to 100 percent"}), 400
            _signal_extra = {}
            for _k in ("window_minutes", "min_sessions"):
                _v = data.get(_k)
                if _v is not None:
                    try:
                        _signal_extra[_k] = max(1, int(_v))
                    except (TypeError, ValueError):
                        pass
            _tool = str(data.get("tool_name") or "").strip()[:200]
            if _tool and _cloud_type == "tool_latency_p95_above":
                _signal_extra["tool_name"] = _tool
        import uuid

        rule_id = str(uuid.uuid4())[:8]
        now = time.time()
        with _d._fleet_db_lock:
            db = _d._fleet_db()
            # ``alert_type`` arrived in 0.12.711 and is added by an ALTER in
            # _fleet_db init. Don't assume it: this handler also runs against
            # DBs built by other code paths (and by tests that hand-roll the
            # schema), and a hard dependency turns a missing column into a
            # 500 on rule create. Probe, then insert what the table has.
            _cols = {row[1] for row in
                     db.execute("PRAGMA table_info(alert_rules)").fetchall()}
            _fields = ["id", "type", "threshold", "channels", "cooldown_min",
                       "enabled", "runtime"]
            _values = [rule_id, rtype, threshold, json.dumps(channels),
                       cooldown, 1 if enabled else 0, runtime]
            if "alert_type" in _cols:
                _fields.append("alert_type")
                _values.append(_cloud_type)
            _fields += ["created_at", "updated_at"]
            _values += [now, now]
            db.execute(
                f"INSERT INTO alert_rules ({', '.join(_fields)}) "
                f"VALUES ({', '.join('?' * len(_fields))})",  # nosec B608 - field names are literals probed against table_info; every value is bound as a ? placeholder
                tuple(_values),
            )
            db.commit()
            db.close()
        mirrored = False
        if _mirror_to_duckdb:
            mirrored = _mirror_rule_to_duckdb(
                rule_id, alert_type=_cloud_type, threshold=threshold,
                runtime=runtime, channels=channels, cooldown_min=cooldown,
                enabled=enabled, name=data.get("name") or "",
                extra=_signal_extra,
            )
        _audit("alert_rule.create", actor=_actor(), target=rule_id,
               result="created", source="dashboard",
               metadata={"type": rtype, "threshold": threshold,
                         "channels": channels, "enabled": bool(enabled),
                         "runtime": runtime, "alert_type": _cloud_type,
                         "duckdb_mirror": mirrored})
        return jsonify({
            "ok": True,
            "id": rule_id,
            # Honest evaluator provenance so the tab can say WHERE the rule
            # runs (and warn when the daemon is down and the mirror missed).
            "evaluator": ("daemon" if _mirror_to_duckdb else "dashboard"),
            "mirrored": mirrored if _mirror_to_duckdb else None,
        })
    # Phase 3 of #1032 — local DuckDB fast path. Opt-in via
    # CLAWMETRY_LOCAL_STORE_READ=1; falls through to the legacy fleet-DB
    # _get_alert_rules helper on miss / disabled flag.
    if is_local_store_read_enabled():
        fast = _try_local_store_alert_rules()
        if fast is not None:
            # DuckDB holds cloud-synced rules; fleet_db (SQLite) holds
            # locally-created ones written by the POST path above. Without
            # this merge, a POST-then-GET round-trip drops the new rule
            # because the fast path returns only DuckDB rows (drift #1406).
            cloud_ids = {r.get("id") for r in (fast.get("rules") or [])}
            try:
                local_only = [r for r in _d._get_alert_rules()
                              if r.get("id") not in cloud_ids]
                if local_only:
                    fast = dict(fast)
                    fast["rules"] = list(fast.get("rules") or []) + local_only
            except Exception:
                pass
            # Issue #1419: enrich with last_fired + comms flags so the
            # Alerts UI can render the PR #1410 "your rules will fire now"
            # banner and per-rule "Last fired" pills.
            enriched, comms = _enrich_rules_with_comms(fast.get("rules") or [])
            _repair_missing_mirrors(enriched)
            fast = dict(fast)
            fast["rules"] = enriched
            fast["_comms"] = comms
            return jsonify(fast)
    enriched, comms = _enrich_rules_with_comms(_d._get_alert_rules())
    _repair_missing_mirrors(enriched)
    return jsonify({"rules": enriched, "_comms": comms})


@bp_alerts.route("/api/alerts/rules/<rule_id>", methods=["PUT", "DELETE"])
@gate("custom_alerts")
def api_alert_rule(rule_id):
    """Update or delete an alert rule."""
    import dashboard as _d
    if request.method == "DELETE":
        with _d._fleet_db_lock:
            db = _d._fleet_db()
            db.execute("DELETE FROM alert_rules WHERE id = ?", (rule_id,))
            db.commit()
            db.close()
        # Drop the DuckDB mirror too, else the daemon keeps evaluating a rule
        # the user deleted (it reads DuckDB, not the fleet DB).
        _unmirror_rule_from_duckdb(rule_id)
        _audit("alert_rule.delete", actor=_actor(), target=rule_id,
               result="deleted", source="dashboard")
        return jsonify({"ok": True})
    # PUT
    data = request.get_json(silent=True) or {}
    # The Alerts tab speaks the cloud vocabulary (threshold_value /
    # channel_ids) — the same bridge the POST path applies above. Without
    # this map an editor save PUT carried only unknown field names, so the
    # new threshold and channels were silently dropped (the request still
    # returned ok because ``enabled`` was present).
    if "threshold" not in data and data.get("threshold_value") is not None:
        data["threshold"] = data.get("threshold_value")
    if "channels" not in data and data.get("channel_ids") is not None:
        data["channels"] = list(data.get("channel_ids") or []) or ["banner"]
    sets = []
    vals = []
    for field in ["threshold", "cooldown_min", "enabled"]:
        if field in data:
            sets.append(f"{field} = ?")
            vals.append(
                data[field] if field != "enabled" else (1 if data[field] else 0)
            )
    if "channels" in data:
        sets.append("channels = ?")
        vals.append(json.dumps(data["channels"]))
    if "runtime" in data:
        _rt = str(data.get("runtime") or "all").strip().lower()
        if _rt != "all":
            try:
                from clawmetry.entitlements import ALL_RUNTIMES
                if _rt not in ALL_RUNTIMES:
                    return jsonify({"error": f"Unknown runtime '{_rt}'"}), 400
            except ImportError:
                pass
        sets.append("runtime = ?")
        vals.append(_rt)
    if not sets:
        return jsonify({"error": "No fields to update"}), 400
    sets.append("updated_at = ?")
    vals.append(time.time())
    vals.append(rule_id)
    with _d._fleet_db_lock:
        db = _d._fleet_db()
        db.execute(f"UPDATE alert_rules SET {', '.join(sets)} WHERE id = ?", vals)  # nosec B608 - sets holds literal '<column> = ?' fragments only; every value is bound
        db.commit()
        row = db.execute(
            "SELECT * FROM alert_rules WHERE id = ?", (rule_id,)
        ).fetchone()
        db.close()
    # Keep the DuckDB mirror in step. Without this an operator could flip a
    # rule off in the UI and the daemon would keep firing it — it evaluates
    # DuckDB, which the fleet-DB UPDATE above never touches.
    row = dict(row) if row else {}
    if (row.get("alert_type") or "") in _EVALUATOR_ONLY:
        try:
            _chans = json.loads(row.get("channels") or "[]")
        except (TypeError, ValueError):
            _chans = ["banner"]
        _mirror_rule_to_duckdb(
            rule_id, alert_type=row.get("alert_type"),
            threshold=row.get("threshold"), runtime=row.get("runtime") or "all",
            channels=_chans, cooldown_min=row.get("cooldown_min"),
            enabled=bool(row.get("enabled")),
        )
    _audit("alert_rule.update", actor=_actor(), target=rule_id,
           result="updated", source="dashboard",
           metadata={"fields": {k: data[k] for k in data
                                 if k in ("threshold", "cooldown_min",
                                          "enabled", "channels", "runtime")}})
    return jsonify({"ok": True})


@bp_alerts.route("/api/alerts/history")
@gate("custom_alerts")
def api_alert_history():
    """Get alert history."""
    import dashboard as _d
    limit = request.args.get("limit", 50, type=int)
    return jsonify({"alerts": _d._get_alert_history(limit)})


@bp_alerts.route("/api/alerts/history/<int:alert_id>/ack", methods=["POST"])
@gate("custom_alerts")
def api_alert_ack(alert_id):
    """Acknowledge an alert."""
    import dashboard as _d
    with _d._fleet_db_lock:
        db = _d._fleet_db()
        db.execute(
            "UPDATE alert_history SET acknowledged = 1, ack_at = ? WHERE id = ?",
            (time.time(), alert_id),
        )
        db.commit()
        db.close()
    return jsonify({"ok": True})


@bp_alerts.route("/api/alerts/active")
@gate("custom_alerts")
def api_alerts_active():
    """Get active (unacknowledged) alerts."""
    import dashboard as _d
    return jsonify({"alerts": _d._get_active_alerts()})


@bp_alerts.route("/api/alerts/webhook", methods=["GET", "POST"])
@gate("custom_webhooks")
def api_alerts_webhook():
    """Get or update outgoing webhook configuration."""
    import dashboard as _d
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        allowed = {
            "webhook_url",
            "slack_webhook_url",
            "discord_webhook_url",
            "pagerduty_routing_key",
            "telegram_bot_token",
            "telegram_chat_id",
            "opsgenie_api_key",
            "opsgenie_api_url",
            "cost_spike_alerts",
            "agent_error_rate_alerts",
            "security_posture_changes",
        }
        updates = {k: data[k] for k in data if k in allowed}
        cfg = _d._save_alerts_webhook_config(updates)
        return jsonify({"ok": True, "config": cfg})
    return jsonify(_d._load_alerts_webhook_config())


@bp_alerts.route("/api/alerts/webhook/test", methods=["POST"])
@gate("custom_webhooks")
def api_alerts_webhook_test():
    """Send a test payload to configured outgoing webhooks."""
    import dashboard as _d
    data = request.get_json(silent=True) or {}
    target = str(data.get("target", "all")).strip().lower()
    cfg = _d._load_alerts_webhook_config()
    payload = {
        "type": "test_alert",
        "agent": "main",
        "cost_usd": 0,
        "threshold": 0,
        "timestamp": time.time(),
        "message": "ClawMetry webhook test alert",
    }
    sent = []
    if target in ("all", "generic"):
        url = str(cfg.get("webhook_url", "")).strip()
        if url:
            _d._send_webhook_alert(url, payload, payload_type="generic")
            sent.append("generic")
    if target in ("all", "slack"):
        url = str(cfg.get("slack_webhook_url", "")).strip()
        if url:
            _d._send_webhook_alert(url, payload, payload_type="slack")
            sent.append("slack")
    if target in ("all", "discord"):
        url = str(cfg.get("discord_webhook_url", "")).strip()
        if url:
            _d._send_webhook_alert(url, payload, payload_type="discord")
            sent.append("discord")
    if target in ("all", "pagerduty"):
        pd_key = str(cfg.get("pagerduty_routing_key", "")).strip()
        if pd_key:
            _d._send_webhook_alert(
                "",  # PD uses the fixed enqueue URL
                dict(payload, _pd_routing_key=pd_key),
                payload_type="pagerduty",
            )
            sent.append("pagerduty")
    if target in ("all", "opsgenie"):
        og_key = str(cfg.get("opsgenie_api_key", "")).strip()
        if og_key:
            og_url = str(cfg.get("opsgenie_api_url", "")).strip() or _d._OG_DEFAULT_API_URL
            _d._send_webhook_alert(
                og_url,
                dict(payload, _og_api_key=og_key),
                payload_type="opsgenie",
            )
            sent.append("opsgenie")
    if not sent:
        return jsonify(
            {"ok": False, "error": "No configured webhook URL for selected target"}
        ), 400
    return jsonify({"ok": True, "sent": sent})


@bp_alerts.route("/api/alerts/velocity")
def api_alerts_velocity():
    """Real-time token velocity status — detects runaway agent loops.

    Returns whether any velocity threshold is currently exceeded:
      - tokensIn2Min: tokens consumed in last 2-min sliding window
      - costPerMin: estimated USD/min burn rate
      - maxConsecutiveTools: longest consecutive tool-call chain
      - active: True if any threshold is breached
      - reasons: human-readable list of triggered thresholds
    """
    import dashboard as _d
    return jsonify(_d._compute_velocity_status())


@bp_alerts.route("/api/alert-channels", methods=["GET", "POST"])
@gate("custom_webhooks")
def api_alert_channels():
    """GET/POST alert channel configuration (webhook, Slack, Discord, severity filter).

    This is the canonical endpoint for GH#204 alerting integrations.
    GET  -> returns current config (webhook_url, slack_webhook_url, discord_webhook_url, min_severity, toggles)
    POST -> saves config; accepts any subset of fields
    """
    import dashboard as _d
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        # Derived from the schema, not a third hand-maintained copy: this
        # route, _default_alerts_webhook_config and _save_alerts_webhook_
        # config used to list the same keys three times, and a key missing
        # from any one of them saved as a silent no-op (the Telegram card
        # that never left "Connect").
        allowed = set(_d._default_alerts_webhook_config())
        updates = {k: data[k] for k in data if k in allowed}
        cfg = _d._save_alerts_webhook_config(updates)
        return jsonify({"ok": True, "config": cfg})
    return jsonify(_d._load_alerts_webhook_config())


@bp_alerts.route("/api/alert-channels/test", methods=["POST"])
@gate("custom_webhooks")
def api_alert_channels_test():
    """Send a test alert to one or all configured channels.

    Body: { "target": "all" | "slack" | "discord" | "generic", "severity": "warning" | "critical" }
    """
    import dashboard as _d
    data = request.get_json(silent=True) or {}
    target = str(data.get("target", "all")).strip().lower()
    severity = str(data.get("severity", "warning")).strip().lower()
    cfg = _d._load_alerts_webhook_config()
    sent = []
    title = "ClawMetry Test Alert"
    message = "This is a test alert from ClawMetry webhook integrations."

    if target in ("all", "generic"):
        url = str(cfg.get("webhook_url", "")).strip()
        if url:
            _d._send_webhook_alert(
                url,
                {"type": "test", "title": title, "message": message, "severity": severity},
                payload_type="generic",
            )
            sent.append("generic")
    if target in ("all", "slack"):
        url = str(cfg.get("slack_webhook_url", "")).strip()
        if url:
            _d._send_slack_alert(message, severity=severity, title=title)
            sent.append("slack")
    if target in ("all", "discord"):
        url = str(cfg.get("discord_webhook_url", "")).strip()
        if url:
            _d._send_discord_alert(message, severity=severity, title=title)
            sent.append("discord")
    # Self-hosted delivery (founder 2026-07-28: notifications must work
    # locally): Telegram and PagerDuty are plain outbound HTTP, sent
    # directly from the configured keys so the test proves the LOCAL path.
    if target in ("all", "telegram"):
        tok = str(cfg.get("telegram_bot_token", "")).strip()
        chat = str(cfg.get("telegram_chat_id", "")).strip()
        if tok and chat:
            try:
                import urllib.request as _ur
                _req = _ur.Request(
                    f"https://api.telegram.org/bot{tok}/sendMessage",
                    data=json.dumps({"chat_id": chat,
                                     "text": title + "\n" + message}).encode(),
                    headers={"Content-Type": "application/json"}, method="POST")
                _ur.urlopen(_req, timeout=10)  # nosec B310 - api.telegram.org https literal
                sent.append("telegram")
            except Exception:
                pass
    if target in ("all", "pagerduty"):
        rk = str(cfg.get("pagerduty_routing_key", "")).strip()
        if rk:
            try:
                import urllib.request as _ur
                _req = _ur.Request(
                    "https://events.pagerduty.com/v2/enqueue",
                    data=json.dumps({
                        "routing_key": rk, "event_action": "trigger",
                        "payload": {"summary": f"{title}: {message}",
                                    "source": "clawmetry-local",
                                    "severity": "warning" if severity == "warning" else "critical"},
                    }).encode(),
                    headers={"Content-Type": "application/json"}, method="POST")
                _ur.urlopen(_req, timeout=10)  # nosec B310 - events.pagerduty.com https literal
                sent.append("pagerduty")
            except Exception:
                pass

    if not sent:
        return jsonify({"ok": False, "error": "No configured webhook URL for selected target"}), 400
    return jsonify({"ok": True, "sent": sent})


# ── Harness hook (gated) ────────────────────────────────────────────────
# Used by scripts/accuracy_harness/alerts.py to inject a synthetic cost
# entry into the in-process metrics_store AND trigger a single eval pass
# without waiting the natural 60s budget-monitor tick. The dashboard's
# alert evaluator reads metrics_store["cost"] (NOT DuckDB), which on
# most installs is only populated by OTLP traffic — so verifying the
# rule→fire→dispatch pipeline end-to-end requires either real OTLP or
# this hook. Gated on CLAWMETRY_HARNESS_HOOKS=1 to keep it out of the
# default surface.


@bp_alerts.route("/api/_harness/inject-cost", methods=["POST"])
def api_harness_inject_cost():
    """Inject a synthetic cost entry + run one alert-eval pass.

    Body: {"usd": <float>, "model": <str>, "provider": <str>}. Returns
    the post-injection daily_spent and the alert-history count delta so
    the harness can assert the rule fired without polling on a 60s loop.
    """
    if os.environ.get("CLAWMETRY_HARNESS_HOOKS", "") != "1":
        return jsonify({"ok": False, "error": "harness hooks disabled "
                        "(set CLAWMETRY_HARNESS_HOOKS=1 to enable)"}), 403
    import dashboard as _d
    data = request.get_json(silent=True) or {}
    try:
        usd = float(data.get("usd") or 0)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "usd must be a number"}), 400
    if usd <= 0:
        return jsonify({"ok": False, "error": "usd must be > 0"}), 400
    model = str(data.get("model") or "harness-synthetic")
    provider = str(data.get("provider") or "harness")
    history_before = len(_d._get_alert_history(limit=500))
    _d._add_metric("cost", {
        "timestamp": time.time(),
        "usd": usd,
        "model": model,
        "provider": provider,
        "agent": "main",
        "_harness": True,
    })
    # Force one synchronous alert-rule eval pass. The natural loop sleeps
    # 60s; inlining the rule check avoids that wait. We bypass cooldown
    # by clearing _budget_alert_cooldowns for any harness-tagged rule
    # the caller created in this run — caller passes rule_ids to clear.
    rule_ids_to_uncool = data.get("clear_cooldown_for") or []
    if isinstance(rule_ids_to_uncool, list):
        for rid in rule_ids_to_uncool:
            _d._budget_alert_cooldowns.pop(str(rid), None)
    status = _d._get_budget_status()
    now = time.time()
    rules_fired = []
    for rule in _d._get_alert_rules():
        if not rule.get("enabled"):
            continue
        if rule["type"] != "threshold":
            continue
        if status["daily_spent"] >= rule["threshold"]:
            channels = json.loads(rule.get("channels", '["banner"]'))
            cooldown = rule.get("cooldown_min", 30) * 60
            last_fired = _d._budget_alert_cooldowns.get(rule["id"], 0)
            if now - last_fired < cooldown:
                continue
            msg = (f"Daily spending ${status['daily_spent']:.2f} exceeded "
                   f"threshold ${rule['threshold']:.2f}")
            # A USER rule: deliver to exactly the channels it was saved
            # with, never through the built-in monitor prefs.
            _d._fire_alert(rule_id=rule["id"], alert_type="threshold",
                           message=msg, channels=channels, builtin=False)
            rules_fired.append(rule["id"])
    history_after = len(_d._get_alert_history(limit=500))
    return jsonify({
        "ok": True,
        "daily_spent": status["daily_spent"],
        "history_before": history_before,
        "history_after": history_after,
        "rules_fired": rules_fired,
    })
