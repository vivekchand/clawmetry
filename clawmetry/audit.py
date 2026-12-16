"""
clawmetry/audit.py — append-only audit log.

A bounded, sqlite-backed audit log for Enterprise installs. Callers record
significant events (license activation, config changes, approval decisions,
admin overrides, …) via :func:`record_audit`; the
:mod:`routes.audit` endpoint exposes them, gated on the ``audit_logs``
entitlement.

Design choices
--------------
* **Append-only**. No update / delete API — once written, an entry stays.
* **SQLite**, not DuckDB. The audit log is small and write-cheap; using
  SQLite avoids contending with the daemon's DuckDB writer lock and keeps the
  audit store independent of the main observability path (so a corrupt
  ``events.duckdb`` never takes the audit log down with it).
* **Never raises**. ``record_audit`` always returns silently — audit
  recording must never block or break the caller's primary action.
* **Path is overridable** via ``CLAWMETRY_AUDIT_DB`` for tests / multi-tenant
  scenarios.
"""

from __future__ import annotations

import json
import logging
import math
import os
import sqlite3
import threading
import time
from typing import Any

logger = logging.getLogger("clawmetry.audit")

_DEFAULT_PATH = os.path.expanduser("~/.clawmetry/audit.db")
_lock = threading.Lock()
_initialised: set[tuple[str, int, int]] = set()


def _path() -> str:
    raw = os.environ.get("CLAWMETRY_AUDIT_DB", "").strip()
    if not raw:
        return os.path.expanduser("~/.clawmetry/audit.db")
    if raw == ":memory:":
        return raw
    return os.path.expanduser(raw)


def _schema_key(p: str) -> tuple[str, int, int] | None:
    if p == ":memory:":
        return None
    abs_p = os.path.abspath(p)
    try:
        st = os.stat(abs_p)
    except OSError:
        return None
    if st.st_size == 0:
        return None
    return (abs_p, st.st_dev, st.st_ino)


