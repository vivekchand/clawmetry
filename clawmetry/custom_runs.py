"""clawmetry/custom_runs.py — CustomRunsMixin for LocalStore.

The write and read contract behind the custom runtime HTTP ingest API
(``/api/v1/runs/*``, served by clawmetry-pro). Every method runs in the
process that owns the DuckDB writer and answers with what is actually
stored, so a route can acknowledge durable progress instead of a hope.

Why this exists: the routes used to call the generic ``ingest`` /
``ingest_session``. Neither is reachable through the daemon proxy, so on a
standard install the API answered ``ok`` and stored nothing; the session
upsert ignored the ``*_at_ms`` fields it was sent; ending a run created a
second session under the default runtime; and the documented flat token
fields were never counted (P-012..P-015).

Public API (all keyword-only, all on the daemon allowlist):

* ``custom_run_start(run_id, runtime, node_id, metadata, started_at)``
* ``custom_run_append(run_id, events, node_id, runtime)``
* ``custom_run_end(run_id, ended_at, status, metadata)``
* ``custom_run_get(run_id)`` (not ``query_*``: an unreachable daemon must
  read as ``None``, and the proxy answers ``[]`` for that prefix)

A custom run only ever touches rows it created: the session carries a
``custom_run`` marker in its metadata, and a run id that already belongs to
another runtime's session is refused. The four methods are serialised by one
lock so a check and the write it guards cannot interleave.

Requires the consuming class to supply ``_fetch``, ``_conn``, ``_write_lock``,
``ingest_session``, ``ingest_many`` and ``flush`` (LocalStore does).
"""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

MAX_BATCH = 1000
MAX_ID_LEN = 200
_RUNTIME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_END_STATES = ("ended", "completed", "failed", "cancelled")
_FLAT_USAGE = (
    # documented flat field -> key the usage extractor reads under data.usage
    ("input_tokens", "input_tokens"),
    ("output_tokens", "output_tokens"),
    ("cache_read_tokens", "cache_read_input_tokens"),
    ("cache_write_tokens", "cache_creation_input_tokens"),
)


