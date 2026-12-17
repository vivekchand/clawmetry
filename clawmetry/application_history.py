"""Bounded application history projections, independent of legacy sessions.

Only the daemon's existing store cursor reads data. The per-store immutable
snapshot cache is deliberately small; continuation never silently restarts.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import json
import math
import re
import secrets
import threading
import time
import weakref
from collections import OrderedDict

PROTOCOL = "application-history/1"
MAX_ROWS = 10000
MAX_BYTES = 8 * 1024 * 1024
MAX_SNAPSHOTS = 4
SNAPSHOT_TTL = 300
_CONVERSATION_KEYS = (
    "gen_ai.conversation.id", "traceloop.association.properties.thread_id",
    "session.id", "conversation.id", "openclaw.session_id", "session_id",
)
_REDACTED_CONVERSATION_RE = re.compile(
    r"\[(?:email|phone|card|iban|national_id|REDACTED[^\]]*|WITHHELD[^\]]*)\]", re.I
)
_CURSOR_RE = re.compile(r"[A-Za-z0-9_-]+={0,2}")
_caches = weakref.WeakKeyDictionary()
_caches_lock = threading.Lock()


def _finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) else None


def decode_span_content(value, *, allow_text=False):
    """Decode an already bounded, decompressed span field.

    Input/output storage accepts both raw UTF8 and JSON. Structured metadata
    remains JSON-only. Do not repair invalid UTF8 or strip observed text.
    Malformed JSON in an input/output field is still useful observed text,
    including JSON-looking strings altered by secret filtering.
    """
    if value is None:
        return None
    if isinstance(value, memoryview):
        raw = value.tobytes().decode("utf-8")
    elif isinstance(value, (bytes, bytearray)):
        raw = value.decode("utf-8")
    else:
        raw = value
    def finite_float(token):
        number = float(token)
        if not math.isfinite(number):
            raise ValueError("The recorded value is not a finite JSON number.")
        return number
    def reject_constant(token):
        raise ValueError("The recorded value is not a JSON number.")
    try:
        return json.loads(raw, parse_float=finite_float, parse_constant=reject_constant)
    except ValueError:
        if allow_text:
            return raw
        raise


def explicit_conversation(span, resource=None):
    """Return evidence, never the generated compatibility session fallback."""
    if not isinstance(span, dict):
        return None, None
    value = span.get("conversation_id")
    source = span.get("conversation_source")
    if (isinstance(value, str) and value.strip() and len(value) <= 1024
            and not _REDACTED_CONVERSATION_RE.search(value)
            and isinstance(source, str) and source.strip()):
        return value, source[:128]
    attrs = span.get("attributes")
    attrs = attrs if isinstance(attrs, dict) else {}
    res = resource if isinstance(resource, dict) else {}
    for key in _CONVERSATION_KEYS:
        for level, values in (("span", attrs), ("resource", res)):
            value = values.get(key)
            if isinstance(value, str) and value.strip() and len(value) <= 1024:
                # Legacy attributes may already have lost identity to redaction.
                # A shared placeholder cannot be used as a conversation key.
                if _REDACTED_CONVERSATION_RE.search(value):
                    continue
                return value, level + ":" + key
    return None, None


def validate_args(raw):
    """Strict storage-side validation, after decrypting remote arguments."""
    if not isinstance(raw, dict):
        raise ValueError("History needs an application and a date range.")
    app = raw.get("agent_type")
    if not isinstance(app, str) or not app.strip() or len(app) > 256:
        raise ValueError("Choose an application to view its history.")
    raw_view = raw.get("view")
    view = "traces" if raw_view is None or raw_view == "" else raw_view
    if not isinstance(view, str) or view not in ("traces", "sessions", "trace_detail", "span_detail", "costs"):
        raise ValueError("Choose Sessions or Traces.")
    bounds = []
    for key in ("since_ms", "until_ms"):
        value = raw.get(key)
        if isinstance(value, bool):
            raise ValueError("Choose a valid date range.")
        try:
            numeric = float(value)
            value = int(numeric)
        except (ValueError, TypeError, OverflowError):
            raise ValueError("Choose a valid date range.") from None
        if not math.isfinite(numeric) or numeric != value or not 0 <= value <= 8640000000000000:
            raise ValueError("Choose a valid date range.")
        bounds.append(value)
    if bounds[0] >= bounds[1]:
        raise ValueError("The end of the range must follow the start.")
    trace_id, span_id = raw.get("trace_id"), raw.get("span_id")
    for value in (trace_id, span_id):
        if value is not None and (not isinstance(value, str) or not value.strip() or len(value) > 256):
            raise ValueError("Choose a recorded request.")
    if view in ("trace_detail", "span_detail") and not trace_id:
        raise ValueError("Choose a recorded request.")
    if view == "span_detail" and not span_id:
        raise ValueError("Choose an operation in this request.")
    cid = raw.get("conversation_id")
    cursor = raw.get("cursor")
    for value, cap in ((cid, 1024), (cursor, 2048)):
        if value is not None and (not isinstance(value, str) or len(value) > cap):
            raise ValueError("Refresh this history view.")
    raw_limit = raw.get("limit")
    if raw_limit is None or raw_limit == "" or isinstance(raw_limit, bool) or raw_limit == 0:
        limit = 50
    else:
        try:
            limit = int(raw_limit)
        except (ValueError, TypeError, OverflowError):
            limit = 50
    result = dict(agent_type=app, view=view, since_ms=bounds[0], until_ms=bounds[1],
                conversation_id=cid or None, trace_id=trace_id, span_id=span_id, cursor=cursor or None, limit=max(1, min(100, limit)))
    if view == "costs":
        for key in ("model", "provider"):
            value = raw.get(key)
            if value is not None and (not isinstance(value, str) or len(value.encode("utf-8")) > 4096):
                raise ValueError("Choose a recorded model or provider.")
            result[key] = value or None
    return result


class _Snapshots:
    def __init__(self):
        self.lock = threading.Lock()  # also single-flights concurrent builds
        self.secret = secrets.token_bytes(32)
        self.entries = OrderedDict()

    def cursor(self, identity, offset, fingerprint):
        body = json.dumps([identity, offset, fingerprint], separators=(",", ":")).encode()
        mac = hmac.new(self.secret, body, hashlib.sha256).digest()
        return base64.urlsafe_b64encode(body + mac).decode().rstrip("=")

    def read_cursor(self, token, fingerprint):
        try:
            if not isinstance(token, str) or not _CURSOR_RE.fullmatch(token):
                return None
            padded = (token + "=" * (-len(token) % 4)).encode("ascii")
            data = base64.b64decode(padded, altchars=b"-_", validate=True)
            if len(data) < 32:
                return None
            body, mac = data[:-32], data[-32:]
            if not hmac.compare_digest(mac, hmac.new(self.secret, body, hashlib.sha256).digest()):
                return None
            identity, offset, fp = json.loads(body)
            if fp != fingerprint or type(offset) is not int or offset < 0:
                return None
            return identity, offset
        except (ValueError, TypeError, UnicodeError):
            return None


def _cache(store):
    with _caches_lock:
        if store not in _caches:
            _caches[store] = _Snapshots()
        return _caches[store]


# Shared by the writer bootstrap and affected-trace updates. Reads never group
# the raw span table. A revision changes whenever persisted span content changes.
TRACE_COLUMNS = ("agent_type", "trace_id", "title", "start_ts", "end_ts", "span_count",
    "cost_usd", "tokens_input", "tokens_output", "token_count", "error_count",
    "conversation_id", "conversation_conflict", "cost_recorded_spans",
    "tokens_recorded_spans", "model", "model_count")
TRACE_AGGREGATE = """
    SELECT agent_type, trace_id, arg_min(LEFT(name, 512), start_ts),
           MIN(start_ts), MAX(end_ts), COUNT(*), SUM(cost_usd),
           SUM(tokens_input), SUM(tokens_output), SUM(token_count),
           COUNT(*) FILTER (WHERE status = 'ERROR' OR status_code = 'ERROR'),
           CASE WHEN COUNT(DISTINCT conversation_id) = 1 THEN MAX(conversation_id) ELSE NULL END,
           COUNT(DISTINCT conversation_id) > 1, COUNT(cost_usd), COUNT(token_count),
           CASE WHEN COUNT(DISTINCT model) = 1 THEN MAX(LEFT(model, 256)) ELSE NULL END,
           COUNT(DISTINCT model), ?
    FROM spans
