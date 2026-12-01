"""Bounded connected Costs snapshots. Never read prompt or output payloads."""
from __future__ import annotations

import copy
import hashlib
import json
import secrets
import time
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal, localcontext

from clawmetry.application_accounting import validate_operation
from clawmetry.application_history import _cache, MAX_SNAPSHOTS, SNAPSHOT_TTL, PROTOCOL

MAX_OPERATIONS = 10000
MAX_METADATA_BYTES = 8 * 1024 * 1024
USAGE_FIELDS = ("input", "output", "cache_read", "cache_write", "reasoning", "derived_total")


def _known(cell):
    return cell["value"] if cell["state"] == "known" else None


def _totals(rows):
    result = {"operations": len(rows)}
    for key in USAGE_FIELDS:
        known = [int(row["usage"][key]["value"]) for row in rows if row["usage"][key]["state"] == "known"]
        result[key] = str(sum(known)) if known else None
        result[key + "_known"] = len(known)
    with localcontext() as context:
        context.prec = 200
        amounts = [Decimal(row["reported_usd"]["value"]) for row in rows if row["reported_usd"]["state"] == "known"]
        result["reported_usd"] = format(sum(amounts), "f") if amounts else None
    result["money_known"] = len(amounts)
    result["money_missing"] = len(rows) - len(amounts)
    result["usage_missing"] = sum(row["usage"]["derived_total"]["state"] != "known" for row in rows)
    result["status_known"] = sum(row["reported_error"]["state"] == "known" for row in rows)
    result["reported_errors"] = sum(row["reported_error"]["value"] == "1" for row in rows)
    return result


