"""Durable bounded native replay continuation; never read by request handlers."""
from __future__ import annotations

import hashlib
import itertools
import json
from pathlib import Path

from clawmetry.adapters import openclaw_replay as mapper
from clawmetry.native_journal import checkpoint, matches, read_page, MAX_PAGE_BYTES

NATIVE_RECORDS_PER_PAGE = 1024


def _mode(sources, sid, header):
    row = sources.exec_mode()
    key = sources.session_key(sid)
    mode = {"permission": mapper.permission_from_exec(row)}
    collaboration = mapper._collaboration(key)
    if collaboration:
        mode["collaboration"] = collaboration
    payload = {"source": "exec_approvals_config" if row else None, "session_key": key}
    if row:
        payload.update(security=row.get("default_security"), ask=row.get("default_ask"),
                       ask_fallback=row.get("default_ask_fallback"),
                       auto_allow_skills=bool(row["auto_allow_skills"]) if row.get("auto_allow_skills") is not None else None,
                       agent_overrides=mapper._int(row.get("agent_count")),
                       allowlist_entries=mapper._int(row.get("allowlist_count")))
    payload.update({key: header[key] for key in ("cwd", "version") if header.get(key)})
    return {"ts": float(header.get("ts") or 0), "kind": "mode.changed",
            "span_id": "openclaw:" + sid + ":mode", "parent_span_id": None,
            "session_id": sid, "runtime": "openclaw", "payload": payload, "mode": mode}


def _saved(store, key):
    getter = getattr(store, "get_node_setting", None)
    if callable(getter):
        raw = getter(key)
        try:
            value = json.loads(raw) if isinstance(raw, str) else {}
            return value if isinstance(value, dict) else {}
        except (ValueError, TypeError):
            return {}
    # Inert capture stores used by adapter clients can resume within their
    # lifetime; only the real daemon store provides restart durability.
    return dict(getattr(store, "_native_replay_progress", {}).get(key) or {})


def _commit(store, key, value):
    setter = getattr(store, "set_node_setting", None)
    if callable(setter):
        setter(key, json.dumps(value, separators=(",", ":")))
    else:
        if not hasattr(store, "_native_replay_progress"):
            store._native_replay_progress = {}
        store._native_replay_progress[key] = value