"""


def _read_traces(store, args):
    columns = TRACE_COLUMNS[1:]
    sql = """
        SELECT trace_id, title, start_ts, end_ts, span_count, cost_usd,
               tokens_input, tokens_output, token_count, error_count,
               conversation_id, conversation_conflict, cost_recorded_spans,
               tokens_recorded_spans, model, model_count
        FROM application_history_traces
        WHERE agent_type = ? AND start_ts >= ? AND start_ts < ?
              AND (? IS NULL OR conversation_id = ?)
        ORDER BY start_ts DESC, trace_id DESC LIMIT ?
    """
    rows = store._fetch(sql, [args["agent_type"], args["since_ms"] / 1000,
                              args["until_ms"] / 1000, args["conversation_id"],
                              args["conversation_id"], MAX_ROWS + 1])
    capped = len(rows) > MAX_ROWS
    traces = [dict(zip(columns, r)) for r in rows[:MAX_ROWS]]
    for trace in traces:
        start = _finite_number(trace.pop("start_ts"))
        end = _finite_number(trace.pop("end_ts"))
        trace["start_ms"] = round(start * 1000) if start is not None else 0
        trace["duration_ms"] = (
            max(0, round(end * 1000) - trace["start_ms"])
            if start is not None and end is not None else None
        )
        for key, val in trace.items():
            if isinstance(val, float) and not math.isfinite(val):
                trace[key] = None
    return traces, capped


def _sessions(traces):
    sessions = {}
    for trace in reversed(traces):
        if not isinstance(trace, dict):
            continue
        cid = trace.get("conversation_id")
        if not cid:
            continue
        raw_start = _finite_number(trace.get("start_ms"))
        start_ms = round(raw_start) if raw_start is not None else 0
        title = trace.get("title")
        row = sessions.setdefault(cid, dict(conversation_id=cid, title=title,
            start_ms=start_ms, last_ms=start_ms, trace_count=0,
            span_count=0, error_count=0, cost_usd=None, token_count=None))
        row["start_ms"] = min(row["start_ms"], start_ms)
        row["last_ms"] = max(row["last_ms"], start_ms)
        if (not isinstance(row["title"], str) or not row["title"].strip()) and isinstance(title, str) and title.strip():
            row["title"] = title
        for field in ("span_count", "error_count"):
            val = trace.get(field)
            if isinstance(val, int) and not isinstance(val, bool):
                row[field] += val
        row["trace_count"] += 1
        for field in ("cost_usd", "token_count"):
            val = _finite_number(trace.get(field))
            if val is not None:
                row[field] = (row[field] or 0) + val
    return sorted(sessions.values(), key=lambda r: (r["last_ms"], r["conversation_id"]), reverse=True)


def query_history(store, **raw):
    args = validate_args(raw)
    if args["view"] == "costs":
        from clawmetry.application_costs import query_costs
        return query_costs(store, args)
    if args["view"] in ("trace_detail", "span_detail"):
        return _detail(store, args)
    stable = {k: v for k, v in args.items() if k != "cursor"}
    fingerprint = hashlib.sha256(json.dumps(stable, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    cache = _cache(store)
    with cache.lock:
        now = time.time()
        for key in list(cache.entries):
            if cache.entries[key]["expires_at"] <= now:
                del cache.entries[key]
        offset = 0
        if args["cursor"]:
            decoded = cache.read_cursor(args["cursor"], fingerprint)
            entry = cache.entries.get(decoded[0]) if decoded else None
            if entry is None:
                return dict(protocol=PROTOCOL, items=[], refresh_required=True,
                            message="This history page has expired. Refresh to see the latest results.")
            identity, offset = decoded
        else:
            # Repeated active-view fetches share a 15-second immutable result.
            found = next(((k, v) for k, v in reversed(cache.entries.items())
                          if v["fingerprint"] == fingerprint and 0 <= now - v["created_at"] < 15), None)
            if found:
                identity, entry = found
            else:
                # Preparation flags advance monotonically. Capture them first
                # so an older row snapshot is never labeled newly complete.
                prepared = dict(store._fetch("SELECT key, value FROM application_history_state", []))
                traces, capped = _read_traces(store, args)
                items = _sessions(traces) if args["view"] == "sessions" else traces
                byte_capped = False
                used = 0
                bounded = []
                for item in items:
                    used += len(json.dumps(item, ensure_ascii=True, allow_nan=False).encode())
                    if used > MAX_BYTES:
                        byte_capped = True
                        break
                    bounded.append(item)
                identity = secrets.token_urlsafe(18)
                entry = dict(history_index_complete=prepared.get("trace_index_complete") == "1",
                             conversation_backfill_complete=prepared.get("conversation_backfill_complete") == "1",
                             items=bounded, created_at=now, as_of_ms=round(now * 1000), expires_at=now + SNAPSHOT_TTL,
                             fingerprint=fingerprint, truncated=capped or byte_capped,
                             ungrouped_traces=sum(not t["conversation_id"] for t in traces))
                cache.entries[identity] = entry
                while len(cache.entries) > MAX_SNAPSHOTS:
                    cache.entries.popitem(last=False)
        end = offset + args["limit"]
        result = dict(protocol=PROTOCOL, items=entry["items"][offset:end],
            total=len(entry["items"]), total_is_complete=(not entry["truncated"] and entry["history_index_complete"] and
                (not (args["view"] == "sessions" or args["conversation_id"]) or entry["conversation_backfill_complete"])), as_of_ms=entry["as_of_ms"],
            next_cursor=cache.cursor(identity, end, fingerprint) if end < len(entry["items"]) else None,
            truncated=entry["truncated"], ungrouped_traces=entry["ungrouped_traces"],
            period=dict(since_ms=args["since_ms"], until_ms=args["until_ms"], semantics="trace_start"),
            source="connected_node", totals_scope="selected_period", agent_type=args["agent_type"],
            view=args["view"], conversation_id=args["conversation_id"],
            conversation_backfill_complete=entry["conversation_backfill_complete"],
            history_index_complete=entry["history_index_complete"],
            message="Showing retained history on this node. Earlier or uncaptured requests may be unavailable.")
        return copy.deepcopy(result)


def _detail(store, args):
    fields = ("span_id", "trace_id", "parent_span_id", "agent_type", "agent_id", "node_id",
              "session_id", "service_name", "name", "kind", "status_code", "status_message",
              "status", "start_ts", "end_ts", "duration_ms", "duration_ns", "model", "tool_name",
              "cost_usd", "token_count", "tokens_input", "tokens_output", "semantic_kind")
    blobs = ("input", "output", "attributes", "events", "links", "source_metadata")
    # Header/tree reads never materialize content. The selected operation loads
    # its payload separately with a limit on stored AND decompressed bytes.
    with_content = args["view"] == "span_detail"
    bounded = {"name":512, "status_message":512, "model":256, "tool_name":256}
    columns = ",".join("LEFT(" + key + "," + str(bounded[key]) + ")" if key in bounded else key for key in fields)
    if with_content:
        columns += "," + ",".join("CASE WHEN OCTET_LENGTH(" + key + ") <= 65536 THEN " + key + " ELSE NULL END" for key in blobs)
        columns += "," + ",".join("OCTET_LENGTH(" + key + ") > 65536" for key in blobs)
    sql = "SELECT " + columns + " FROM spans WHERE agent_type=? AND trace_id=?"  # nosec B608 - columns are a fixed local tuple; all request values bind as parameters
    params = [args["agent_type"], args["trace_id"]]
    if with_content:
        sql += " AND span_id=?"
        params.append(args["span_id"])
    sql += " ORDER BY start_ts, span_id LIMIT ?"
    params.append(1 if with_content else 2001)
    keys = fields + (blobs + tuple(key + "_limited" for key in blobs) if with_content else ())
    rows = [dict(zip(keys, row)) for row in store._fetch(sql, params)]
    if with_content:
        from clawmetry import ccr
        for row in rows:
            for key in blobs:
                value = ccr.maybe_decompress(row[key], max_bytes=65536)
                limited = row.pop(key + "_limited", False) or (row[key] is not None and value is None)
                try:
                    row[key] = decode_span_content(value, allow_text=key in ("input", "output"))
                except (ValueError, TypeError, UnicodeError, RecursionError):
                    row[key] = None
                if limited:
                    row[key] = {"clawmetry.history.content_limited": True} if key == "attributes" else "[Unavailable: exceeds history content limit]"
        return dict(protocol=PROTOCOL, available=bool(rows), span=rows[0] if rows else None,
                    content_limit_bytes=65536, message="Large or withheld content may be unavailable.")
    summary_rows = store._fetch("SELECT " + ",".join(TRACE_COLUMNS) +  # nosec B608 - fixed constant columns
        " FROM application_history_traces WHERE agent_type=? AND trace_id=?", params[:2])
    full = dict(zip(TRACE_COLUMNS, summary_rows[0])) if summary_rows else None
    return format_trace_detail(rows[:2000], full, args["trace_id"],
                               coverage=dict(connected_node=True, truncated=len(rows)>2000, detail_is_current=True))


def format_trace_detail(rows, full, trace_id, *, coverage, now=None):
    """One renderer contract for connected reads and acknowledged archives.

    Callers supply bounded header rows. Content is loaded only for a selected
    operation, so normalized trees never duplicate captured request bodies.
    """
    from routes.tracing import _build_spans_from_store, _summarize_spans, _build_agent_graph
    spans, roots = _build_spans_from_store(rows)
    summary = _summarize_spans(trace_id, spans)
    if full:
        start = _finite_number(full.get("start_ts"))
        end = _finite_number(full.get("end_ts"))
        cost_usd = _finite_number(full.get("cost_usd"))
        summary.update(title=full["title"], agent_type=full["agent_type"], span_count=full["span_count"],
                       total_tokens=full["token_count"], total_cost_usd=cost_usd,
                       tokens_recorded=bool(full["tokens_recorded_spans"]), cost_recorded=bool(full["cost_recorded_spans"]),
                       model=full["model"], model_count=full["model_count"], error_count=full["error_count"],
                       start_ms=round(start * 1000) if start is not None else summary.get("start_ms", 0),
                       duration_ms=max(0, round((end - start) * 1000)) if start is not None and end is not None else None,
                       status="error" if full["error_count"] else "ok")
    ts_now = _finite_number(now)
    ts_now = time.time() if ts_now is None else ts_now
    return dict(protocol=PROTOCOL, available=bool(rows), trace_id=trace_id, summary=summary,
                spans=spans, root_span_ids=roots, agent_graph=_build_agent_graph(spans), source="spans",
                coverage=dict(coverage), as_of_ms=round(ts_now * 1000))


def invalidate_history(store):
    """Privacy rewrites invalidate even immutable pages, after releasing the writer lock."""
    with _caches_lock:
        cache = _caches.get(store)
    if cache is not None:
        with cache.lock:
            cache.entries.clear()
