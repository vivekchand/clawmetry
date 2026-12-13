"""Bounded derived replay storage, redaction and read continuation.

This table is a replay projection, not the immutable event evidence ledger.
No native file, second writer or external content store is involved.
"""
from __future__ import annotations

import json
import logging
import math
import time

log = logging.getLogger(__name__)
ROW_BYTES = 1024 * 1024
PAGE_BYTES = 4 * 1024 * 1024
MAX_ROWS = 8000
ID_BYTES = 4096
LOOKUP_BYTES = 128 * 1024
PAGE_NODES = 100000
MARKER = "_clawmetry_content_withheld"
CELLS = ("payload", "mode", "approval")
COLS = ("span_id", "parent_span_id", "session_id", "runtime", "kind", "ts",
        "payload", "mode", "approval", "created_at")
_last_scan_warning = None


def _encoded(value):
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"),
                      allow_nan=False).encode("ascii")


def _bounded_structure(value):
    # Iterator frames keep auxiliary storage proportional to nesting depth.
    # Pushing all siblings retains large stacks before a later limit refuses.
    from itertools import chain
    stack = [(iter((value,)), 0)]
    count = chars = 0
    while stack:
        items, depth = stack[-1]
        try:
            item = next(items)
        except StopIteration:
            stack.pop()
            continue
        count += 1
        if count > 20000 or depth > 32:
            return False
        if isinstance(item, str):
            chars += len(item)
            if chars > ROW_BYTES:
                return False
        elif isinstance(item, dict):
            if len(item) > 10000:
                return False
            if any(not isinstance(key, str) for key in item):
                return False
            stack.append((chain.from_iterable(item.items()), depth + 1))
        elif isinstance(item, (list, tuple)):
            if len(item) > 10000:
                return False
            stack.append((iter(item), depth + 1))
        elif item is not None and not isinstance(item, (int, float, bool)):
            return False
    return True


def _withheld(reason):
    return {MARKER: [reason]}


def _key_count(value):
    # Called only after the bounded structure validator.
    stack = [value]
    count = 0
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            count += len(item)
            stack.extend(item.values())
        elif isinstance(item, (list, tuple)):
            stack.extend(item)
    return count


def _node_count(value):
    stack = [value]
    count = 0
    while stack:
        item = stack.pop()
        count += 1
        if isinstance(item, dict):
            count += len(item)
            stack.extend(item.values())
        elif isinstance(item, (list, tuple)):
            stack.extend(item)
    return count


def _json_structure_allowed(raw):
    """Reject object/depth amplification before json.loads allocates objects.

    Only structural ASCII outside quoted strings counts. JSON parsing still
    validates syntax; this lexer never claims malformed content is valid.
    """
    data = raw.encode("utf-8") if isinstance(raw, str) else raw
    if not isinstance(data, (bytes, bytearray)) or len(data) > ROW_BYTES:
        return False
    quoted = escaped = False
    depth = tokens = 0
    for char in data:
        if quoted:
            if escaped:
                escaped = False
            elif char == 92:
                escaped = True
            elif char == 34:
                quoted = False
            continue
        if char == 34:
            quoted = True
        elif char in (123, 91):
            depth += 1
            tokens += 1
        elif char in (125, 93):
            depth -= 1
        elif char in (44, 58):
            tokens += 1
        if depth > 32 or depth < 0 or tokens > 20000:
            return False
    return True


def _withheld_cells(kind, reason):
    return [_withheld(reason),
            _withheld(reason) if kind == "mode.changed" else None,
            _withheld(reason) if isinstance(kind, str) and kind.startswith("approval.") else None]


def _sanitize_cell(value):
    global _last_scan_warning
    if value is None:
        return None
    if not isinstance(value, dict) or not _bounded_structure(value):
        return _withheld("invalid_or_oversized_content")
    try:
        if len(_encoded(value)) > ROW_BYTES:
            return _withheld("content_byte_limit")
        from clawmetry.redaction import scrub_payload
        safe, reasons = scrub_payload(value)
        if not isinstance(safe, dict) or not _bounded_structure(safe):
            return _withheld("redaction_unavailable")
        if _key_count(safe) != _key_count(value):
            return _withheld("redacted_mapping_key_collision")
        if reasons:
            safe[MARKER] = sorted(set(reasons))
        if len(_encoded(safe)) > ROW_BYTES:
            return _withheld("content_byte_limit")
        return safe
    except Exception:  # noqa: BLE001 - any scanner/import failure must withhold content
        now = time.monotonic()
        if _last_scan_warning is None or now - _last_scan_warning >= 60:
            _last_scan_warning = now
            log.warning("Replay content withheld because privacy scanning was unavailable")
        return _withheld("redaction_unavailable")