def ingest_source(store, sid, path, *, state_db=None, limit=5000, byte_limit=MAX_PAGE_BYTES):
    """Commit one bounded page and then its continuation, in that order."""
    from clawmetry.openclaw_sources import native_identity, session_id
    agent, native = native_identity(sid)
    path = Path(path)
    if not path.is_file() or limit <= 0:
        return 0, False, 0, 0
    key = "native-replay-v1:" + hashlib.sha256((str(path.resolve()) + "\0" + sid).encode()).hexdigest()
    saved = _saved(store, key)
    sources = mapper._Sources(str(path.parent), state_db or mapper.default_state_db())
    try:
        phase = int(saved.get("phase", 0)) % 3
        cursor = dict(saved.get("transcript") or {})
        # A rewritten source invalidates transcript turn/header continuation.
        if not matches(path, cursor.get("anchor"), int(cursor.get("offset", 0))):
            cursor, saved = {"generation": int(cursor.get("generation", 0)) + 1}, {"phase": 0}
            phase = 0
        rows = []
        work_bytes = work_records = 0
        if phase == 0:
            page = read_page(path, cursor, records=min(NATIVE_RECORDS_PER_PAGE, limit), byte_limit=byte_limit)
            work_bytes, work_records = page["bytes_read"], page["records_read"]
            continuation = dict(saved.get("mapping") or {})
            header = dict(saved.get("header") or {})
            candidate = page["cursor"]
            event_limit = limit - (0 if saved.get("mode_written") else 1)
            for index, (obj, position) in enumerate(zip(page["records"], page["positions"])):
                before = dict(continuation)
                if not header and obj.get("type") != "session" and obj.get("timestamp") is not None:
                    header["ts"] = mapper._ts(obj.get("timestamp"))
                generator = mapper._transcript_events(str(path), native, "openclaw:" + native,
                    header, records=[(position["record_no"], obj)], continuation=continuation)
                skipped = int(saved.get("subevent", 0)) if index == 0 else 0
                events = list(itertools.islice(generator, skipped, skipped + max(0, event_limit - len(rows)) + 1))
                available = event_limit - len(rows)
                rows.extend(events[:available])
                if len(events) > available:
                    candidate = dict(cursor, offset=position["start"],
                        anchor=checkpoint(path, position["start"]), record_no=position["record_no"] - 1)
                    candidate.pop("scan", None)
                    continuation = before
                    saved["subevent"] = skipped + available
                    break
                saved.pop("subevent", None)
            else:
                if candidate["offset"] == path.stat().st_size and not candidate.get("scan"):
                    saved["phase"] = 1
            if not saved.get("mode_written") and header:
                rows.insert(0, _mode(sources, native, header))
                saved["mode_written"] = True
            saved.update(transcript=candidate, mapping=continuation, header=header)
            if page["coverage"]:
                coverage = dict(saved.get("coverage") or {})
                for item in page["coverage"]:
                    coverage[str(item["generation"]) + ":" + str(item["start"])] = item
                saved["coverage"] = coverage
        else:
            table = "operator_approvals" if phase == 1 else "subagent_runs"
            side = dict(saved.get(table) or {})
            conn = sources._db()
            db_fingerprint = []
            if sources.state_db:
                for file in (Path(sources.state_db), Path(str(sources.state_db) + "-wal")):
                    try:
                        stat = file.stat()
                        db_fingerprint.append([stat.st_ino, stat.st_mtime_ns, stat.st_size])
                    except OSError:
                        db_fingerprint.append(None)
            if phase == 1 and saved.get("side_fingerprint") == db_fingerprint:
                saved["phase"] = 0
                _commit(store, key, saved)
                return 0, True, 0, 0
            saved.setdefault("side_cycle_fingerprint", db_fingerprint)
            if conn is not None:
                # A stable read snapshot makes an absent table distinct from
                # a transient lock/schema read failure. Failed reads must retry.
                conn.execute("BEGIN")
                table_present = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None
            else:
                table_present = False
            if sources.read_failed:
                return 0, False, 0, 0
            if table_present:
                if "through" not in side:
                    max_query = ("SELECT COALESCE(MAX(rowid),0) FROM operator_approvals" if phase == 1
                                 else "SELECT COALESCE(MAX(rowid),0) FROM subagent_runs")
                    side["through"] = int(conn.execute(max_query).fetchone()[0])
                row_limit = max(1, min(NATIVE_RECORDS_PER_PAGE, limit, byte_limit // ((64 * 1024) if phase == 1 else (1024 * 1024 + 64 * 1024))))
                native_rows = (sources.approvals(native, sources.session_key(native),
                    after_rowid=side.get("after", 0), through_rowid=side["through"], limit=row_limit)
                    if phase == 1 else sources.subagent_runs(sources.session_key(native),
                    after_rowid=side.get("after", 0), through_rowid=side["through"], limit=row_limit))
                tool_spans = {}
                if phase == 1:
                    query = getattr(store, "query_replay_presence", None)
                    ids = [row.get("source_tool_call_id") for row in native_rows if isinstance(row.get("source_tool_call_id"), str)]
                    if ids:
                        if not callable(query):
                            raise RuntimeError("Replay identity lookup is unavailable; retry this page")
                        requested = {"openclaw:" + sid + ":tool:" + value: value for value in ids}
                        found = query(session_id=sid, span_ids=list(requested))
                        if not isinstance(found, list) or any(not isinstance(span, str) or span not in requested for span in found):
                            raise RuntimeError("Replay identity lookup could not be verified; retry this page")
                        tool_spans = {requested[span]: span for span in found}
                for native_row in native_rows:
                    withheld = int(native_row.get("source_withheld_fields") or 0)
                    if withheld:
                        evidence = {"status": "partial", "source_kind": table,
                            "native_rowid": native_row["source_rowid"], "withheld_fields": withheld,
                            "native_bytes": native_row.get("source_record_bytes"), "payload_complete": False}
                        saved.setdefault("side_coverage", {})[table + ":" + str(native_row["source_rowid"])] = evidence
                    events = list(mapper._approval_events([native_row], native, "openclaw:" + native, tool_spans)
                        if phase == 1 else mapper._spawn_events([native_row], native, "openclaw:" + native, sources))
                    if withheld:
                        for event in events:
                            event["payload"]["clawmetry.source_coverage"] = evidence
                    skipped = int(side.get("subevent", 0)) if side.get("pending_rowid") == native_row["source_rowid"] else 0
                    events = events[skipped:]
                    available = limit - len(rows)
                    rows.extend(events[:available])
                    if len(events) > available:
                        side.update(pending_rowid=native_row["source_rowid"], subevent=skipped + available)
                        break
                    side["after"] = native_row["source_rowid"]
                    side.pop("pending_rowid", None)
                    side.pop("subevent", None)
                work_records = len(native_rows)
                work_bytes = sum(len(json.dumps(row, separators=(",", ":")).encode()) for row in native_rows)
                if not side.get("pending_rowid") and (len(native_rows) < row_limit or side.get("after", 0) >= side["through"]):
                    side = {}
                    saved["phase"] = (phase + 1) % 3
            else:
                saved["phase"] = (phase + 1) % 3
            saved[table] = side
            if saved.get("phase") == 0:
                saved["side_fingerprint"] = saved.pop("side_cycle_fingerprint", db_fingerprint)
        if sources.read_failed:
            return 0, False, work_bytes, work_records
        for row in rows:
            row["session_id"] = sid
            for field in ("span_id", "parent_span_id"):
                if isinstance(row.get(field), str):
                    row[field] = row[field].replace("openclaw:" + native + ":", "openclaw:" + sid + ":", 1)
            payload = row.get("payload") or {}
            for field in ("child_session_id", "parent_session_id"):
                if payload.get(field):
                    payload[field] = session_id(agent, payload[field])
        if rows:
            written = int(store.ingest_replay_events(rows) or 0)
            if written < len(rows):
                saved["schema_coverage"] = {"status": "partial", "rejected_records": len(rows) - written,
                                            "payload_complete": False}
        else:
            written = 0
        end = saved.get("transcript") or {}
        if not matches(path, (end.get("scan") or {}).get("anchor", end.get("anchor")),
                       int((end.get("scan") or {}).get("position", end.get("offset", 0)))):
            return written, False, work_bytes, work_records  # rows are safe to replay; do not acknowledge a changed source
        # Only numeric continuation is needed after the mode row is durable;
        # do not duplicate native free text in a settings/progress record.
        if saved.get("mode_written"):
            saved["header"] = {"ts": (saved.get("header") or {}).get("ts", 0)}
        _commit(store, key, saved)
        return written, int(saved.get("phase", 0)) != phase, work_bytes, work_records
    finally:
        sources.close()
