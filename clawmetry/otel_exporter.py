"""
Outbound OTLP trace exporter for ClawMetry.

Exports completed sessions as OpenTelemetry GenAI spans to a configurable
remote endpoint (Datadog / Grafana / Honeycomb / any OTLP HTTP collector).

Activation (off by default):

* env ``CLAWMETRY_OTEL_EXPORT_ENDPOINT`` — dashboard process starts the
  exporter (``start_exporter()``, the historical path), OR
* config ``otlp_endpoint`` in ~/.clawmetry/config.json — the sync daemon
  starts it (``start_exporter(scope="config")``, the enterprise path for
  headless nodes).

The two scopes are disjoint on purpose: env activates only the dashboard's
exporter, the config key activates only the daemon's, so a machine running
both processes never double-exports. Headers/interval follow the same split
(env CLAWMETRY_OTEL_EXPORT_HEADERS / CLAWMETRY_OTEL_EXPORT_INTERVAL vs
config ``otlp_headers`` / ``otlp_export_interval``).

This export is IN ADDITION to ClawMetry's own ingest protocol — it mirrors
agent activity into a customer's Datadog/Grafana/Honeycomb without replacing
the ClawMetry dashboard.

No new dependencies — uses urllib.request (stdlib) and the DuckDB proxy
that is already wired for the dashboard process.

GenAI semantic conventions: https://opentelemetry.io/docs/specs/semconv/gen-ai/
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, NamedTuple

from clawmetry import otel_export_cursor as _cursor
from clawmetry import url_guard as _url_guard
from clawmetry.otlp_time import to_unix_nano

_EXPORT_ENDPOINT_ENV = "CLAWMETRY_OTEL_EXPORT_ENDPOINT"
_EXPORT_HEADERS_ENV = "CLAWMETRY_OTEL_EXPORT_HEADERS"
_EXPORT_INTERVAL_ENV = "CLAWMETRY_OTEL_EXPORT_INTERVAL"
_DEFAULT_INTERVAL_S = 60

_CONFIG_PATH = os.path.expanduser("~/.clawmetry/config.json")


def _config_get(key: str, default=None):
    """Best-effort read of one key from ~/.clawmetry/config.json."""
    try:
        with open(_CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data.get(key, default)
    except Exception:
        pass
    return default

_stats: dict[str, Any] = {
    "endpoint": "",
    "last_flush_at": None,
    "spans_sent": 0,
    "last_error": None,
    "events_exported": 0,
    "backlog_pending": False,
    "cursor_created_at": None,
    "cursor_saved": None,
    "pages_rejected": 0,
    "events_rejected": 0,
    "last_rejection": None,
}
_stats_lock = threading.Lock()
# Read position per destination. The initial backfill boundary stays in
# memory until a page advances the durable cursor.
_positions: dict[str, tuple] = {}
_watermark_lock = threading.Lock()


# ── OTLP attribute helpers ──────────────────────────────────────────────────

def _str_attr(key: str, value: str) -> dict:
    return {"key": key, "value": {"stringValue": str(value)}}


def _int_attr(key: str, value: int) -> dict:
    return {"key": key, "value": {"intValue": str(int(value))}}


def _dbl_attr(key: str, value: float) -> dict:
    return {"key": key, "value": {"doubleValue": float(value)}}


# ── Timestamp helpers ───────────────────────────────────────────────────────

def _safe_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            return None
        return int(value)
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _safe_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return num if math.isfinite(num) else None


def _sanitize_headers(headers: Any) -> dict[str, str]:
    if not isinstance(headers, dict):
        return {}
    clean: dict[str, str] = {}
    for k, v in headers.items():
        if not isinstance(k, str) or v is None:
            continue
        key = k.strip()
        if not key or "\r" in key or "\n" in key:
            continue
        val = str(v).strip()
        if "\r" in val or "\n" in val:
            continue
        clean[key] = val
    return clean


def _iso_to_nano(ts: Any) -> int:
    """Convert ISO-8601 string or numeric epoch to Unix nanoseconds; 0 on failure."""
    if not isinstance(ts, str):
        return to_unix_nano(ts) or 0
    raw = ts.strip()
    # An eight-digit string can be a compact calendar date (YYYYMMDD).
    if not (len(raw) == 8 and raw.isdigit()):
        nanos = to_unix_nano(raw)
        if nanos is not None:
            return nanos

    # Preserve the extra formats the push exporter accepted, such as
    # date-only ISO strings and epochs in scientific notation.
    try:
        iso = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc)
        return to_unix_nano(dt.isoformat()) or 0
    except (ValueError, OverflowError):
        try:
            return to_unix_nano(float(raw)) or 0
        except ValueError:
            return 0


# ── Span builder ───────────────────────────────────────────────────────────

def _trace_id(session_id: str) -> str:
    """Deterministic 16-byte trace id per session, so tool spans exported in
    later flushes still land in the same trace."""
    return hashlib.sha256(("cm-trace:" + session_id).encode()).hexdigest()[:32]


def _span_id(seed: str) -> str:
    return hashlib.sha256(("cm-span:" + seed).encode()).hexdigest()[:16]


def _session_to_span(session: dict[str, Any]) -> dict | None:
    """Build one OTLP span dict from a DuckDB session row."""
    if not isinstance(session, dict):
        return None
    raw_sid = session.get("session_id")
    sid = raw_sid.strip() if isinstance(raw_sid, str) else ""
    if not sid:
        return None

    raw_sys = session.get("agent_type")
    system = raw_sys.strip() if isinstance(raw_sys, str) and raw_sys.strip() else "openclaw"
    attrs = [
        _str_attr("gen_ai.system", system),
        _str_attr("gen_ai.operation.name", "invoke_agent"),
        _str_attr("session.id", sid),
    ]
    if session.get("agent_id"):
        attrs.append(_str_attr("gen_ai.agent.name", str(session["agent_id"])))
        attrs.append(_str_attr("agent.id", str(session["agent_id"])))
    if session.get("model"):
        attrs.append(_str_attr("gen_ai.request.model", str(session["model"])))
    token_count = _safe_int(session.get("token_count"))
    if token_count:
        attrs.append(_int_attr("gen_ai.usage.input_tokens", token_count))
    cost = _safe_float(session.get("cost_usd"))
    if cost:
        attrs.append(_dbl_attr("clawmetry.cost_usd", cost))
    event_count = _safe_int(session.get("event_count"))
    if event_count:
        attrs.append(_int_attr("clawmetry.event_count", event_count))

    start_ns = _iso_to_nano(session.get("started_at"))
    end_ns = _iso_to_nano(session.get("updated_at"))
    now_ns = int(time.time() * 1_000_000_000)
    if not start_ns:
        start_ns = end_ns or now_ns
    if not end_ns:
        end_ns = now_ns
    if end_ns < start_ns:
        end_ns = start_ns

    return {
        "traceId": _trace_id(sid),
        "spanId": _span_id(sid),
        "name": f"{system}.session",
        "kind": 2,  # SERVER
        "startTimeUnixNano": str(start_ns),
        "endTimeUnixNano": str(end_ns),
        "attributes": attrs,
        "status": {"code": 1},  # OK
    }


def _tool_event_to_span(event: dict[str, Any]) -> list[dict]:
    """Build child ``execute_tool`` spans from one tool-call event row.

    Uses clawmetry.detectors' shape-tolerant extractor — the same code the
    approvals watcher trusts — so all four tool-call payload shapes in the
    wild (top-level, family data.tool_calls[], v3 toolMetas[], content
    blocks) map correctly.
    """
    if not isinstance(event, dict):
        return []
    raw_sid = event.get("session_id")
    sid = raw_sid.strip() if isinstance(raw_sid, str) else ""
    if not sid:
        return []
    data = event.get("data")
    if isinstance(data, memoryview):
        data = data.tobytes()
    if isinstance(data, (bytes, bytearray)):
        try:
            data = json.loads(data.decode("utf-8", errors="replace"))
        except Exception:
            data = {}
    elif isinstance(data, str):
        try:
            data = json.loads(data)
        except Exception:
            data = {}
    if not isinstance(data, dict):
        data = {}
    try:
        from clawmetry.detectors import _iter_tool_calls_from_data
        calls = list(_iter_tool_calls_from_data(str(event.get("event_type") or ""), data))
    except Exception:
        calls = []
    if not calls:
        return []

    ts_ns = _iso_to_nano(event.get("ts")) or int(time.time() * 1_000_000_000)
    raw_sys = event.get("agent_type")
    system = raw_sys.strip() if isinstance(raw_sys, str) and raw_sys.strip() else "openclaw"
    spans = []
    for idx, call in enumerate(calls):
        name = ""
        if isinstance(call, dict):
            name = str(
                call.get("name") or call.get("tool") or call.get("tool_name") or ""
            )
        attrs = [
            _str_attr("gen_ai.system", system),
            _str_attr("gen_ai.operation.name", "execute_tool"),
            _str_attr("session.id", sid),
        ]
        if name:
            attrs.append(_str_attr("gen_ai.tool.name", name))
        spans.append(
            {
                "traceId": _trace_id(sid),
                "spanId": _span_id(f"{event.get('id')}:{idx}"),
                "parentSpanId": _span_id(sid),
                "name": f"execute_tool {name}".strip(),
                "kind": 1,  # INTERNAL
                "startTimeUnixNano": str(ts_ns),
                "endTimeUnixNano": str(ts_ns),
                "attributes": attrs,
                "status": {"code": 1},
            }
        )
    return spans


def _build_payload(spans: list[dict]) -> bytes:
    """Wrap spans in an OTLP resourceSpans envelope (JSON encoding)."""
    payload = {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        _str_attr("service.name", "clawmetry"),
                        _str_attr("telemetry.sdk.name", "clawmetry.otel_exporter"),
                    ]
                },
                "scopeSpans": [
                    {
                        "scope": {"name": "clawmetry.otel_exporter"},
                        "spans": spans,
                    }
                ],
            }
        ]
    }
    return json.dumps(payload, allow_nan=False).encode()


# ── Flush logic ─────────────────────────────────────────────────────────────

_PAGE_SIZE = 500
_MAX_PAGES_ENV = "CLAWMETRY_OTEL_EXPORT_MAX_PAGES"
_DEFAULT_MAX_PAGES = 20
_SETTLE_MS = 2000
_BACKFILL_ENV = "CLAWMETRY_OTEL_EXPORT_BACKFILL_HOURS"
_DEFAULT_BACKFILL_HOURS = 24.0
# A page the collector refuses with one of these will be refused again.
_PERMANENT_HTTP = (400, 413, 422)
_REJECT_AFTER = 3


class _PageRefused(RuntimeError):
    """The collector answered a page with a status that will not change."""


class _RefusedPage(NamedTuple):
    end: tuple[int, str]
    size: int
    attempts: int


_refusals: dict[str, _RefusedPage] = {}


def _cursor_key(scope: str, endpoint: str) -> str:
    """One position per destination per store file (a sample store or another
    ``CLAWMETRY_LOCAL_STORE_PATH`` must not move the real store's cursor)."""
    from clawmetry import local_store as _ls
    return _cursor.key(scope, endpoint, str(getattr(_ls, "DB_PATH", "")))


def _first_position() -> tuple:
    """Where a destination with no saved position starts.

    The last ``CLAWMETRY_OTEL_EXPORT_BACKFILL_HOURS`` (default 24) of ingest,
    or everything retained when that is ``all``. Starting at the oldest
    event by default would send a collector that bills per span the whole
    history the first time this version runs.
    """
    raw = str(os.environ.get(_BACKFILL_ENV, "")).strip().lower()
    if raw == "all":
        return _cursor.START
    try:
        hours = float(raw) if raw else _DEFAULT_BACKFILL_HOURS
    except ValueError:
        hours = _DEFAULT_BACKFILL_HOURS
    if not (0 <= hours < 1e6):
        hours = _DEFAULT_BACKFILL_HOURS
    return (max(int((time.time() - hours * 3600) * 1000), 0), "")


def _max_pages() -> int:
    try:
        return max(1, min(int(os.environ.get(_MAX_PAGES_ENV, _DEFAULT_MAX_PAGES)), 1000))
    except (TypeError, ValueError):
        return _DEFAULT_MAX_PAGES


def _post(endpoint: str, headers: dict, spans: list[dict]) -> None:
    """POST one payload; raises on an HTTP or connection error."""
    req = urllib.request.Request(
        endpoint,
        data=_build_payload(spans),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "User-Agent": "clawmetry-otel-exporter/1.0",
            **headers,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:  # nosec B310 - url_guard.is_http_url
            resp.read()
    except urllib.error.HTTPError as exc:
        kind = _PageRefused if exc.code in _PERMANENT_HTTP else RuntimeError
        raise kind(f"OTLP HTTP {exc.code}: {exc.reason}") from exc


def _page_spans(store, events: list[dict]) -> list[dict]:
    """Spans for one page: each touched session in full, then its tool calls."""
    valid_events = [e for e in events if isinstance(e, dict)]
    session_ids = sorted({
        e["session_id"].strip()
        for e in valid_events
        if isinstance(e.get("session_id"), str) and e["session_id"].strip()
    })
    spans: list[dict] = []
    if session_ids:
        # Whole-session rows: a ``since`` window here made the span carry only
        # the tokens and cost of the events after the watermark.
        raw_rows = store.query_sessions(session_ids=session_ids, limit=len(session_ids))
        rows = [r for r in raw_rows if isinstance(r, dict)] if isinstance(raw_rows, list) else []
        if not rows:
            # Events exist for these sessions, so an empty answer is a failed
            # read (the dashboard's proxy turns a daemon timeout into []).
            # Retry the page; sending it without its session spans would
            # leave the tool spans without a parent for good.
            raise RuntimeError("session rows unavailable for an export page")
        # The session row carries no agent type; take it from the session's
        # own events so the span is not labelled with the default system.
        systems = {
            e["session_id"].strip(): e["agent_type"].strip()
            for e in valid_events
            if isinstance(e.get("session_id"), str) and e["session_id"].strip()
            and isinstance(e.get("agent_type"), str) and e["agent_type"].strip()
        }
        for row in rows:
            raw_sid = row.get("session_id")
            sid_key = raw_sid.strip() if isinstance(raw_sid, str) else ""
            raw_rt = row.get("agent_type")
            has_rt = isinstance(raw_rt, str) and bool(raw_rt.strip())
            if not has_rt and sid_key and systems.get(sid_key):
                row = dict(row)
                row["agent_type"] = systems[sid_key]
            span = _session_to_span(row)
            if span is not None:
                spans.append(span)
    for ev in valid_events:
        try:
            spans.extend(_tool_event_to_span(ev))
        except Exception:
            continue
    return spans


def _flush_once(endpoint: str, headers: dict, scope: str = "env") -> int:
    """Export every stored event the collector has not accepted yet.

    Pages through the store in ingest order, oldest first, from a durable
    cursor (``clawmetry/otel_export_cursor.py``). The cursor moves only after
    the collector accepted a page, so a failed POST is retried from the same
    place and a restart continues instead of starting again. A destination
    with no saved position starts ``CLAWMETRY_OTEL_EXPORT_BACKFILL_HOURS``
    back (default 24, ``all`` for everything retained). A page the collector
    refuses with 400, 413 or 422 on three ticks running is given up and
    counted in ``pages_rejected`` / ``events_rejected``. At most
    ``CLAWMETRY_OTEL_EXPORT_MAX_PAGES`` pages per call keep a tick bounded;
    ``backlog_pending`` says when a tick stopped on that budget.

    Returns number of spans sent; raises on HTTP / connection errors.
    """
    # The endpoint is operator configuration, not a literal: start_exporter()
    # reads it from CLAWMETRY_OTEL_EXPORT_ENDPOINT or from the `otlp_endpoint`
    # key in ~/.clawmetry/config.json. `urlopen` also speaks file:// and
    # ftp://, and it serves a file:// URL even when the Request carries a
    # data= body -- so a `file:///...` destination would read that path and
    # report a successful export. Screened before the request is built, and
    # raised in the same shape as the HTTP failure below, so _export_loop
    # records it in _stats["last_error"] and /api/otel-status shows it.
    # See clawmetry/url_guard.py.
    if not _url_guard.is_http_url(endpoint):
        raise RuntimeError(
            "configured OTLP export endpoint is not an http(s) URL")

    cursor_key = _cursor_key(scope, endpoint)
    with _watermark_lock:
        position = _positions.get(cursor_key)
        # Only another permanent refusal on this tick continues the streak.
        retry = _refusals.pop(cursor_key, None)
    if position is None:
        position = _cursor.load(cursor_key) or _first_position()
        # An empty poll or a failed first POST must retry from the same
        # boundary. With zero backfill, a moving cutoff skips every settled row.
        with _watermark_lock:
            position = _positions.setdefault(cursor_key, position)

    # Use get_store() — in the dashboard process this returns _ProxyStore which
    # forwards the read to the daemon's local_server via HTTP, so we never
    # hold a DuckDB writer lock here.
    from clawmetry.local_store import get_store
    store = get_store(read_only=True)

    sent = 0
    pending = False
    budget = _max_pages()
    for page_no in range(budget):
        # A short page can grow between attempts. Keep later arrivals out
        # of the batch that may be skipped on its third refusal.
        limit = retry.size if retry else _PAGE_SIZE
        raw_events = store.query_events_ingest_page(
            after_created_at=position[0], after_id=position[1],
            limit=limit, settle_ms=_SETTLE_MS,
        )
        if raw_events is None:
            events = []
        elif isinstance(raw_events, list):
            events = raw_events
        else:
            raise RuntimeError("store returned an invalid export page")
        if not events:
            break
        last = events[-1]
        if not isinstance(last, dict):
            raise RuntimeError("store returned an export page without a cursor")
        created_at = _safe_int(last.get("created_at"))
        raw_id = last.get("id")
        ev_id = str(raw_id) if raw_id is not None else ""
        if created_at is None or not ev_id:
            raise RuntimeError("store returned an export page without a cursor")
        following = (created_at, ev_id)
        if following <= position:
            raise RuntimeError("store returned an export page that does not advance")
        spans = _page_spans(store, events)
        rejected = False
        if spans:
            try:
                _post(endpoint, headers, spans)
            except _PageRefused as exc:
                # Retention can replace rows even when the cursor has not moved.
                refusals = 1
                if retry and retry.end == following and retry.size == len(events):
                    refusals += retry.attempts
                if refusals < _REJECT_AFTER:
                    with _watermark_lock:
                        _refusals[cursor_key] = _RefusedPage(following, len(events), refusals)
                    with _stats_lock:
                        _stats["backlog_pending"] = True
                    raise
                with _stats_lock:
                    _stats["pages_rejected"] += 1
                    _stats["events_rejected"] += len(events)
                    _stats["last_rejection"] = str(exc)
                spans = []
                rejected = True
            except Exception:
                with _stats_lock:
                    _stats["backlog_pending"] = True
                raise
            sent += len(spans)
        retry = None
        position = following
        with _watermark_lock:
            _positions[cursor_key] = position
        saved = _cursor.save(cursor_key, position)
        with _stats_lock:
            if not rejected:
                _stats["events_exported"] += len(events)
            _stats["cursor_created_at"] = position[0]
            _stats["cursor_saved"] = saved
        if len(events) < limit:
            break
        pending = page_no == budget - 1
    with _stats_lock:
        _stats["backlog_pending"] = pending
    return sent


# ── Background loop ─────────────────────────────────────────────────────────

def _export_loop(endpoint: str, headers: dict, interval_s: int, scope: str = "env") -> None:
    while True:
        try:
            count = _flush_once(endpoint, headers, scope)
            with _stats_lock:
                _stats["last_flush_at"] = datetime.now(timezone.utc).isoformat()
                _stats["spans_sent"] += count
                _stats["last_error"] = None
        except Exception as exc:
            with _stats_lock:
                _stats["last_error"] = str(exc)
        time.sleep(interval_s)


# ── Public API ──────────────────────────────────────────────────────────────

def start_exporter(scope: str = "env") -> bool:
    """Start the OTLP export daemon thread. Returns True if started.

    ``scope`` picks the activation source (see module docstring — the split
    keeps a machine running both the dashboard and the daemon from
    double-exporting):

    * ``"env"``    — dashboard: CLAWMETRY_OTEL_EXPORT_ENDPOINT /
                     CLAWMETRY_OTEL_EXPORT_HEADERS (JSON dict) /
                     CLAWMETRY_OTEL_EXPORT_INTERVAL
    * ``"config"`` — sync daemon: ``otlp_endpoint`` / ``otlp_headers`` /
                     ``otlp_export_interval`` keys in ~/.clawmetry/config.json
    """
    if scope == "config":
        raw_ep = _config_get("otlp_endpoint")
        endpoint = raw_ep.strip() if isinstance(raw_ep, str) else ""
        headers = _sanitize_headers(_config_get("otlp_headers"))
        raw_interval = _config_get("otlp_export_interval", _DEFAULT_INTERVAL_S)
    else:
        endpoint = os.environ.get(_EXPORT_ENDPOINT_ENV, "").strip()
        raw_headers = os.environ.get(_EXPORT_HEADERS_ENV, "").strip()
        try:
            headers = _sanitize_headers(json.loads(raw_headers) if raw_headers else {})
        except Exception:
            headers = {}
        raw_interval = os.environ.get(_EXPORT_INTERVAL_ENV, _DEFAULT_INTERVAL_S)

    if not endpoint:
        return False

    parsed_interval = _safe_int(raw_interval)
    interval_s = max(5, parsed_interval) if parsed_interval is not None else _DEFAULT_INTERVAL_S

    with _stats_lock:
        _stats["endpoint"] = endpoint

    t = threading.Thread(
        target=_export_loop,
        args=(endpoint, headers, interval_s, scope),
        daemon=True,
        name="otel-exporter",
    )
    t.start()
    return True


def get_stats() -> dict:
    """Return export health stats for /api/otel-status."""
    with _stats_lock:
        return dict(_stats)
