"""Bounded repair of session content written before session redaction."""
from __future__ import annotations

import re

from clawmetry import redaction

_CONTENT_COLUMN = re.compile(
    r"(?:^|[.(])(?P<field>title|intent|intent_source|metadata|cwd|git_branch|eval_reason|eval_rubric|faithfulness_detail|mode_permission|mode_sandbox|mode_collaboration)(?:$|[)])"
)
_MODE_PROJECTION = ",".join(
    "CASE WHEN " + key + " IS NULL OR octet_length(encode(" + key + ")) <= 1048576 THEN " + key +
    " ELSE '[WITHHELD:too-large-to-scan]' END AS " + key
    for key in ("mode_permission", "mode_sandbox", "mode_collaboration")
)

_QUERY_IDENTIFIERS = redaction._STRUCTURAL_KEYS | redaction._SPAN_STRUCTURAL_KEYS | {
    "runtime", "provider", "session_key", "native_session_id", "sid",
    "chain_hash", "chain_prev_hash", "content_hash", "data",
}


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
            fields.append((i, match.group("field"), True))
        elif str(column[0]).lower() not in _QUERY_IDENTIFIERS:
            # Free text stays protected when a consumer aliases e.g.
            # eval_reason to `why`. Opaque binary and numeric values below
            # keep their existing representation.
            # Unknown aliases receive the invariant secret policy. Their
            # source can explicitly allow personal data (OTLP full profile),
            # so do not override that source-specific choice here.
            fields.append((i, str(column[0]).lower(), False))
    if not fields:
        return rows
    result = []
    for row in rows:
        safe = list(row)
        for i, field, pii in fields:
            original = safe[i]
            if field != "metadata" and not isinstance(original, (str, dict, list, tuple)):
                continue
            value = _from_blob(original) if field == "metadata" else original
            safe[i], _ = redaction.scrub_payload(value, field, pii=pii)
            if field == "metadata" and isinstance(original, (bytes, bytearray)):
                safe[i] = _to_blob(safe[i])
        result.append(tuple(safe))
    return result


