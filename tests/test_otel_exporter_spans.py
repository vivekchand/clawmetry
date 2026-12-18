"""OTLP exporter emits well-formed GenAI spans (clawmetry/otel_exporter.py).

Uses an in-memory OTLP collector (stdlib HTTP server capturing request
bodies) plus a fake store — no DuckDB, no network beyond localhost.
"""
import http.server
import json
import threading

import pytest

from clawmetry import otel_exporter as oe


class _Collector:
    """Minimal in-memory OTLP/HTTP collector."""

    def __init__(self):
        self.payloads = []
        collector = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", 0))
                collector.payloads.append(json.loads(self.rfile.read(length)))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *a):
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def endpoint(self):
        return f"http://127.0.0.1:{self.server.server_port}/v1/traces"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class _FakeStore:
    def __init__(self, sessions, events):
        self._sessions = sessions
        self._events = events

    def query_sessions(self, **kwargs):
        return self._sessions

    def query_events_ingest_page(self, after_created_at=0, after_id="", **kwargs):
        rows = [dict(e, created_at=i + 1) for i, e in enumerate(self._events)]
        return [r for r in rows if (r["created_at"], r["id"]) > (after_created_at, after_id)]


SESSION = {
    "session_id": "sess-1",
    "agent_type": "claude_code",
    "agent_id": "main",
    "model": "claude-sonnet-5",
    "token_count": 1234,
    "cost_usd": 0.42,
    "event_count": 7,
    "started_at": "2026-07-30T10:00:00+00:00",
    "updated_at": "2026-07-30T10:05:00+00:00",
}

TOOL_EVENT = {
    "id": "ev-1",
    "session_id": "sess-1",
    "agent_type": "claude_code",
    "event_type": "tool_call",
    "ts": "2026-07-30T10:01:00+00:00",
    "data": {"tool_calls": [{"name": "Bash", "args": {"command": "ls"}}]},
}


@pytest.fixture
def collector():
    c = _Collector()
    yield c
    c.close()


@pytest.fixture
def wired(monkeypatch, collector, tmp_path):
    import clawmetry.local_store as ls

    store = _FakeStore([SESSION], [TOOL_EVENT])
    monkeypatch.setattr(ls, "get_store", lambda **kw: store)
    monkeypatch.setenv("CLAWMETRY_HOME", str(tmp_path))
    monkeypatch.setattr(oe, "_positions", {})
    # The fake store numbers its rows 1, 2, ...: far older than the default
    # one-day first-run window.
    monkeypatch.setenv("CLAWMETRY_OTEL_EXPORT_BACKFILL_HOURS", "all")
    return collector


def _attrs(span):
    return {a["key"]: a["value"] for a in span["attributes"]}


def test_flush_emits_wellformed_spans(wired):
    sent = oe._flush_once(wired.endpoint, {"X-Test": "1"})
    assert sent == 2  # 1 session span + 1 tool span

    assert len(wired.payloads) == 1
    payload = wired.payloads[0]
    resource_spans = payload["resourceSpans"]
    resource_attrs = {
        a["key"]: a["value"] for a in resource_spans[0]["resource"]["attributes"]
    }
    assert resource_attrs["service.name"] == {"stringValue": "clawmetry"}

    spans = resource_spans[0]["scopeSpans"][0]["spans"]
    assert len(spans) == 2
    session_span = next(s for s in spans if s["name"] == "claude_code.session")
    tool_span = next(s for s in spans if s["name"] == "execute_tool Bash")

    # Well-formed ids (hex, OTLP sizes) and a real time range.
    assert len(session_span["traceId"]) == 32
    assert len(session_span["spanId"]) == 16
    int(session_span["traceId"], 16)
    assert int(session_span["endTimeUnixNano"]) > int(
        session_span["startTimeUnixNano"]
    )

    attrs = _attrs(session_span)
    assert attrs["gen_ai.system"] == {"stringValue": "claude_code"}
    assert attrs["gen_ai.operation.name"] == {"stringValue": "invoke_agent"}
    assert attrs["gen_ai.agent.name"] == {"stringValue": "main"}
    assert attrs["gen_ai.request.model"] == {"stringValue": "claude-sonnet-5"}
    assert attrs["gen_ai.usage.input_tokens"] == {"intValue": "1234"}
    assert attrs["clawmetry.cost_usd"] == {"doubleValue": 0.42}

    # Tool span is a child of the session span, in the same trace.
    assert tool_span["traceId"] == session_span["traceId"]
    assert tool_span["parentSpanId"] == session_span["spanId"]
    tool_attrs = _attrs(tool_span)
    assert tool_attrs["gen_ai.operation.name"] == {"stringValue": "execute_tool"}
    assert tool_attrs["gen_ai.tool.name"] == {"stringValue": "Bash"}


