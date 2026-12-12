"""Bounded repair of session content written before session redaction."""
from __future__ import annotations

import re

from clawmetry import redaction

_CONTENT_COLUMN = re.compile(
    r"(?:^|[.(])(?P<field>title|intent|intent_source|metadata|cwd|git_branch|eval_reason)(?:$|[)])"
)


def redact_content_projection(rows, description):
    """Guard text projections, including legacy rows awaiting writer repair.

    This covers shared text columns in search, eval and join consumers,
    including aggregate expressions. Numeric
    metrics, identities and event payloads used by integrity remain intact.
    """
    if not rows or redaction._disabled():
        return rows
    from clawmetry.local_store import _from_blob, _to_blob

    fields = []
    for i, column in enumerate(description or ()):
        match = _CONTENT_COLUMN.search(str(column[0]).lower())
        if match:
            fields.append((i, match.group("field")))
    if not fields:
        return rows
    result = []
    for row in rows:
        safe = list(row)
        for i, field in fields:
            original = safe[i]
            value = _from_blob(original) if field == "metadata" else original
            safe[i], _ = redaction.scrub_payload(value, field)
            if field == "metadata" and isinstance(original, (bytes, bytearray)):
                safe[i] = _to_blob(safe[i])
        result.append(tuple(safe))
    return result


class SessionContentMixin:
    def _rescrub_session_rows_locked(self, rows):
        """Repair selected rows on the daemon writer, never another connection."""
        from clawmetry.local_store import _from_blob, _to_blob, _txn

        if not rows:
            return 0
        updates = []
        for atype, sid, title, metadata, intent, cwd, branch, intent_source in rows:
            safe = redaction.redact_session({
                "title": title, "metadata": _from_blob(metadata),
                "intent": intent, "cwd": cwd, "git_branch": branch,
                "intent_source": intent_source,
            })
            updates.append([
                safe["title"], _to_blob(safe["metadata"]), safe["intent"],
                safe["cwd"], safe["git_branch"], safe["intent_source"],
                redaction.SESSION_REDACTION_VERSION, atype, sid,
            ])
        with _txn(self._conn):
            self._conn.executemany(
                "UPDATE sessions SET title=?,metadata=?,intent=?,cwd=?,git_branch=?,"
                "intent_source=?,redaction_version=?,content_hash=NULL "
                "WHERE agent_type=? AND session_id=?", updates,
            )
        self._session_hashes = None
        return len(updates)

    def rescrub_sessions(self, *, limit=200):
        """One restart-safe maintenance page; disabled raw capture is respected."""
        if self._read_only:
            raise RuntimeError("session repair requires the daemon writer")
        if redaction._disabled():
            return {"processed": 0, "remaining": None, "skipped": True}
        limit = max(1, min(int(limit), 1000))
        version = redaction.SESSION_REDACTION_VERSION
        with self._write_lock:
            rows = self._conn.execute(
                "SELECT agent_type,session_id,title,metadata,intent,cwd,git_branch,intent_source "
                "FROM sessions WHERE COALESCE(redaction_version,0) < ? "
                "ORDER BY agent_type,session_id LIMIT ?", [version, limit],
            ).fetchall()
            processed = self._rescrub_session_rows_locked(rows)
            remaining = self._conn.execute(
                "SELECT COUNT(*) FROM sessions WHERE COALESCE(redaction_version,0) < ?", [version],
            ).fetchone()[0]
        return {"processed": processed, "remaining": remaining, "skipped": False}

    def _rescrub_session_conflicts_locked(self, session_ids):
        """Scrub legacy values before an upsert can preserve them with COALESCE."""
        if redaction._disabled():
            return
        for off in range(0, len(session_ids), 500):
            chunk = session_ids[off:off + 500]
            placeholders = ",".join("?" for _ in chunk)
            rows = self._conn.execute(
                "SELECT agent_type,session_id,title,metadata,intent,cwd,git_branch,intent_source "
                "FROM sessions WHERE COALESCE(redaction_version,0) < ? "
                f"AND session_id IN ({placeholders})",  # nosec B608: values bind as parameters
                [redaction.SESSION_REDACTION_VERSION] + chunk,
            ).fetchall()
            self._rescrub_session_rows_locked(rows)