def _decode_cell(raw):
    if raw is None:
        return None
    try:
        if not _json_structure_allowed(raw):
            return _withheld("stored_structure_limit")
        return _sanitize_cell(json.loads(raw))
    except (ValueError, TypeError, UnicodeError, RecursionError):
        return _withheld("invalid_stored_content")


def _identity(value, *, optional=False):
    if value is None and optional:
        return None
    if not isinstance(value, str) or not value or len(value) > ID_BYTES or len(value.encode("utf-8")) > ID_BYTES:
        raise ValueError("Replay identity is unavailable or exceeds the supported size")
    return value


def _lookup_ids(span_ids):
    if not isinstance(span_ids, list) or len(span_ids) > 5000:
        raise ValueError("Replay identity lookup exceeds one bounded page")
    ids = list(dict.fromkeys(_identity(value) for value in span_ids))
    if sum(len(value.encode("utf-8")) for value in ids) > LOOKUP_BYTES:
        raise ValueError("Replay identity lookup exceeds its byte budget")
    return ids


def _normalize(row):
    from clawmetry.replay_schema import validate
    if not isinstance(row, dict):
        return None
    try:
        # Validate fixed structural types before the permissive native schema.
        for key in ("span_id", "session_id", "runtime", "kind"):
            _identity(row.get(key))
        _identity(row.get("parent_span_id"), optional=True)
        if isinstance(row.get("ts"), bool) or not math.isfinite(float(row["ts"])):
            return None
        if validate(row):
            return None
        safe = {key: row.get(key) for key in COLS[:6]}
        safe["ts"] = float(row["ts"])
        for key in CELLS:
            safe[key] = _sanitize_cell(row.get(key))
        safe["payload"] = safe["payload"] or {}
        if len(_encoded(safe)) > ROW_BYTES:
            for key in CELLS:
                if safe[key] is not None:
                    safe[key] = _withheld("record_byte_limit")
        return safe
    except (KeyError, ValueError, TypeError, OverflowError, UnicodeError):
        return None


def _write_batch(store, batch):
    from clawmetry.local_store import _txn
    now = int(time.time() * 1000)
    values = [[row[key] for key in COLS[:6]] +
              [None if row[key] is None else _encoded(row[key]) for key in CELLS] + [now]
              for row in batch]
    with store._write_lock, _txn(store._conn):
        store._conn.executemany("""
            INSERT INTO replay_events (span_id,parent_span_id,session_id,runtime,kind,ts,
                payload,mode,approval,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT (span_id) DO UPDATE SET parent_span_id=excluded.parent_span_id,
                session_id=excluded.session_id,runtime=excluded.runtime,kind=excluded.kind,
                ts=excluded.ts,payload=excluded.payload,mode=excluded.mode,approval=excluded.approval
        """, values)
        for row in batch:
            if row["kind"] != "mode.changed":
                continue
            mode = row["mode"] or {}
            projected = [mode.get(key) if isinstance(mode.get(key), str) else None
                         for key in ("permission", "sandbox", "collaboration")]
            # Scrub before the established bounded mode projection.
            projected = [value[:64] if value else None for value in projected]
            store._conn.execute("""
                UPDATE sessions SET mode_permission=?, mode_sandbox=?,mode_collaboration=?,
                  mode_resolved_at=? WHERE session_id=? AND
                  (agent_type=? OR (agent_type='openclaw' AND starts_with(?,? || ':'))) AND
                  (mode_resolved_at IS NULL OR mode_resolved_at <= ?) AND
                  (mode_permission IS DISTINCT FROM ? OR mode_sandbox IS DISTINCT FROM ? OR
                   mode_collaboration IS DISTINCT FROM ? OR mode_resolved_at IS DISTINCT FROM ?)
            """, projected + [row["ts"], row["session_id"], row["runtime"], row["session_id"],
                               row["runtime"], row["ts"]] + projected + [row["ts"]])