def _iso(value: Any) -> Optional[str]:
    """ISO-8601 UTC text for an epoch number or ISO string; None if unusable."""
    from clawmetry.otlp_time import to_unix_nano
    nanos = to_unix_nano(value)
    if nanos is None:
        return None
    seconds, rest = divmod(nanos, 1_000_000_000)
    stamp = datetime.fromtimestamp(seconds, tz=timezone.utc)
    return stamp.strftime("%Y-%m-%dT%H:%M:%S") + ".%06dZ" % (rest // 1000)


def _now_iso() -> str:
    return _iso(time.time()) or ""


_LOCK = threading.RLock()


def _clean_id(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if 0 < len(value) <= MAX_ID_LEN else None


def _clean_run_id(value: Any) -> Optional[str]:
    """A run id, refusing one that would be booked to another runtime: the
    spend rollups read the runtime from a ``<runtime>:`` session-id prefix."""
    value = _clean_id(value)
    if value is None:
        return None
    cut = value.find(":")
    if cut > 0:
        from clawmetry.local_store import _NON_OPENCLAW_RUNTIME_PREFIXES
        if value[:cut].lower() in _NON_OPENCLAW_RUNTIME_PREFIXES:
            return None
    return value


def _clean_runtime(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if _RUNTIME_RE.match(value) else None


def _count(value: Any) -> Optional[int]:
    """A token count: an integer, an integral float, or digits in a string."""
    if isinstance(value, bool):
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    elif isinstance(value, str) and value.strip().isdigit() and len(value.strip()) <= 12:
        value = int(value.strip())
    if not isinstance(value, int) or not (0 <= value < 10 ** 12):
        return None
    return value


def normalise_event(raw: Any, run_id: str, runtime: str, node_id: str) -> Tuple[Optional[dict], str]:
    """One pushed event in the store's shape, or ``(None, reason)``."""
    if not isinstance(raw, dict):
        return None, "event must be an object"
    if raw.get("id") is None:
        # Documented: the server fills a missing id. Such an event cannot be
        # recognised on a retry, so a client that retries should send ids.
        event_id = "evt_" + uuid.uuid4().hex
    else:
        event_id = _clean_id(raw.get("id"))
        if event_id is None:
            return None, "id must be a string of at most %d characters" % MAX_ID_LEN
    event_type = raw.get("event_type") or raw.get("type") or "event"
    if not isinstance(event_type, str):
        return None, "event_type must be a string"
    given_ts = raw.get("ts") if raw.get("ts") is not None else raw.get("timestamp")
    ts = _now_iso() if given_ts is None else _iso(given_ts)
    if not ts:
        return None, "ts must be epoch seconds or an ISO-8601 time"
    data = dict(raw["data"]) if isinstance(raw.get("data"), dict) else {}
    extra = dict(data["extra"]) if isinstance(data.get("extra"), dict) else {}
    extra.setdefault("runtime", runtime)
    data["extra"] = extra
    if not isinstance(data.get("usage"), dict):
        usage = {}
        for flat, key in _FLAT_USAGE:
            found = _count(data.get(flat))
            if found is not None:
                usage[key] = found
        if usage:
            data["usage"] = usage
    out: Dict[str, Any] = {
        "id": event_id, "node_id": node_id, "agent_type": runtime,
        "session_id": run_id, "event_type": event_type, "ts": ts, "data": data,
    }
    for key in ("model", "role", "tool_name", "agent_id"):
        if isinstance(raw.get(key), str) and raw[key]:
            out[key] = raw[key]
    for source in (raw, data):
        cost = source.get("cost_usd")
        if isinstance(cost, (int, float)) and not isinstance(cost, bool) and 0 <= cost < 1e9:
            out["cost_usd"] = float(cost)
            break
    return out, ""


class CustomRunsMixin:
    # ── reads ────────────────────────────────────────────────────────────
    def _custom_run_rows(self, run_id: str) -> List[dict]:
        from clawmetry.local_store import _from_blob
        rows = self._fetch(
            "SELECT agent_type, session_id, node_id, started_at, last_active_at,"
            " ended_at, status, metadata FROM sessions WHERE session_id = ?"
            " ORDER BY updated_at ASC", [run_id])
        out = []
        for row in rows:
            metadata = _from_blob(row[7])
            if isinstance(metadata, (bytes, str)):
                try:
                    metadata = json.loads(metadata)
                except (TypeError, ValueError):
                    metadata = {}
            out.append({
                "runtime": row[0], "run_id": row[1], "node_id": row[2],
                "started_at": row[3], "last_active_at": row[4], "ended_at": row[5],
                "status": row[6], "metadata": metadata if isinstance(metadata, dict) else {},
            })
        return out

    def _custom_run(self, run_id: str) -> Tuple[Optional[dict], Optional[str]]:
        """``(run, None)``, or ``(None, runtime)`` when the id belongs to a
        session this contract did not create, or ``(None, None)``."""
        rows = self._custom_run_rows(run_id)
        for row in rows:
            if row["metadata"].get("custom_run") is True:
                return row, None
        return None, (rows[0]["runtime"] if rows else None)

    @staticmethod
    def _custom_in_use(run_id: str, runtime: str) -> dict:
        return {"ok": False, "error": "run_id_in_use", "run_id": run_id, "runtime": runtime}

    def custom_run_get(self, *, run_id: str) -> dict:
        """The run and how many of its events are stored."""
        run_id = _clean_run_id(run_id)
        if run_id is None:
            return {"found": False, "error": "bad_run_id"}
        run, _foreign = self._custom_run(run_id)
        if run is None:
            return {"found": False, "run_id": run_id}
        count = self._fetch(
            "SELECT COUNT(*) FROM events WHERE session_id = ? AND agent_type = ?",
            [run_id, run["runtime"]])
        return {"found": True, "run": run, "event_count": int(count[0][0]) if count else 0}

    # ── writes ───────────────────────────────────────────────────────────
    def _custom_run_update(self, run: dict, assignments: str, params: list) -> None:
        """Change named columns of the run's own row and nothing else. A full
        session upsert would reset the totals and identity it does not own."""
        from clawmetry.local_store import _txn
        with self._write_lock:
            with _txn(self._conn):
                self._conn.execute(
                    "UPDATE sessions SET " + assignments + ", updated_at = ?, content_hash = NULL"  # nosec B608 - fixed column lists from this module
                    " WHERE agent_type = ? AND session_id = ?",
                    params + [int(time.time() * 1000), run["runtime"], run["run_id"]])
            hashes = getattr(self, "_session_hashes", None)
            if isinstance(hashes, dict):
                hashes.pop((run["runtime"], run["run_id"]), None)

    def custom_run_start(self, *, run_id: str, runtime: str = "custom",
                         node_id: str = "", metadata: Any = None,
                         started_at: Any = None) -> dict:
        """Open a run. Idempotent for the same runtime; refuses another one."""
        run_id = _clean_run_id(run_id)
        runtime = _clean_runtime(runtime)
        if run_id is None:
            return {"ok": False, "error": "bad_run_id"}
        if runtime is None:
            return {"ok": False, "error": "bad_runtime"}
        started = _now_iso() if started_at is None else _iso(started_at)
        if not started:
            return {"ok": False, "error": "bad_started_at"}
        with _LOCK:
            existing, foreign = self._custom_run(run_id)
            if foreign is not None:
                return self._custom_in_use(run_id, foreign)
            if existing is not None and existing["runtime"] != runtime:
                return {"ok": False, "error": "run_exists_other_runtime",
                        "run_id": run_id, "runtime": existing["runtime"]}
            if existing is not None:
                return {"ok": True, "created": False, "run": existing}
            meta = dict(metadata) if isinstance(metadata, dict) else {}
            meta["custom_run"] = True
            self.ingest_session({
                "session_id": run_id, "agent_type": runtime, "node_id": node_id or None,
                "started_at": started, "last_active_at": started, "ended_at": None,
                "status": "active", "metadata": meta,
            })
            stored, _ = self._custom_run(run_id)
        if stored is None:
            return {"ok": False, "error": "not_stored", "run_id": run_id}
        return {"ok": True, "created": True, "run": stored}

    def custom_run_append(self, *, run_id: str, events: Any, node_id: str = "",
                          runtime: str = "custom") -> dict:
        """Store events for a run and report the ids that are durably there.

        ``ids`` were stored by this call and ``duplicates`` were already in
        this run: both are confirmed. ``rejected`` were not stored.
        """
        run_id = _clean_run_id(run_id)
        if run_id is None:
            return {"ok": False, "error": "bad_run_id"}
        if not isinstance(events, list):
            return {"ok": False, "error": "events_must_be_a_list"}
        if len(events) > MAX_BATCH:
            return {"ok": False, "error": "batch_too_large", "limit": MAX_BATCH}
        with _LOCK:
            run, foreign = self._custom_run(run_id)
            if foreign is not None:
                return self._custom_in_use(run_id, foreign)
            resolved = run["runtime"] if run else _clean_runtime(runtime)
            if resolved is None:
                return {"ok": False, "error": "bad_runtime"}
            node = node_id or (run or {}).get("node_id") or "node-local"
            wanted: List[dict] = []
            rejected: List[dict] = []
            seen = set()
            for index, raw in enumerate(events):
                event, reason = normalise_event(raw, run_id, resolved, node)
                if event is None:
                    rejected.append({"index": index, "reason": reason})
                elif event["id"] in seen:
                    rejected.append({"index": index, "id": event["id"],
                                     "reason": "id repeated in this batch"})
                else:
                    seen.add(event["id"])
                    wanted.append(event)
            ids = [event["id"] for event in wanted]
            before = self._custom_event_owners(ids)
            mine = (run_id, resolved)
            duplicates = [i for i in ids if before.get(i) == mine]
            for i in ids:
                if i in before and before[i] != mine:
                    rejected.append({"id": i, "reason": "id already used by another run"})
            fresh = [event for event in wanted if event["id"] not in before]
            stored: List[str] = []
            if fresh:
                if run is None:
                    # Appending to a run that was never opened opens it, but
                    # only once there is something to store.
                    opened = self.custom_run_start(
                        run_id=run_id, runtime=resolved, node_id=node_id)
                    if not opened.get("ok"):
                        return opened
                    run = opened["run"]
                self.ingest_many(fresh)
                self.flush()
                after = self._custom_event_owners(ids)
                for event in fresh:
                    if after.get(event["id"]) == mine:
                        stored.append(event["id"])
                    else:
                        rejected.append({"id": event["id"], "reason": "not stored"})
            if stored:
                latest = max(e["ts"] for e in fresh if e["id"] in stored)
                self._custom_run_update(
                    run, "last_active_at = CASE WHEN last_active_at IS NULL"
                    " OR last_active_at < ? THEN ? ELSE last_active_at END",
                    [latest, latest])
        return {
            "ok": True, "run_id": run_id, "runtime": resolved,
            "accepted": len(stored), "ids": stored,
            "duplicates": duplicates, "rejected": rejected,
        }

    def _custom_event_owners(self, ids: List[str]) -> Dict[str, Tuple[str, str]]:
        """``id -> (session_id, runtime)`` for the ids that are stored."""
        found: Dict[str, Tuple[str, str]] = {}
        for offset in range(0, len(ids), 500):
            chunk = ids[offset:offset + 500]
            marks = ",".join("?" * len(chunk))
            rows = self._fetch(
                f"SELECT id, session_id, agent_type FROM events WHERE id IN ({marks})", chunk)  # nosec B608 - only "?" placeholders are interpolated
            for row in rows:
                found[str(row[0])] = (str(row[1]), str(row[2]))
        return found

    def custom_run_end(self, *, run_id: str, ended_at: Any = None,
                       status: str = "ended", metadata: Any = None) -> dict:
        """Close the run on its own row. Never creates one. Ending a run that
        is already ended, without a new time, changes nothing."""
        from clawmetry.local_store import _to_blob
        run_id = _clean_run_id(run_id)
        if run_id is None:
            return {"ok": False, "error": "bad_run_id"}
        ended = _now_iso() if ended_at is None else _iso(ended_at)
        if not ended:
            return {"ok": False, "error": "bad_ended_at"}
        with _LOCK:
            run, foreign = self._custom_run(run_id)
            if foreign is not None:
                return self._custom_in_use(run_id, foreign)
            if run is None:
                return {"ok": False, "error": "run_not_found", "run_id": run_id}
            if run.get("ended_at") and ended_at is None:
                return {"ok": True, "run": run, "already_ended": True}
            meta = dict(run["metadata"])
            if isinstance(metadata, dict):
                meta.update(metadata)
            meta["custom_run"] = True
            self._custom_run_update(
                run, "ended_at = ?, status = ?, metadata = ?",
                [ended, status if status in _END_STATES else "ended", _to_blob(meta)])
            stored, _ = self._custom_run(run_id)
        if stored is None or stored.get("ended_at") != ended:
            return {"ok": False, "error": "not_stored", "run_id": run_id}
        return {"ok": True, "run": stored}
