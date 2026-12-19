"""
routes/audit.py: Enterprise audit-log query and export endpoints.

Reads from the append-only :mod:`clawmetry.audit` store. Gated on the
``audit_logs`` entitlement (permissive during the open-core grace period,
Pro after enforce). Never raises on the query path.

Gating: the routes use the shared :func:`clawmetry._gate.gate` decorator
so the 402 body carries the same ``feature`` / ``tier`` / ``required_tier``
envelope every other paid-feature route returns.

Role check: when an upstream auth layer names a principal (see
:mod:`clawmetry.rbac`), both routes also require the admin or owner role
and answer 403 for a weaker principal. With no principal, the local
single-operator default, the entitlement gate is the only check. RBAC is
not advertised as a standalone capability until human identity ships.

  GET /api/audit-log?limit=200&event_type=X&since=<epoch>
    -> {"entries": [...], "event_types": [...], "count": N}
  GET /api/audit-log/export?format=jsonl|csv&limit=5000&event_type=X&since=<epoch>
    -> downloadable JSONL (default) or CSV, secret-looking detail values
       redacted, and the export itself recorded in the audit log.
"""

from __future__ import annotations

import csv
import importlib
import io
import json
import logging
import math
import re

from flask import Blueprint, Response, g, jsonify, request

from clawmetry._gate import gate

logger = logging.getLogger("clawmetry.routes.audit")

bp_audit = Blueprint("audit", __name__)

_SECRET_KEY_RE = re.compile(
    r"(?i)(api[_-]?key|access[_-]?token|refresh[_-]?token|password|passwd|"
    r"secret|authorization|cookie|credential|private[_-]?key|bearer)"
)


def _parse_since_param(raw: str | None) -> float | None:
    if not raw or not raw.strip():
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def _parse_limit(raw, default: int) -> int:
    try:
        return max(1, min(int(raw or default), 5000))
    except Exception:
        return default


def _principal() -> dict | None:
    try:
        from clawmetry.rbac import current_principal

        return current_principal(request=request, flask_g=g)
    except Exception:
        return None


def _role_block(principal: dict | None):
    """403 response when a present principal lacks admin, else None.

    The denial is recorded without the principal id in metadata beyond the
    actor field, and never with credentials."""
    from clawmetry.rbac import role_denied

    if not role_denied(principal, "admin"):
        return None
    try:
        from clawmetry.audit import audit_event

        audit_event(
            "audit_log.access_denied",
            actor=(principal or {}).get("id") or "principal",
            target="audit_log", result="denied", source="routes.audit",
            metadata={"role": (principal or {}).get("role") or "",
                      "required_role": "admin"},
        )
    except Exception:
        pass
    return jsonify({
        "error": "forbidden",
        "feature": "rbac",
        "role": (principal or {}).get("role"),
        "required_role": "admin",
        "hint": "Audit logs need an admin or owner role.",
    }), 403


def _redact(value, _depth: int = 0):
    """Redact secret-looking values from exported details, recursively."""
    if _depth > 8:
        return value
    if isinstance(value, dict):
        return {
            str(k): ("[REDACTED]" if _SECRET_KEY_RE.search(str(k))
                     else _redact(v, _depth + 1))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_redact(v, _depth + 1) for v in value]
    return value


def _export_entry(entry: dict) -> dict:
    out = dict(entry)
    out["details"] = _redact(entry.get("details") or {})
    return out


@bp_audit.route("/api/audit-log", methods=["GET"])
@gate("audit_logs")
def api_audit_log():
    """Query the append-only audit log. Entitlement-gated via the shared
    :func:`clawmetry._gate.gate` decorator; permissive during the
    open-core grace period. A named principal also needs admin or owner.
    Never raises."""
    blocked = _role_block(_principal())
    if blocked is not None:
        return blocked
    try:
        _audit = importlib.import_module("clawmetry.audit")

        limit = _parse_limit(request.args.get("limit", 200), 200)
        event_type = (request.args.get("event_type") or "").strip() or None
        since = _parse_since_param(request.args.get("since"))

        entries = _audit.read_audit_log(limit=limit, event_type=event_type, since=since)
        return jsonify({
            "entries": entries,
            "event_types": _audit.event_types(),
            "count": len(entries),
        })
    except Exception as exc:  # never break the dashboard over a read
        logger.warning("api_audit_log: degraded: %s", exc)
        return jsonify({"entries": [], "event_types": [], "count": 0})


@bp_audit.route("/api/audit-log/export", methods=["GET"])
@gate("audit_logs")
def api_audit_log_export():
    """Export the audit log as JSONL (default) or CSV for a SIEM or a
    compliance review. Same entitlement and role gates as the query route.
    Secret-looking detail values are redacted, and the export itself is
    recorded (format, count and filters only, never entry content), so the
    next export shows who took a copy and when."""
    principal = _principal()
    blocked = _role_block(principal)
    if blocked is not None:
        return blocked
    fmt = (request.args.get("format") or "jsonl").strip().lower()
    if fmt not in ("jsonl", "csv"):
        return jsonify({
            "error": "bad_format",
            "hint": "format must be jsonl or csv",
        }), 400
    limit = _parse_limit(request.args.get("limit", 5000), 5000)
    event_type = (request.args.get("event_type") or "").strip() or None
    since = _parse_since_param(request.args.get("since"))
    try:
        _audit = importlib.import_module("clawmetry.audit")
        entries = [
            _export_entry(e)
            for e in _audit.read_audit_log(
                limit=limit, event_type=event_type, since=since)
        ]
    except Exception as exc:
        logger.warning("api_audit_log_export: degraded: %s", exc)
        return jsonify({"error": "audit_export_failed"}), 500

    try:
        from clawmetry.audit import audit_event

        audit_event(
            "audit_log.export",
            actor=(principal or {}).get("id") or "local",
            target="audit_log", result="allowed", source="routes.audit",
            metadata={
                "format": fmt,
                "count": len(entries),
                "event_type_filter": event_type or "",
                "role": (principal or {}).get("role") or "",
            },
        )
    except Exception:
        pass

    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["id", "ts", "event_type", "actor", "target", "details"])
        for e in entries:
            writer.writerow([
                e.get("id", ""), e.get("ts", ""), e.get("event_type", ""),
                e.get("actor", ""), e.get("target", ""),
                json.dumps(e.get("details") or {}, separators=(",", ":"),
                           default=str),
            ])
        body, mimetype, filename = (
            buf.getvalue(), "text/csv", "clawmetry-audit-log.csv")
    else:
        body = "".join(
            json.dumps(e, separators=(",", ":"), default=str) + "\n"
            for e in entries
        )
        mimetype, filename = "application/x-ndjson", "clawmetry-audit-log.jsonl"
    return Response(
        body, mimetype=mimetype,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
