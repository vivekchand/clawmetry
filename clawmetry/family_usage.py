"""Reconcile derived family-runtime usage without changing transcript identity.

Transcript delivery is append-only. Session usage is a changing measurement:
the next $12 lifetime estimate replaces $10, it does not add another $12.
Only the daemon calls this module, using its existing DuckDB writer handle.
"""
from __future__ import annotations

import math

from clawmetry import cost_origin as origin


def _extra(row) -> dict:
    if not isinstance(row, dict):
        return {}
    data = row.get("data")
    if not isinstance(data, dict):
        return {}
    extra = data.get("extra")
    return extra if isinstance(extra, dict) else {}


def _nonneg_float(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) and num >= 0 else None


def _nonneg_int(value) -> int:
    if value is None or isinstance(value, bool):
        return 0
    try:
        if isinstance(value, float) and not math.isfinite(value):
            return 0
        num = int(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    return num if num > 0 else 0


def allocate_usage(rows, session):
    """Prefer timestamped native usage; retain the legacy session fallback."""
    if not rows:
        return
    for row in rows:
        row["usage_origin"] = origin.REPORTED if _nonneg_int(row.get("token_count")) else None
        row["cost_origin"] = None
    native = [r for r in rows if _extra(r).get("usageBasis") == "per_call"]
    if native:
        for row in rows:
            extra = _extra(row)
            # Native usage rows own the cost. Transcript rows must not also
            # receive the session total (including old terminal allocations).
            if extra.get("usageBasis") == "per_call":
                raw_cost = extra.get("costUsd", 0.0)
                row["cost_usd"] = None if raw_cost is None else _nonneg_float(raw_cost)
                if extra.get("costUsd") is not None and row["cost_usd"] is not None:
                    status = extra.get("costStatus", getattr(session, "cost_status", None))
                    row["cost_origin"] = (origin.ESTIMATED if status in ("derived", "tokens_only")
                                          else origin.REPORTED)
                raw_model = extra.get("model")
                row["model"] = raw_model if isinstance(raw_model, str) and raw_model else None
            else:
                row["cost_usd"] = 0.0
                row["token_count"] = 0
                row["usage_origin"] = None
        return
    cost = _nonneg_float(getattr(session, "cost_usd", None))
    if cost is None:
        return
    counts = [_nonneg_int(r.get("token_count")) for r in rows]
    total = sum(counts)
    if total:
        for row, count in zip(rows, counts):
            row["cost_origin"] = origin.ESTIMATED if count else None
            row["cost_usd"] = round(cost * count / total, 8)
    else:
        for row in rows:
            row["cost_usd"] = 0.0
        rows[-1]["cost_usd"] = cost
        rows[-1]["cost_origin"] = origin.ESTIMATED
        rows[-1]["token_count"] = _nonneg_int(getattr(session, "total_tokens", 0))
        rows[-1]["usage_origin"] = origin.ESTIMATED if rows[-1]["token_count"] else None


def reconcile(store, session_id, rows):
    """Replace derived metrics and adjust affected rollups in one transaction.

    The indexed session read is bounded by this session, and only changed
    metric cells are written. Neither transcript data nor any field covered
    by the integrity chain is altered. A failed transaction leaves the old
    metrics and rollups together, and the caller retries before its watermark.
    """
    from clawmetry import local_store as ls

    if store._read_only:
        raise RuntimeError("family usage reconciliation requires the daemon writer")
    if not session_id or ":" not in session_id:
        raise ValueError("family usage requires a namespaced session")
    rows = list(rows) if rows is not None else []
    if any(not isinstance(r, dict) or r.get("session_id") != session_id for r in rows):
        raise ValueError("family usage rows must belong to the selected session")
    if not rows:
        return 0
    wanted = {r["id"]: ls._extract_event_usage(r) for r in rows}
    # Drain queued transcript inserts before reading their existing metrics.
    # _flush_lock serializes this with the background flusher; _write_lock
    # prevents reads from seeing corrected events with stale rollups.
    with store._flush_lock:
        store._flush_now_locked()
        with store._write_lock:
            existing = store._conn.execute(
                "SELECT id, agent_type, session_id, ts, cost_usd, token_count, model, event_type, cost_origin, usage_origin "
                "FROM events WHERE session_id = ?", [session_id],
            ).fetchall()
            # Fetch blobs only for split/model corrections. A normal sync
            # reads a narrow metric projection, never every transcript body.
            split_ids = [row[0] for row in existing
                if (row[0] in wanted and wanted[row[0]]["model"] != row[6])
                or (row[7] == "usage" and row[0] in wanted and
                    (wanted[row[0]]["cost"], wanted[row[0]]["tokens"]) != (row[4], row[5]))
                or (row[7] == "usage" and row[0] not in wanted and (row[4] or row[5] or row[6]))]
            blobs = {}
            for offset in range(0, len(split_ids), 200):
                ids = split_ids[offset:offset + 200]
                blobs.update(store._conn.execute(
                    "SELECT id, data FROM events WHERE id IN (" +
                    ",".join("?" for _ in ids) + ")", ids).fetchall())  # nosec B608 - IN list is generated ? placeholders, one per id; the ids themselves are bound
            changes = []
            before, after = [], []
            for eid, atype, sid, ts, cost, tokens, model, event_type, co, uo in existing:
                desired = wanted.get(eid)
                if desired is None and event_type == "usage":
                    # Native records supersede legacy snapshots. Keep the
                    # immutable row but retire its old derived allocation.
                    desired = {"cost": 0.0, "tokens": 0, "model": None}
                if desired is None:
                    continue
                new = (desired["cost"], desired["tokens"], desired["model"],
                       desired.get("cost_origin"), desired.get("usage_origin"))
                if new[0] is not None and _nonneg_float(new[0]) is None:
                    raise ValueError("family usage cost must be finite and non-negative")
                if new[1] is not None and (
                    isinstance(new[1], bool)
                    or not isinstance(new[1], int)
                    or new[1] < 0
                ):
                    raise ValueError("family usage tokens must be non-negative")
                if new == (cost, tokens, model, co, uo):
                    continue
                changes.append((eid, *new))
                event = {"agent_type": atype, "session_id": sid, "ts": ts}
                if new[:3] == (cost, tokens, model):
                    # Only the evidence changed. Skip model deltas entirely:
                    # no split blob was fetched for this row.
                    metrics = dict(cost=cost, tokens=tokens, model=None)
                    before.append((event, dict(metrics, cost_origin=co, usage_origin=uo)))
                    after.append((event, dict(metrics, cost_origin=new[3], usage_origin=new[4])))
                    continue
                # An immutable usage row can be retired and restored. Its
                # effective splits must change along with its total tokens.
                splits = {"tokens_in": 0, "tokens_out": 0, "cache_read": 0, "cache_write": 0}
                retired = event_type == "usage" and desired["tokens"] == 0 and desired["cost"] == 0
                if model != new[2] or event_type == "usage":
                    decoded = ls._decode_data_blob_rows([(blobs.get(eid),)], ["data"])[0]
                    splits.update(ls._extract_event_usage(dict(decoded, cost_usd=cost,
                        token_count=tokens, model=model, event_type=event_type)))
                before.append((event, dict(splits, cost=cost, tokens=tokens, model=model, cost_origin=co, usage_origin=uo)))
                after_splits = ({"tokens_in": 0, "tokens_out": 0, "cache_read": 0, "cache_write": 0}
                                if retired else splits)
                if event_type == "usage" and not retired:
                    after_splits = {key: desired[key] for key in
                        ("tokens_in", "tokens_out", "cache_read", "cache_write")}
                after.append((event, dict(after_splits, cost=new[0], tokens=new[1], model=new[2],
                                          cost_origin=new[3], usage_origin=new[4])))
            if not changes:
                ls.invalidate_aggregate_cache()
                return 0
            old_m, old_r = ls._rollup_deltas(before, origins=True)
            new_m, new_r = ls._rollup_deltas(after, origins=True)
            for old, new in ((old_m, new_m), (old_r, new_r)):
                for key, vals in old.items():
                    dst = new.setdefault(key, [0] * len(vals))
                    for i, value in enumerate(vals):
                        dst[i] -= value
            with ls._txn(store._conn):
                for offset in range(0, len(changes), 200):
                    chunk = changes[offset:offset + 200]
                    store._conn.execute(
                        "UPDATE events SET cost_usd = CAST(v.cost AS DOUBLE), "
                        "token_count = CAST(v.tokens AS BIGINT), model = v.model, "
                        "cost_origin = v.co, usage_origin = v.uo "
                        "FROM (VALUES " + ",".join("(?,?,?,?,?,?)" for _ in chunk) +  # nosec B608 - VALUES tuples are generated ? placeholders, one per chunk row; every value is bound
                        ") AS v(id, cost, tokens, model, co, uo) WHERE events.id = v.id",
                        [value for change in chunk for value in change],
                    )
                store._apply_rollup_deltas_locked(new_m, new_r)
                store._record_event_changes_locked([change[0] for change in changes])
    ls.invalidate_aggregate_cache()
    return len(changes)