def ingest_replay_events(store, rows):
    if store._read_only:
        raise RuntimeError("Replay ingestion requires the daemon writer")
    batch = []
    size = written = 0
    for row in rows:
        safe = _normalize(row)
        if safe is None:
            log.warning("Invalid replay record skipped without logging its content")
            continue
        width = len(_encoded(safe))
        if batch and (len(batch) >= 100 or size + width > PAGE_BYTES):
            _write_batch(store, batch)
            written += len(batch)
            batch, size = [], 0
        batch.append(safe)
        size += width
    if batch:
        _write_batch(store, batch)
        written += len(batch)
    return written


def _empty_page():
    return {"rows": [], "count": 0, "has_more": False, "next_cursor": None, "mode_before": None,
            "coverage": {"content_complete": True, "withheld_rows": 0,
                         "scope": "page", "byte_limit": PAGE_BYTES, "mode_context_complete": True}}


def query_replay_page(store, *, session_id, limit=2000, after_ts=None, after_span_id=None, span_ids=None):
    _identity(session_id)
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
        raise ValueError("Replay page size must be a nonnegative integer")
    limit = min(MAX_ROWS, limit)
    page = _empty_page()
    if limit == 0:
        return page
    if (after_ts is None) != (after_span_id is None):
        raise ValueError("Replay continuation needs both timestamp and span identity")
    params = [session_id]
    where = ""
    if after_ts is not None:
        _identity(after_span_id)
        try:
            if isinstance(after_ts, bool) or not math.isfinite(float(after_ts)):
                raise ValueError
        except (ValueError, TypeError, OverflowError):
            raise ValueError("Invalid replay continuation") from None
        where += " AND (ts > ? OR (ts = ? AND span_id > ?))"
        params.extend([float(after_ts), float(after_ts), after_span_id])
    if span_ids is not None:
        ids = _lookup_ids(span_ids)
        if not ids:
            return page
        where += " AND span_id IN (" + ",".join("?" for _ in ids) + ")"
        params.extend(ids)
    params.append(limit + 1)
    # Native size checks prevent oversized historical bodies/identities from
    # crossing the driver. Windowing caps total source bytes before fetching.
    # Only fixed clauses/placeholder counts compose SQL; every value is bound.
    sql = ("WITH candidates AS (\n"  # nosec B608
      """
        SELECT *, octet_length(encode(span_id))+coalesce(octet_length(encode(parent_span_id)),0)+
          octet_length(encode(session_id))+octet_length(encode(runtime))+octet_length(encode(kind)) AS meta_bytes,
          coalesce(octet_length(payload),0)+coalesce(octet_length(mode),0)+coalesce(octet_length(approval),0) AS body_bytes
        FROM replay_events WHERE session_id=?
    """ + where + """ ORDER BY ts,span_id LIMIT ?
      ), sized AS (
        SELECT *, row_number() OVER (ORDER BY ts,span_id) AS ordinal,
          count(*) OVER () AS candidate_count,
          sum(CASE WHEN body_bytes > 1048576 THEN 256 ELSE body_bytes END +
              least(meta_bytes,20480)+512) OVER (ORDER BY ts,span_id ROWS UNBOUNDED PRECEDING) AS used
        FROM candidates
      ) SELECT CASE WHEN meta_bytes <= 20480 THEN span_id ELSE NULL END,
          CASE WHEN meta_bytes <= 20480 THEN parent_span_id ELSE NULL END,
          CASE WHEN meta_bytes <= 20480 THEN session_id ELSE NULL END,
          CASE WHEN meta_bytes <= 20480 THEN runtime ELSE NULL END,
          CASE WHEN meta_bytes <= 20480 THEN kind ELSE NULL END, ts,
          CASE WHEN body_bytes <= 1048576 THEN payload ELSE NULL END,
          CASE WHEN body_bytes <= 1048576 THEN mode ELSE NULL END,
          CASE WHEN body_bytes <= 1048576 THEN approval ELSE NULL END,
          created_at, body_bytes > 1048576, meta_bytes > 20480,ordinal,candidate_count
        FROM sized WHERE used <= 4194304 ORDER BY ts,span_id
    """)
    generation = store._conn_generation
    cursor = store._conn.cursor()
    used = 64 * 1024
    consumed = candidates = nodes = 0
    try:
        cursor.execute("BEGIN TRANSACTION")
        cursor.execute(sql, params)
        while True:
            raw = cursor.fetchone()
            if raw is None:
                break
            if raw[11]:
                raise ValueError("A stored replay identity exceeds the supported byte size")
            row = dict(zip(COLS, raw[:10]))
            for key in COLS[:5]:
                _identity(row[key], optional=key == "parent_span_id")
            if raw[10]:
                row["payload"], row["mode"], row["approval"] = _withheld_cells(row["kind"], "stored_record_byte_limit")
            else:
                for key in CELLS:
                    row[key] = _decode_cell(row[key])
            source = (row["payload"] or {}).get("clawmetry.source_coverage", {})
            source_partial = isinstance(source, dict) and (
                source.get("payload_complete") is False or source.get("status") in ("partial", "withheld"))
            withheld = source_partial or any(isinstance(row[key], dict) and MARKER in row[key] for key in CELLS)
            row["content_complete"] = not withheld
            width = len(json.dumps(row, ensure_ascii=True, allow_nan=False).encode("ascii")) + 2
            # One pathological UTF8/escape expansion is withheld, then later
            # rows remain reachable. No oversized response is serialized.
            if width > PAGE_BYTES - 128 * 1024:
                for key in CELLS:
                    row[key] = _withheld("serialized_record_byte_limit") if row[key] is not None else None
                row["content_complete"] = False
                width = len(json.dumps(row, ensure_ascii=True, allow_nan=False).encode("ascii")) + 2
            candidates = int(raw[13])
            row_nodes = _node_count(row)
            if (len(page["rows"]) >= limit or used + width > PAGE_BYTES
                    or page["rows"] and nodes + row_nodes > PAGE_NODES):
                break
            page["rows"].append(row)
            used += width
            nodes += row_nodes
            consumed = int(raw[12])
            if not row["content_complete"]:
                page["coverage"]["content_complete"] = False
                page["coverage"]["withheld_rows"] += 1
        page["has_more"] = bool(consumed < candidates)
        if page["has_more"] and page["rows"]:
            last = page["rows"][-1]
            page["next_cursor"] = {"after_ts": last["ts"], "after_span_id": last["span_id"]}
        if generation != store._conn_generation:
            raise RuntimeError("Replay store changed during the page; retry")
        if page["rows"]:
            from clawmetry.replay_mode_context import read_mode_before
            before, complete = read_mode_before(cursor, session_id, page["rows"][0], _decode_cell)
            page["mode_before"] = before
            page["coverage"]["mode_context_complete"] = complete
            page["coverage"]["content_complete"] &= complete
        if generation != store._conn_generation:
            raise RuntimeError("Replay store changed during the page; retry")
        cursor.execute("COMMIT")
        page["count"] = len(page["rows"])
        return page
    finally:
        cursor.close()


