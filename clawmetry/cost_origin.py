"""Track cost and token sources independently of arithmetic and financial basis."""
from __future__ import annotations

from collections import defaultdict

from clawmetry import cost_basis, provenance

REPORTED = "runtime_reported"
ESTIMATED = "estimated"
UNKNOWN = "unknown"
KINDS = (REPORTED, ESTIMATED, UNKNOWN)


def adapter_origin(status):
    if status == "exact":
        return REPORTED
    return ESTIMATED if status in ("derived", "tokens_only") else UNKNOWN


def recorded(value):
    return REPORTED if value is not None else None


# Compact store representation: three cost counts followed by three token
# counts, each in KINDS order. NULL in old buckets has no source evidence.
def counts(cost, tokens, cost_origin=None, usage_origin=None):
    result = [0] * 6
    if cost or tokens or cost_origin in KINDS[:2]:
        result[KINDS.index(cost_origin) if cost_origin in KINDS else 2] = 1
    if tokens or usage_origin in KINDS[:2]:
        result[3 + (KINDS.index(usage_origin) if usage_origin in KINDS else 2)] = 1
    return result


def add(target, values):
    for i, value in enumerate(values):
        target[i] += value
    return target


def row_counts(row):
    return row.get("origin_counts") or counts(
        row.get("cost_usd"), row.get("token_count", row.get("tokens")),
        row.get("cost_origin"), row.get("usage_origin"))


# Use the same deduped rows as SUM. Zeroed transcript companions do not
# contribute. A missing price on a token-bearing event means incomplete data.
def _sql_counts(field, active):
    return [
        f"count(*) FILTER (WHERE {field} = '{REPORTED}')",
        f"count(*) FILTER (WHERE {field} = '{ESTIMATED}')",
        f"count(*) FILTER (WHERE ({active}) AND coalesce({field}, '') NOT IN ('{REPORTED}', '{ESTIMATED}'))",
    ]


COUNT_SQL = "[" + ",".join(
    _sql_counts("cost_origin", "cost_usd <> 0 OR token_count <> 0")
    + _sql_counts("usage_origin", "token_count <> 0")) + "]"

# The lifetime summary takes the greater of session and event figures
# separately. Only use session evidence for the winning session amount.
SESSION_SQL = """
    list_concat(
        CASE WHEN s.cost_usd > coalesce(ev.cost, 0)
               OR (s.cost_usd = coalesce(ev.cost, 0) AND session_origin = 'runtime_reported')
             THEN [(session_origin = 'runtime_reported')::INT,
                   (session_origin = 'estimated')::INT,
                   (session_origin NOT IN ('runtime_reported','estimated'))::INT]
             ELSE coalesce(ev.origins[1:3], [0,0,0]) END,
        CASE WHEN s.total_tokens > coalesce(ev.tok, 0) THEN [0,0,1]
             ELSE coalesce(ev.origins[4:6], [0,0,0]) END
    )
"""
SUM_SQL = "[" + ",".join(f"sum(origins[{i}])" for i in range(1, 7)) + "]"

ROLLUP_SQL = """
    INSERT INTO rollup_runtime_daily AS r (day, runtime, tokens, cost_usd, origin_counts)
    VALUES (CAST(? AS DATE),?,?,?,?)
    ON CONFLICT (day, runtime) DO UPDATE SET
        tokens = r.tokens + excluded.tokens, cost_usd = r.cost_usd + excluded.cost_usd,
        origin_counts = CASE
            WHEN r.origin_counts IS NULL AND (r.cost_usd <> 0 OR r.tokens <> 0) THEN NULL
            ELSE list_transform(list_zip(coalesce(r.origin_counts, [0,0,0,0,0,0]),
                                         excluded.origin_counts), lambda x: x[1] + x[2])
        END
"""


def with_origin(entry, values):
    reported, estimated, missing = values
    origin = UNKNOWN
    if reported and estimated:
        origin = "mixed"
    elif not missing:
        origin = REPORTED if reported else ESTIMATED if estimated else UNKNOWN
    return dict(entry, origin=origin, inputs={**(entry.get("inputs") or {}), **dict(zip(KINDS, values))})


def figures(row, values, cost_key="cost_usd", token_key="tokens", templates=None):
    entries = templates or row.get("provenance", {})
    labels = {}
    if cost_key in row:
        entry = entries.get(cost_key) or cost_basis.published_rate(
            "sum of usage costs", "Usage records")
        labels[cost_key] = with_origin(entry, values[:3] if row[cost_key] is not None else [0] * 3)
    if token_key in row:
        entry = entries.get(token_key) or provenance.measured("sum of token counts", "Usage records")
        labels[token_key] = with_origin(entry, values[3:])
    return provenance.stamp(row, labels)