def _connect() -> sqlite3.Connection:
    p = _path()
    if p != ":memory:":
        parent = os.path.dirname(p)
        if parent:
            os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(p, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def _ensure_schema(conn: sqlite3.Connection) -> None:
    p = _path()
    key = _schema_key(p)
    if key is not None and key in _initialised:
        return
    with _lock:
        key = _schema_key(p)
        if key is not None and key in _initialised:
            return
        conn.execute(
            """CREATE TABLE IF NOT EXISTS audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                event_type TEXT NOT NULL,
                actor TEXT NOT NULL DEFAULT '',
                target TEXT NOT NULL DEFAULT '',
                details TEXT NOT NULL DEFAULT '{}'
            )"""
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_type ON audit_log(event_type, ts DESC)")
        conn.commit()
        new_key = _schema_key(p)
        if new_key is not None:
            _initialised.add(new_key)


def _sanitize_json(value: Any, _depth: int = 0) -> Any:
    if _depth > 8:
        return str(value)
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, dict):
        return {str(k): _sanitize_json(v, _depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_sanitize_json(v, _depth + 1) for v in value]
    return str(value)


def _serialize_details(details: Any, max_chars: int = 4096) -> str:
    if details is None:
        payload: Any = {}
    elif isinstance(details, dict):
        payload = _sanitize_json(details)
    else:
        payload = {"value": _sanitize_json(details)}
    raw = json.dumps(payload, separators=(",", ":"), default=str, allow_nan=False)
    if len(raw) <= max_chars:
        return raw
    budget = max(0, max_chars - 64)
    wrapped = json.dumps({"_truncated": True, "preview": raw[:budget]}, separators=(",", ":"), allow_nan=False)
    while len(wrapped) > max_chars and budget > 0:
        budget = max(0, budget - max(16, len(wrapped) - max_chars))
        wrapped = json.dumps({"_truncated": True, "preview": raw[:budget]}, separators=(",", ":"), allow_nan=False)
    return wrapped


def _parse_limit(limit: Any, default: int = 200) -> int:
    if limit is None or isinstance(limit, bool):
        return default
    if isinstance(limit, float) and not math.isfinite(limit):
        return default
    try:
        n = int(limit)
    except (TypeError, ValueError, OverflowError):
        return default
    if n == 0:
        return default
    return max(1, min(n, 5000))


def _parse_since(since: Any) -> float | None:
    if since is None or isinstance(since, bool):
        return None
    if isinstance(since, str) and not since.strip():
        return None
    try:
        f = float(since)
    except (TypeError, ValueError, OverflowError):
        return None
    return f if math.isfinite(f) else None


def record_audit(
    event_type: str,
    actor: str = "",
    target: str = "",
    details: dict | None = None,
) -> None:
    """Append a single audit entry. Never raises; a failed audit write must
    never block the caller's main action."""
    if event_type is None or isinstance(event_type, bool):
        return
    ev_type = str(event_type).strip()[:128]
    if not ev_type:
        return
    try:
        actor_s = "" if actor is None else str(actor)[:128]
        target_s = "" if target is None else str(target)[:256]
        details_s = _serialize_details(details)
        conn = _connect()
        try:
            _ensure_schema(conn)
            conn.execute(
                "INSERT INTO audit_log (ts, event_type, actor, target, details) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    time.time(),
                    ev_type,
                    actor_s,
                    target_s,
                    details_s,
                ),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("audit: record failed (%s): %s",
                       ev_type[:64].replace("\r", " ").replace("\n", " "),
                       exc)


def audit_event(
    action: str,
    *,
    actor: str = "",
    target: str = "",
    result: str = "",
    source: str = "",
    metadata: dict | None = None,
) -> None:
    """Convenience wrapper around :func:`record_audit` with the consistent
    producer schema (actor / action / target / result / source / metadata).

    Every governance-relevant state change in the dashboard and daemon calls
    this so the Enterprise audit log is REAL (the producers, not just the
    pipe). ``action`` becomes the ``event_type``; ``result`` / ``source`` are
    folded into ``details`` alongside any caller ``metadata``.

    Like :func:`record_audit`, this NEVER raises; a failed audit write must
    never break the caller's primary action."""
    try:
        details: dict[str, Any] = {}
        if isinstance(metadata, dict):
            details.update(metadata)
        if result:
            details["result"] = result
        if source:
            details["source"] = source
        record_audit(action, actor=actor, target=target, details=details)
    except Exception as exc:  # pragma: no cover - defensive; record_audit already guards
        logger.warning("audit: audit_event failed (%s): %s",
                       str(action or "")[:64].replace("\r", " ").replace("\n", " "),
                       exc)


def read_audit_log(
    limit: int = 200,
    event_type: str | None = None,
    since: float | None = None,
) -> list[dict]:
    """Return recent audit entries, newest first. Never raises."""
    try:
        cap = _parse_limit(limit)
        ev_filter = "" if event_type is None or isinstance(event_type, bool) else str(event_type).strip()
        since_f = _parse_since(since)
        conn = _connect()
        try:
            _ensure_schema(conn)
            sql = "SELECT id, ts, event_type, actor, target, details FROM audit_log"
            args: list[Any] = []
            where: list[str] = []
            if ev_filter:
                where.append("event_type = ?")
                args.append(ev_filter)
            if since_f is not None:
                where.append("ts >= ?")
                args.append(since_f)
            if where:
                sql += " WHERE " + " AND ".join(where)
            sql += " ORDER BY id DESC LIMIT ?"
            args.append(cap)
            rows = list(conn.execute(sql, args))
        finally:
            conn.close()
        out: list[dict] = []
        for r in rows:
            try:
                details = json.loads(r["details"]) if r["details"] else {}
            except Exception:
                details = {"_raw": str(r["details"])[:512]}
            out.append({
                "id": r["id"],
                "ts": r["ts"],
                "event_type": r["event_type"],
                "actor": r["actor"],
                "target": r["target"],
                "details": details,
            })
        return out
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("audit: read failed: %s", exc)
        return []


def event_types() -> list[dict[str, Any]]:
    """Distinct event types recorded so far, useful for UI filters."""
    try:
        conn = _connect()
        try:
            _ensure_schema(conn)
            rows = list(conn.execute(
                "SELECT event_type, COUNT(*) AS n FROM audit_log "
                "GROUP BY event_type ORDER BY n DESC, event_type ASC"
            ))
        finally:
            conn.close()
        return [{"event_type": r["event_type"], "count": int(r["n"])} for r in rows]
    except Exception:
        return []