def _capture(store, args):
    # Select scalar headers first. The byte budget applies BEFORE any BLOB
    # materializes. Hold the existing writer lock across headers, bodies and
    # revision, then release before bounded validation/aggregation.
    with store._write_lock:
        app = store._conn.execute("SELECT service_name, namespace, activated_ms, revision FROM application_costs_apps WHERE app_id=?", [args["agent_type"]]).fetchone()
        headers = store._conn.execute("""
            SELECT span_id, custom_operation_bytes FROM spans
            WHERE agent_type=? AND ((start_ts >= ? AND start_ts < ?) OR start_ts=0)
            AND custom_operation_bytes IS NOT NULL
            ORDER BY start_ts DESC, span_id LIMIT ?
        """, [args["agent_type"], max(0, args["since_ms"] / 1000 - 1), args["until_ms"] / 1000 + 1, MAX_OPERATIONS + 1]).fetchall()
        partial = len(headers) > MAX_OPERATIONS
        ids, used = [], 0
        for sid, length in headers[:MAX_OPERATIONS]:
            if length is None or length < 1 or length > 32768 or used + length > MAX_METADATA_BYTES:
                partial = True
                break
            ids.append(sid)
            used += length
        bodies = []
        for offset in range(0, len(ids), 500):
            chunk = ids[offset:offset + 500]
            bodies.extend(store._conn.execute(
                "SELECT custom_operation FROM spans WHERE span_id IN (" + ",".join("?" for _ in chunk) + ")", chunk).fetchall())  # nosec B608 - placeholder count only
    rows, invalid_times, invalid_records, uncertain_operations = [], 0, 0, 0
    for (body,) in bodies:
        try:
            row = validate_operation(json.loads(body))
        except (ValueError, TypeError, UnicodeError):
            invalid_records += 1
            continue
        if not row["eligible"]:
            if any(row[key]["state"] in ("invalid", "conflict") for key in ("operation_evidence", "openinference_kind")):
                uncertain_operations += 1
            continue
        start = _known(row["start_ns"])
        if start is None:
            invalid_times += 1
            continue
        if not args["since_ms"] * 1000000 <= int(start) < args["until_ms"] * 1000000:
            continue
        model = next((_known(row["models"][key]) for key in ("response_model", "requested_model", "model") if _known(row["models"][key]) is not None), None)
        provider = _known(row["models"]["provider"])
        if args["model"] and args["model"] != model or args["provider"] and args["provider"] != provider or args["conversation_id"] and args["conversation_id"] != row["conversation_id"]:
            continue
        row["display_model"], row["display_provider"] = model, provider
        rows.append(row)
    rows.sort(key=lambda row: (int(row["start_ns"]["value"]), row["span_id"]), reverse=True)
    groups, days = defaultdict(list), defaultdict(list)
    for row in rows:
        groups[(row["display_model"], row["display_provider"])].append(row)
        day = datetime.fromtimestamp(int(row["start_ns"]["value"]) // 1000000000, timezone.utc).date().isoformat()
        days[day].append(row)
    models = [dict(model=key[0], provider=key[1], **_totals(values)) for key, values in groups.items()]
    models.sort(key=lambda row: (Decimal(row["reported_usd"] or "0"), row["operations"]), reverse=True)
    operations = [{key: row[key] for key in ("span_id", "trace_id", "conversation_id", "start_ns", "duration_ns", "reported_error", "operation", "models", "usage", "reported_usd", "flags")} for row in rows]
    return dict(items=operations, totals=_totals(rows), models=models[:200], model_rows_limited=len(models) > 200,
        daily=[dict(day=key, **_totals(days[key])) for key in sorted(days)],
        truncated=partial, invalid_times=invalid_times, invalid_records=invalid_records,
        uncertain_operations=uncertain_operations,
        metadata_bytes=used, candidates=len(headers), revision=app[3] if app else None,
        application=dict(service_name=app[0], namespace=app[1]) if app else None,
        activated_ms=app[2] if app else None)


def query_costs(store, args):
    stable = {key: value for key, value in args.items() if key != "cursor"}
    fingerprint = hashlib.sha256(json.dumps(stable, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    cache, now = _cache(store), time.time()
    with cache.lock:
        for key in list(cache.entries):
            if cache.entries[key]["expires_at"] <= now:
                del cache.entries[key]
        offset = 0
        if args["cursor"]:
            decoded = cache.read_cursor(args["cursor"], fingerprint)
            entry = cache.entries.get(decoded[0]) if decoded else None
            if entry is None:
                return dict(protocol=PROTOCOL, items=[], refresh_required=True, message="This Costs page has expired. Refresh to see the latest results.")
            identity, offset = decoded
        else:
            found = next(((key, value) for key, value in reversed(cache.entries.items()) if value["fingerprint"] == fingerprint and now - value["as_of_ms"] / 1000 < 15), None)
            if found:
                identity, entry = found
            else:
                identity = secrets.token_urlsafe(18)
                entry = dict(_capture(store, args), fingerprint=fingerprint, as_of_ms=round(now * 1000), expires_at=now + SNAPSHOT_TTL)
                cache.entries[identity] = entry
                while len(cache.entries) > MAX_SNAPSHOTS:
                    cache.entries.popitem(last=False)
        end = offset + args["limit"]
        result = {key: value for key, value in entry.items() if key not in ("items", "fingerprint", "expires_at")}
        result.update(protocol=PROTOCOL, view="costs", agent_type=args["agent_type"],
            items=entry["items"][offset:end], total=len(entry["items"]),
            available=entry["activated_ms"] is not None,
            total_is_complete=not entry["truncated"] and not entry["invalid_records"] and not entry["invalid_times"] and not entry["uncertain_operations"] and entry["activated_ms"] is not None and args["since_ms"] >= entry["activated_ms"],
            next_cursor=cache.cursor(identity, end, fingerprint) if end < len(entry["items"]) else None,
            source="connected_node", totals_scope="selected_period", money_basis="producer_reported_usd",
            period=dict(since_ms=args["since_ms"], until_ms=args["until_ms"], semantics="operation_start", timezone="UTC"),
            filters={key: args[key] for key in ("model", "provider", "conversation_id")},
            message="Reported costs cover new captured model calls. Earlier records may have no validated usage. Costs are not an invoice.")
        if not result["available"]:
            result["message"] = "Validated model usage is not available for this application yet. Update the collector and use the versioned application integration example. Earlier trace records do not establish zero usage."
        return copy.deepcopy(result)