def breakdown(payload):
    total = [0] * 6
    entries = payload["provenance"]
    for row in payload.get("sessions", []):
        values = row.pop("origin_counts", None) or row_counts(row)
        add(total, values)
        figures(row, values, templates={"cost_usd": entries["sessions[].cost_usd"]})
    for row in payload.get("top10", []):
        if not provenance.entry_for(row, "cost_usd"):
            figures(row, row.pop("origin_counts", None) or row_counts(row),
                    templates={"cost_usd": entries["top10[].cost_usd"]})
    entries["total_cost_usd"] = with_origin(entries["total_cost_usd"], total[:3])
    return payload


def periods(payload, rows, starts, splits=(), runtime_rows=(), *, daily_tokens=None):
    days = defaultdict(lambda: [0] * 6)
    costs = defaultdict(float)
    tokens = defaultdict(int)
    for row in rows:
        day = row.get("day")
        if day:
            add(days[day], row_counts(row))
            costs[day] += float(row.get("cost_usd") or 0)
            tokens[day] += int(row.get("token_count") or 0)
    for split in splits:
        day = split.get("day")
        if not day:
            continue
        if daily_tokens is not None and daily_tokens.get(day, 0) != tokens[day]:
            # The local Usage route can replace the coarse count with a
            # split total, or remove sibling counts but retain a residual.
            chosen = int(daily_tokens.get(day, 0))
            split_total = (int(split.get("input_tokens") or 0) + int(split.get("output_tokens") or 0)
                           + int(split.get("independent_tokens") or 0)
                           - int(split.get("independent_input_output") or 0))
            days[day][3:] = row_counts(split)[3:]
            if chosen != split_total:
                days[day][5] += 1
        if costs[day] <= 0 and float(split.get("cost_usd") or 0) > 0:
            days[day][:3] = row_counts(split)[:3]
    entries = payload.get("provenance", {})
    entries.setdefault("days[].cost", entries.get("days[].cost_usd"))
    for row in payload.get("days", []):
        figures(row, days[row["date"]], "cost", templates={"cost": entries["days[].cost"]})
    _windows(payload, days, starts)
    for row in payload.get("sessions", []):
        if "origin_counts" in row:
            figures(row, row.pop("origin_counts"), "total_cost_usd", "total_tokens",
                    {"total_cost_usd": entries["sessions[].total_cost_usd"]})
    runtime_days = defaultdict(dict)
    for row in runtime_rows:
        if isinstance(row, dict) and row.get("day"):
            rt = str(row.get("runtime") or "").strip() or "openclaw"
            add(runtime_days[rt].setdefault(str(row["day"])[:10], [0] * 6), row_counts(row))
    for rt, bucket in payload.get("periodsByRuntime", {}).items():
        selected = {d: v for d, v in runtime_days[rt].items() if d <= starts[0]}
        _windows(bucket, selected, starts)
        for point in payload.get("byRuntime", {}).get(rt, []):
            figures(point, runtime_days[rt].get(point["day"], [0] * 6))
    return payload


def _windows(payload, days, starts):
    for key, start in zip(("today", "week", "month"), starts):
        values = [0] * 6
        for day, v in days.items():
            if day == start or (key != "today" and day > start):
                add(values, v)
        figures(payload, values, key + "Cost", key)


def runtime_summary(row, totals, windows=None):
    figures(row, row_counts(totals))
    for window in ("24h", "7d", "30d"):
        source = totals if window == "24h" else windows or {}
        figures(row, source.get("origins_" + window) or [0] * 6,
                "cost_" + window + "_usd", "tokens_" + window)
    return row


def openclaw_metrics(obj: dict) -> tuple:
    """Read reported metrics first. Price only missing costs (#2049)."""
    cost_usd = obj.get("cost_usd")
    if cost_usd is None:
        cost_usd = obj.get("costUsd")
    token_count = obj.get("token_count")
    if token_count is None:
        token_count = obj.get("tokens")
    model = obj.get("model")
    msg = obj.get("message")
    nested = isinstance(msg, dict)
    if nested and model is None:
        model = msg.get("model")
    # Compaction events carry usage outside the message (#3199).
    usage = (msg if nested else obj).get("usage")
    if isinstance(usage, dict):
        if token_count is None:
            total = usage.get("totalTokens")
            if total is None:
                total = usage.get("total_tokens")
            if total is not None:
                try:
                    token_count = int(total)
                except (TypeError, ValueError, OverflowError):
                    pass
        if cost_usd is None:
            value = usage.get("cost")
            if isinstance(value, dict):
                value = value.get("total") if value.get("total") is not None else value.get("total_usd")
            elif not nested and not isinstance(value, (int, float)):
                value = None
            if value is not None:
                try:
                    cost_usd = float(value)
                except (TypeError, ValueError, OverflowError):
                    pass
    origin = recorded(cost_usd)
    if cost_usd is None and model:
        u = usage if isinstance(usage, dict) else {}
        if not u and isinstance(obj.get("usage"), dict):
            u = obj["usage"]

        def _utok(*keys):
            for _k in keys:
                _v = u.get(_k)
                if _v is not None:
                    try:
                        return int(_v)
                    except (TypeError, ValueError):
                        pass
            return 0

        _in = _utok("input_tokens", "inputTokens", "prompt_tokens", "promptTokens", "input")
        _out = _utok("output_tokens", "outputTokens", "completion_tokens", "completionTokens", "output")
        _cr = _utok("cache_read_input_tokens", "cacheReadInputTokens", "cache_read_tokens", "cacheRead")
        _cw = _utok("cache_creation_input_tokens", "cacheCreationInputTokens", "cache_write_tokens", "cacheWrite")
        if _in or _out or _cr or _cw:
            try:
                from clawmetry.providers_pricing import estimate_event_cost_usd
                _derived = estimate_event_cost_usd(model, _in, _out, _cr, _cw)
                if _derived and _derived > 0:
                    cost_usd = _derived
                    origin = ESTIMATED
            except Exception:
                pass

    return cost_usd, token_count, model, origin