def test_trace_ids_are_deterministic_across_flushes(wired):
    oe._flush_once(wired.endpoint, {})
    # Simulate re-exporting the window: forget the position in memory and on disk.
    oe._positions.clear()
    oe._cursor.save(oe._cursor_key("env", wired.endpoint), oe._cursor.START)
    oe._flush_once(wired.endpoint, {})
    first, second = wired.payloads
    span_a = first["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    span_b = second["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    assert span_a["traceId"] == span_b["traceId"]
    assert span_a["spanId"] == span_b["spanId"]


def test_cursor_advances_past_exported_rows(wired):
    oe._flush_once(wired.endpoint, {})
    assert oe._cursor.load(oe._cursor_key("env", wired.endpoint)) == (1, "ev-1")
    assert oe._flush_once(wired.endpoint, {}) == 0


def test_start_exporter_scopes(monkeypatch, tmp_path):
    # Don't run real export loops from this test — resolution logic only.
    monkeypatch.setattr(oe, "_export_loop", lambda *a, **k: None)
    # Nothing configured -> neither scope starts.
    monkeypatch.delenv("CLAWMETRY_OTEL_EXPORT_ENDPOINT", raising=False)
    monkeypatch.setattr(oe, "_CONFIG_PATH", str(tmp_path / "config.json"))
    assert oe.start_exporter() is False
    assert oe.start_exporter(scope="config") is False

    # Config key activates ONLY the config scope (daemon path)...
    (tmp_path / "config.json").write_text(
        json.dumps({"otlp_endpoint": "http://127.0.0.1:9/v1/traces",
                    "otlp_headers": {"X-K": "v"},
                    "otlp_export_interval": 3600})
    )
    assert oe.start_exporter() is False  # env scope still off
    assert oe.start_exporter(scope="config") is True

    # ...and the env var activates only the env scope (dashboard path).
    monkeypatch.setenv("CLAWMETRY_OTEL_EXPORT_ENDPOINT", "http://127.0.0.1:9/v1/traces")
    monkeypatch.setenv("CLAWMETRY_OTEL_EXPORT_INTERVAL", "3600")
    assert oe.start_exporter() is True


def test_iso_to_nano_treats_naive_iso_as_utc_supports_epoch_ms_and_clamps_span_end():
    utc_ns = oe._iso_to_nano("2026-07-30T10:00:00+00:00")
    assert oe._iso_to_nano("2026-07-30T10:00:00") == utc_ns
    assert oe._iso_to_nano(1785405600000) == utc_ns
    assert oe._iso_to_nano(True) == 0
    assert oe._iso_to_nano(float("inf")) == 0

    span = oe._session_to_span({
        "session_id": "sess-epoch",
        "started_at": "2026-07-30T10:05:00+00:00",
        "updated_at": 1785405600000,
    })
    assert span is not None
    assert int(span["startTimeUnixNano"]) == oe._iso_to_nano("2026-07-30T10:05:00+00:00")
    assert int(span["endTimeUnixNano"]) == int(span["startTimeUnixNano"])


def test_session_span_preserves_submicrosecond_duration():
    span = oe._session_to_span(dict(
        SESSION,
        started_at="2026-12-13T09:13:56.123456123Z",
        updated_at="2026-12-13T10:13:56.123456789+01:00",
    ))
    assert span["startTimeUnixNano"] == "1797153236123456123"
    assert span["endTimeUnixNano"] == "1797153236123456789"


@pytest.mark.parametrize("timestamp, expected", [
    ("2026-12-13T09:13:56.342000", "1797153236342000000"),
    (1797153236123456789, "1797153236123456789"),
    ("1797153236.123456789", "1797153236123456789"),
])
def test_tool_span_preserves_exact_timestamp(timestamp, expected):
    span, = oe._tool_event_to_span(dict(TOOL_EVENT, ts=timestamp))
    assert span["startTimeUnixNano"] == span["endTimeUnixNano"] == expected


@pytest.mark.parametrize("value", ["2026-07-30", "1.7853696e9"])
def test_legacy_span_timestamp_forms(value):
    assert oe._iso_to_nano(value) == 1785369600000000000


def test_session_to_span_guards_nonfinite_bool_bad_metrics_and_strict_json():
    assert oe._session_to_span("not-a-dict") is None
    assert oe._session_to_span({"session_id": "   "}) is None
    span = oe._session_to_span({
        "session_id": "sess-metrics",
        "agent_type": "   ",
        "token_count": True,
        "cost_usd": float("nan"),
        "event_count": "not-an-int",
        "started_at": "2026-07-30T10:00:00+00:00",
        "updated_at": "2026-07-30T10:01:00+00:00",
    })
    assert span is not None
    attrs = _attrs(span)
    assert attrs["gen_ai.system"] == {"stringValue": "openclaw"}
    assert "gen_ai.usage.input_tokens" not in attrs
    assert "clawmetry.cost_usd" not in attrs
    assert "clawmetry.event_count" not in attrs
    payload_bytes = oe._build_payload([span])
    decoded = json.loads(payload_bytes.decode("utf-8"))
    assert len(decoded["resourceSpans"][0]["scopeSpans"][0]["spans"]) == 1


def test_tool_event_decodes_memoryview_bytearray_blobs_and_page_spans_preserves_rows():
    raw_blob = json.dumps({"tool_calls": [{"name": "Read", "args": {}}]}).encode("utf-8")
    ev_mv = {
        "id": "ev-mv",
        "session_id": "sess-blob",
        "agent_type": "claude_code",
        "event_type": "tool_call",
        "ts": "2026-07-30T10:01:00+00:00",
        "data": memoryview(raw_blob),
    }
    ev_ba = dict(ev_mv, id="ev-ba", data=bytearray(raw_blob))
    assert len(oe._tool_event_to_span(ev_mv)) == 1
    assert len(oe._tool_event_to_span(ev_ba)) == 1

    original_row = {"session_id": "sess-blob", "started_at": "2026-07-30T10:00:00+00:00"}

    class _BlobStore:
        def query_sessions(self, **kw):
            return [original_row, "bad-row"]

    spans = oe._page_spans(_BlobStore(), [ev_mv, "bad-event"])
    assert len(spans) == 2
    assert "agent_type" not in original_row


def test_flush_once_rejects_non_list_page_bool_cursor_and_does_not_count_rejected_as_exported(
    monkeypatch, tmp_path
):
    import clawmetry.local_store as ls

    monkeypatch.setenv("CLAWMETRY_HOME", str(tmp_path))
    monkeypatch.setenv("CLAWMETRY_OTEL_EXPORT_BACKFILL_HOURS", "all")
    monkeypatch.setattr(oe, "_positions", {})
    monkeypatch.setattr(oe, "_refusals", {})
    for key in ("events_exported", "pages_rejected", "events_rejected"):
        monkeypatch.setitem(oe._stats, key, 0)

    class _BadPageStore:
        def __init__(self, page):
            self._page = page

        def query_events_ingest_page(self, **kw):
            return self._page

    monkeypatch.setattr(ls, "get_store", lambda **kw: _BadPageStore({"error": "daemon busy"}))
    with pytest.raises(RuntimeError, match="invalid export page"):
        oe._flush_once("http://127.0.0.1:9/v1/traces", {})

    monkeypatch.setattr(
        ls,
        "get_store",
        lambda **kw: _BadPageStore([{"id": "ev-1", "created_at": True, "session_id": "s1"}]),
    )
    with pytest.raises(RuntimeError, match="without a cursor"):
        oe._flush_once("http://127.0.0.1:9/v1/traces", {})

    store = _FakeStore([SESSION], [TOOL_EVENT])
    monkeypatch.setattr(ls, "get_store", lambda **kw: store)
    monkeypatch.setattr(
        oe,
        "_post",
        lambda *a, **kw: (_ for _ in ()).throw(oe._PageRefused("OTLP HTTP 400: Bad Request")),
    )
    for _ in range(oe._REJECT_AFTER - 1):
        with pytest.raises(oe._PageRefused):
            oe._flush_once("http://127.0.0.1:9/v1/traces", {})
    sent = oe._flush_once("http://127.0.0.1:9/v1/traces", {})
    assert sent == 0
    stats = oe.get_stats()
    assert stats["pages_rejected"] == 1
    assert stats["events_rejected"] == 1
    assert stats["events_exported"] == 0


def test_start_exporter_rejects_bool_interval_and_sanitizes_headers(monkeypatch, tmp_path):
    captured = {}

    def fake_loop(endpoint, headers, interval_s, scope):
        captured["endpoint"] = endpoint
        captured["headers"] = headers
        captured["interval_s"] = interval_s

    monkeypatch.setattr(oe, "_export_loop", fake_loop)
    monkeypatch.setattr(oe, "_CONFIG_PATH", str(tmp_path / "config.json"))
    (tmp_path / "config.json").write_text(
        json.dumps({
            "otlp_endpoint": "http://127.0.0.1:9/v1/traces",
            "otlp_headers": {"X-Valid": 123, "X-Skip": None, "  ": "blank"},
            "otlp_export_interval": True,
        }),
        encoding="utf-8",
    )

    class _SyncThread:
        def __init__(self, target, args, **kw):
            self._target = target
            self._args = args

        def start(self):
            self._target(*self._args)

    monkeypatch.setattr(oe.threading, "Thread", _SyncThread)
    assert oe.start_exporter(scope="config") is True
    assert captured["interval_s"] == oe._DEFAULT_INTERVAL_S
    assert captured["headers"] == {"X-Valid": "123"}
