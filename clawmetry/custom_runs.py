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
* ``query_custom_run(run_id)``

Requires the consuming class to supply ``_fetch``, ``ingest_session``,
``ingest_many`` and ``flush`` (LocalStore does).
"""
from __future__ import annotations

import json
import re
import time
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


def _clean_id(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if 0 < len(value) <= MAX_ID_LEN else None


def _clean_runtime(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if _RUNTIME_RE.match(value) else None


def _count(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def normalise_event(raw: Any, run_id: str, runtime: str, node_id: str) -> Tuple[Optional[dict], str]:
    """One pushed event in the store's shape, or ``(None, reason)``."""
    if not isinstance(raw, dict):
        return None, "event must be an object"
    event_id = _clean_id(raw.get("id"))
    if event_id is None:
        return None, "id is required (a string of at most %d characters)" % MAX_ID_LEN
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

    def _custom_run(self, run_id: str) -> Optional[dict]:
        rows = self._custom_run_rows(run_id)
        marked = [r for r in rows if r["metadata"].get("custom_run")]
        return (marked or rows or [None])[0]

    def query_custom_run(self, *, run_id: str) -> dict:
        """The run and how many of its events are stored."""
        run_id = _clean_id(run_id)
        if run_id is None:
            return {"found": False, "error": "bad_run_id"}
        run = self._custom_run(run_id)
        if run is None:
            return {"found": False, "run_id": run_id}
        count = self._fetch(
            "SELECT COUNT(*) FROM events WHERE session_id = ? AND agent_type = ?",
            [run_id, run["runtime"]])
        return {"found": True, "run": run, "event_count": int(count[0][0]) if count else 0}

    # ── writes ───────────────────────────────────────────────────────────
    def _custom_run_write(self, run: dict) -> None:
        self.ingest_session({
            "session_id": run["run_id"], "agent_type": run["runtime"],
            "node_id": run.get("node_id"), "started_at": run.get("started_at"),
            "last_active_at": run.get("last_active_at"), "ended_at": run.get("ended_at"),
            "status": run.get("status"), "metadata": run.get("metadata") or {},
        })

    def custom_run_start(self, *, run_id: str, runtime: str = "custom",
                         node_id: str = "", metadata: Any = None,
                         started_at: Any = None) -> dict:
        """Open a run. Idempotent for the same runtime; refuses another one."""
        run_id = _clean_id(run_id)
        runtime = _clean_runtime(runtime)
        if run_id is None:
            return {"ok": False, "error": "bad_run_id"}
        if runtime is None:
            return {"ok": False, "error": "bad_runtime"}
        existing = self._custom_run(run_id)
        if existing is not None and existing["runtime"] != runtime:
            return {"ok": False, "error": "run_exists_other_runtime",
                    "run_id": run_id, "runtime": existing["runtime"]}
        if existing is not None:
            return {"ok": True, "created": False, "run": existing}
        started = _now_iso() if started_at is None else _iso(started_at)
        if not started:
            return {"ok": False, "error": "bad_started_at"}
        meta = dict(metadata) if isinstance(metadata, dict) else {}
        meta["custom_run"] = True
        self._custom_run_write({
            "run_id": run_id, "runtime": runtime, "node_id": node_id or None,
            "started_at": started, "last_active_at": started, "ended_at": None,
            "status": "active", "metadata": meta,
        })
        stored = self._custom_run(run_id)
        if stored is None:
            return {"ok": False, "error": "not_stored", "run_id": run_id}
        return {"ok": True, "created": True, "run": stored}

    def custom_run_append(self, *, run_id: str, events: Any, node_id: str = "",
                          runtime: str = "custom") -> dict:
        """Store events for a run and report the ids that are durably there."""
        run_id = _clean_id(run_id)
        if run_id is None:
            return {"ok": False, "error": "bad_run_id"}
        if not isinstance(events, list):
            return {"ok": False, "error": "events_must_be_a_list"}
        if len(events) > MAX_BATCH:
            return {"ok": False, "error": "batch_too_large", "limit": MAX_BATCH}
        run = self._custom_run(run_id)
        if run is None:
            # Appending to a run that was never opened opens it, under the
            # runtime the caller named. The run, once stored, decides.
            started = self.custom_run_start(run_id=run_id, runtime=runtime, node_id=node_id)
            if not started.get("ok"):
                return started
            run = started["run"]
        resolved = run["runtime"]
        node = node_id or run.get("node_id") or "node-local"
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
        before = self._custom_event_ids(ids)
        fresh = [event for event in wanted if event["id"] not in before]
        if fresh:
            self.ingest_many(fresh)
            self.flush()
        after = self._custom_event_ids(ids)
        stored = [i for i in ids if i in after and i not in before]
        for event in fresh:
            if event["id"] not in after:
                rejected.append({"id": event["id"], "reason": "not stored"})
        if stored:
            latest = max(e["ts"] for e in fresh if e["id"] in after)
            if not run.get("last_active_at") or latest > run["last_active_at"]:
                self._custom_run_write(dict(run, last_active_at=latest))
        return {
            "ok": True, "run_id": run_id, "runtime": resolved,
            "accepted": len(stored), "ids": stored,
            "duplicates": [i for i in ids if i in before],
            "rejected": rejected,
        }

    def _custom_event_ids(self, ids: List[str]) -> set:
        found: set = set()
        for offset in range(0, len(ids), 500):
            chunk = ids[offset:offset + 500]
            marks = ",".join("?" * len(chunk))
            rows = self._fetch(
                f"SELECT id FROM events WHERE id IN ({marks})", chunk)  # nosec B608 - only "?" placeholders are interpolated
            found.update(str(row[0]) for row in rows)
        return found

    def custom_run_end(self, *, run_id: str, ended_at: Any = None,
                       status: str = "ended", metadata: Any = None) -> dict:
        """Close the run on its own row. Never creates one."""
        run_id = _clean_id(run_id)
        if run_id is None:
            return {"ok": False, "error": "bad_run_id"}
        run = self._custom_run(run_id)
        if run is None:
            return {"ok": False, "error": "run_not_found", "run_id": run_id}
        ended = _now_iso() if ended_at is None else _iso(ended_at)
        if not ended:
            return {"ok": False, "error": "bad_ended_at"}
        meta = dict(run["metadata"])
        if isinstance(metadata, dict):
            meta.update(metadata)
        meta["custom_run"] = True
        self._custom_run_write(dict(
            run, ended_at=ended, metadata=meta,
            status=status if status in _END_STATES else "ended"))
        stored = self._custom_run(run_id)
        if stored is None or stored.get("ended_at") != ended:
            return {"ok": False, "error": "not_stored", "run_id": run_id}
        return {"ok": True, "run": stored}