def accumulate(buckets, key, usage, tokens, cost, origins):
    values = [tokens, cost]
    if origins:
        values.extend(counts(usage["cost"], usage["tokens"],
                             usage.get("cost_origin"), usage.get("usage_origin")))
    add(buckets.setdefault(key, [0] * len(values)), values)


def spending(live, key, entry):
    inputs = (provenance.entry_for(live, key) or {}).get("inputs", {})
    return with_origin(entry, [inputs.get(kind, 0) for kind in KINDS])


def split_counts(bucket, payload):
    cost_origin, usage_origin = payload["extra"]
    add(bucket.setdefault("origin_counts", [0] * 6),
        counts(payload["cost_usd"], sum(payload["splits"].values()), cost_origin, usage_origin))


def split_evidence(data, row):
    if len(row) < 8:
        return None, None
    # A fallback read of the payload has no evidence from the column.
    return (row[6] if (row[5] or 0) > 0 or reported_zero(row) else None), row[7]


def reported_zero(row):
    return len(row) >= 8 and row[5] == 0 and row[6] == REPORTED


def token_source(total):
    return ESTIMATED if total is None else REPORTED


def transcript_tokens(values, event, amount):
    if amount:
        add(values, counts(None, amount, usage_origin=event.get("usage_origin")))
    return amount


def message_usage(message, event, tokens, cost):
    if tokens > 0:
        message.setdefault("tokens", tokens)
    if cost > 0 or event.get("cost_origin") == REPORTED:
        message["cost_usd"] = cost
    if "tokens" in message or "cost_usd" in message:
        figures(message, row_counts(event))


def fleet_counts(nodes):
    result = [0] * 6
    for node in nodes:
        cost = node["latest_metrics"].get("cost") or {}
        if not isinstance(cost, dict):
            result[2] += 1
            continue
        entry = provenance.entry_for(cost, "today_usd") or {}
        inputs = entry.get("inputs") or {}
        values = [inputs.get(k) for k in KINDS] if isinstance(inputs, dict) else []
        if cost.get("today_usd") is None:
            result[2] += 1
        elif values and all(type(v) is int and v >= 0 for v in values) and sum(values):
            add(result, values)
        else:
            source = entry.get("origin", cost.get("cost_origin"))
            values = counts(cost["today_usd"], None, source)
            if not any(values):
                values[2] = 1
            add(result, values)
            if not entry:
                figures(cost, values, "today_usd")
    return result


def local_node(summary, rows):
    values = [0] * 6
    for row in rows:
        add(values, row_counts(row))
    figures(summary, values, "cost_today_usd", "token_count_today")
    return values


def reported_cost(row):
    reported, estimated, missing = row_counts(row)[:3]
    return bool(reported and not estimated and not missing)


# A reconciliation can replace a pending amount while the batch is priced.
BACKFILL_SQL = """
    UPDATE events SET cost_usd = ?, cost_origin = 'estimated'
    WHERE id = ? AND (cost_usd IS NULL OR (cost_usd = 0 AND cost_origin IS NULL))
"""


def otlp_summary(existing, incoming):
    """An OTLP maximum cannot inherit evidence from the smaller figure."""
    entries = existing.get("provenance", {})
    for key in ("cost_usd", "tokens"):
        if key in entries and float(incoming.get(key) or 0) > float(existing.get(key) or 0):
            entries[key] = with_origin(entries[key], [0, 0, 1])


def period_entries(entries):
    """Fallbacks and older daemons lack source evidence for individual windows."""
    for key in ("today", "week", "month", "todayCost", "weekCost", "monthCost"):
        entries[key] = with_origin(entries[key], [0, 0, 0])
    return entries