def query_replay_presence(store, *, session_id, span_ids):
    _identity(session_id)
    ids = _lookup_ids(span_ids)
    if not ids:
        return []
    # The bounded placeholder count is structural; native identities are bound.
    query = "SELECT span_id FROM replay_events WHERE session_id=? AND span_id IN (" + ",".join("?" for _ in ids) + ") ORDER BY span_id"  # nosec B608
    return [row[0] for row in store._fetch(query, [session_id] + ids)]


def build_replay_page_tree(session_id, page, *, event_limit=MAX_ROWS):
    """Keep the grouped response within the same serialized byte budget.

    Grouping can repeat approval details. Count encoded chunks without
    constructing an oversized serialized tree; shrink a prefix if needed.
    """
    from clawmetry.replay_tree import _build_replay_tree
    rows = page["rows"]

    def build(count):
        kept = rows[:count]
        tree = _build_replay_tree(session_id, kept)
        from clawmetry.replay_mode_context import mode_chip
        mode = page.get("mode_before")
        complete = page.get("coverage", {}).get("mode_context_complete", True)
        for row in kept:
            if row.get("kind") == "mode.changed":
                mode, complete = mode_chip(row.get("mode"))
        tree["mode"] = mode
        more = count < len(rows) or bool(page.get("has_more"))
        tree.update(available=True, truncated=more, event_limit=event_limit,
                    has_more=more, next_cursor=None,
                    coverage={"scope": "page", "byte_limit": PAGE_BYTES,
                              "content_complete": complete and all(row.get("content_complete", False) for row in kept),
                              "mode_context_complete": complete,
                              "withheld_rows": sum(not row.get("content_complete", False) for row in kept)})
        if more and kept:
            tree["next_cursor"] = {"after_ts": kept[-1]["ts"], "after_span_id": kept[-1]["span_id"]}
        return tree

    def fits(tree):
        used = 0
        for chunk in json.JSONEncoder(ensure_ascii=True, allow_nan=False).iterencode(tree):
            used += len(chunk)
            if used > PAGE_BYTES - 1024:
                return False
        return True

    tree = build(len(rows))
    if fits(tree):
        return tree
    low, high = 0, len(rows)
    while low + 1 < high:
        mid = (low + high) // 2
        if fits(build(mid)):
            low = mid
        else:
            high = mid
    if low == 0 and rows:
        # A single greatly expanded legacy value must not block its tail.
        rows = [dict(rows[0])] + rows[1:]
        for key in CELLS:
            if rows[0].get(key) is not None:
                rows[0][key] = _withheld("grouped_record_byte_limit")
        rows[0]["content_complete"] = False
        low = 1
    tree = build(low)
    if not fits(tree):
        raise ValueError("Replay tree cannot fit its serialized byte budget")
    return tree