class SessionContentMixin:
    def _rescrub_rollup_rows_locked(self, rows):
        if not rows:
            return 0
        updates = []
        for sid, runtime, title, version in rows:
            safe, _ = redaction.scrub_payload(title, "title")
            if safe == title and int(version or 0) >= redaction.SESSION_REDACTION_VERSION:
                continue
            updates.append([safe, redaction.SESSION_REDACTION_VERSION, sid, runtime])
        if updates:
            self._conn.executemany(
                "UPDATE rollup_session SET title=?,redaction_version=? "
                "WHERE session_id=? AND runtime IS NOT DISTINCT FROM ?", updates,
            )
        return len(rows)

    def _rescrub_session_rows_locked(self, rows):
        """Repair selected rows on the daemon writer, never another connection."""
        from clawmetry.local_store import _from_blob, _to_blob, _txn

        if not rows:
            return 0
        updates = []
        for atype, sid, title, metadata, intent, cwd, branch, intent_source, reason, rubric, detail, permission, sandbox, collaboration, version in rows:
            safe = redaction.redact_session({
                "title": title, "metadata": _from_blob(metadata),
                "intent": intent, "cwd": cwd, "git_branch": branch,
                "intent_source": intent_source,
                "eval_reason": reason, "eval_rubric": rubric, "faithfulness_detail": detail,
                "mode_permission": permission, "mode_sandbox": sandbox, "mode_collaboration": collaboration,
            })
            values = [
                safe["title"], _to_blob(safe["metadata"]), safe["intent"],
                safe["cwd"], safe["git_branch"], safe["intent_source"],
                safe["eval_reason"], safe["eval_rubric"], safe["faithfulness_detail"],
                safe["mode_permission"], safe["mode_sandbox"], safe["mode_collaboration"],
            ]
            if (values != [title, metadata, intent, cwd, branch, intent_source, reason, rubric, detail, permission, sandbox, collaboration]
                    or int(version or 0) < redaction.SESSION_REDACTION_VERSION):
                updates.append(values + [redaction.SESSION_REDACTION_VERSION, atype, sid])
        with _txn(self._conn):
            if updates:
                self._conn.executemany(
                    "UPDATE sessions SET title=?,metadata=?,intent=?,cwd=?,git_branch=?,"
                    "intent_source=?,eval_reason=?,eval_rubric=?,faithfulness_detail=?,"
                    "mode_permission=?,mode_sandbox=?,mode_collaboration=?,"
                    "redaction_version=?,content_hash=NULL "
                    "WHERE agent_type=? AND session_id=?", updates,
                )
            # The materialized copy survives raw-event retention. Repair it
            # in the same commit, using its own title (COALESCE may have
            # preserved a different non-null historical title).
            ids = sorted({row[1] for row in rows})
            placeholders = ",".join("?" for _ in ids)
            rollups = self._conn.execute(
                "SELECT session_id,runtime,title,redaction_version FROM rollup_session "
                f"WHERE session_id IN ({placeholders})",  # nosec B608: bound values only
                ids,
            ).fetchall()
            self._rescrub_rollup_rows_locked(rollups)
        if updates:
            self._session_hashes = None
        return len(rows)

    def sweep_session_content(self, *, cursor=None, limit=200):
        """One keyset page of the upgrade sweep, including trusted old markers.

        An older application can overwrite a v2 row without changing its
        marker. Inspect all content once per writer start, but never rewrite
        already-safe rows or their deduplication hashes. Reads stay guarded
        while the bounded, retryable sweep runs.
        """
        from clawmetry.local_store import _txn
        if self._read_only:
            raise RuntimeError("session repair requires the daemon writer")
        if redaction._disabled():
            return {"cursor": cursor, "pending": True, "skipped": True}
        limit = max(1, min(int(limit), 1000))
        position = cursor or {"phase": "sessions", "after": None}
        phase = position["phase"]
        after = position.get("after")
        with self._write_lock:
            if phase == "sessions":
                condition = "WHERE (agent_type,session_id) > (?,?)" if after else ""
                rows = self._conn.execute(
                    "SELECT agent_type,session_id,title,metadata,intent,cwd,git_branch,intent_source,"
                    "eval_reason,eval_rubric,faithfulness_detail,"
                    + _MODE_PROJECTION + ",redaction_version FROM sessions "
                    f"{condition} ORDER BY agent_type,session_id LIMIT ?",  # nosec B608: literal clauses and bound values
                    (list(after) if after else []) + [limit + 1],
                ).fetchall()
                page = rows[:limit]
                self._rescrub_session_rows_locked(page)
                if len(rows) > limit:
                    return {"cursor": {"phase": phase, "after": list(page[-1][:2])}, "pending": True}
                # Rollups have an independent pass, including orphaned rows.
                return {"cursor": {"phase": "rollups", "after": None}, "pending": True}
            if phase != "rollups":
                raise ValueError("unsupported session repair phase")
            condition = "WHERE session_id > ?" if after else ""
            rows = self._conn.execute(
                "SELECT session_id,runtime,title,redaction_version FROM rollup_session "
                f"{condition} ORDER BY session_id LIMIT ?",  # nosec B608: literal clauses and bound values
                ([after] if after else []) + [limit + 1],
            ).fetchall()
            page = rows[:limit]
            with _txn(self._conn):
                self._rescrub_rollup_rows_locked(page)
            return {"cursor": {"phase": phase, "after": page[-1][0] if page else after},
                    "pending": len(rows) > limit}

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
                # The projection is a fixed module constant; values are bound.
                "SELECT agent_type,session_id,title,metadata,intent,cwd,git_branch,intent_source,"  # nosec B608
                "eval_reason,eval_rubric,faithfulness_detail,"
                + _MODE_PROJECTION + ",redaction_version "
                "FROM sessions WHERE COALESCE(redaction_version,0) < ? "
                "ORDER BY agent_type,session_id LIMIT ?", [version, limit],
            ).fetchall()
            processed = self._rescrub_session_rows_locked(rows)
            # Include old orphaned rollups, even when their typed session
            # was removed or repaired by an earlier application version.
            budget = limit - processed
            if budget:
                from clawmetry.local_store import _txn
                rollups = self._conn.execute(
                    "SELECT session_id,runtime,title,redaction_version FROM rollup_session "
                    "WHERE COALESCE(redaction_version,0) < ? "
                    "ORDER BY session_id,runtime LIMIT ?", [version, budget],
                ).fetchall()
                with _txn(self._conn):
                    processed += self._rescrub_rollup_rows_locked(rollups)
            remaining = self._conn.execute(
                "SELECT COUNT(*) FROM sessions WHERE COALESCE(redaction_version,0) < ?", [version],
            ).fetchone()[0]
            remaining += self._conn.execute(
                "SELECT COUNT(*) FROM rollup_session WHERE COALESCE(redaction_version,0) < ?", [version],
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
                "SELECT agent_type,session_id,title,metadata,intent,cwd,git_branch,intent_source,"
                "eval_reason,eval_rubric,faithfulness_detail,"
                + _MODE_PROJECTION + ",redaction_version "
                "FROM sessions WHERE COALESCE(redaction_version,0) < ? "
                f"AND session_id IN ({placeholders})",  # nosec B608: values bind as parameters
                [redaction.SESSION_REDACTION_VERSION] + chunk,
            ).fetchall()
            self._rescrub_session_rows_locked(rows)