def repair_replay_content(store, *, cursor=None, limit=100):
    if store._read_only:
        raise RuntimeError("Replay repair requires the daemon writer")
    from clawmetry.redaction import _disabled
    if _disabled():
        return {"changed": 0, "cursor": cursor, "pending": True, "skipped": True}
    limit = max(1, min(100, int(limit)))
    position = -1 if cursor is None else int(cursor)
    with store._write_lock:
        # Only numeric locators and sizes cross this first boundary. A repair
        # transaction scans at most4MiB of actual content and100 records.
        rows = store._conn.execute("""
            SELECT rowid, coalesce(octet_length(payload),0)+
              coalesce(octet_length(mode),0)+coalesce(octet_length(approval),0)
            FROM replay_events WHERE rowid>? ORDER BY rowid LIMIT ?
        """, [position, limit + 1]).fetchall()
        changed = processed = used = 0
        store._conn.execute("BEGIN TRANSACTION")
        try:
            for locator, width in rows[:limit]:
                cost = min(int(width), ROW_BYTES)
                if processed and used + cost > PAGE_BYTES:
                    break
                raw = store._conn.execute("""
                    SELECT CASE WHEN ? <= 1048576 THEN payload ELSE NULL END,
                      CASE WHEN ? <= 1048576 THEN mode ELSE NULL END,
                      CASE WHEN ? <= 1048576 THEN approval ELSE NULL END
                      ,CASE WHEN octet_length(encode(kind)) <= 4096 THEN kind ELSE NULL END
                    FROM replay_events WHERE rowid=?
                """, [width, width, width, locator]).fetchone()
                if raw is None:
                    raise RuntimeError("Replay repair selection changed")
                safe = (_withheld_cells(raw[3], "stored_record_byte_limit") if width > ROW_BYTES
                        else [_decode_cell(value) for value in raw[:3]])
                blobs = [None if value is None else _encoded(value) for value in safe]
                if blobs != list(raw[:3]) or width > ROW_BYTES:
                    store._conn.execute("UPDATE replay_events SET payload=?,mode=?,approval=? WHERE rowid=?", blobs + [locator])
                    changed += 1
                if raw[3] == "mode.changed":
                    mode = safe[1] or {}
                    values = [mode.get(key) if isinstance(mode.get(key), str) else None
                              for key in ("permission", "sandbox", "collaboration")]
                    values = [value[:64] if value else None for value in values]
                    store._conn.execute("""
                        UPDATE sessions SET mode_permission=?,mode_sandbox=?,mode_collaboration=?,
                          mode_resolved_at=r.ts FROM replay_events r WHERE r.rowid=? AND
                          sessions.session_id=r.session_id AND isfinite(r.ts) AND
                          (sessions.agent_type=r.runtime OR (sessions.agent_type='openclaw'
                            AND starts_with(r.session_id,r.runtime || ':'))) AND
                          (sessions.mode_resolved_at IS NULL OR sessions.mode_resolved_at<=r.ts) AND
                          (sessions.mode_permission IS DISTINCT FROM ? OR sessions.mode_sandbox IS DISTINCT FROM ? OR
                           sessions.mode_collaboration IS DISTINCT FROM ? OR sessions.mode_resolved_at IS DISTINCT FROM r.ts)
                    """, values + [locator] + values)
                position = locator
                processed += 1
                used += cost
            store._conn.execute("COMMIT")
        except Exception:
            store._conn.execute("ROLLBACK")
            raise
        return {"changed": changed, "cursor": position, "pending": len(rows) > processed}
