"""The periodic OTLP exporter delivers every stored event (P-021).

AC-OBS-OTEL-BACKLOG-001. A real temporary DuckDB store and a localhost
collector: nothing is faked between the store and the wire, because the
defect was in how the two were joined (a newest-first page behind an
in-memory timestamp watermark).
"""
import http.server
import importlib
import json
import threading
import time
from types import SimpleNamespace

import pytest

TS = "2026-07-30T10:00:00+00:00"


class _Collector:
    def __init__(self):
        self.payloads = []
        self.fail = False
        self.status = 503
        me = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                if me.fail:
                    self.send_response(me.status)
                    self.end_headers()
                    return
                me.payloads.append(json.loads(body))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *a):
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def endpoint(self):
        return f"http://127.0.0.1:{self.server.server_port}/v1/traces"

    def spans(self, name_prefix="execute_tool"):
        out = []
        for payload in self.payloads:
            for span in payload["resourceSpans"][0]["scopeSpans"][0]["spans"]:
                if span["name"].startswith(name_prefix):
                    out.append(span)
        return out

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAWMETRY_LOCAL_STORE_PATH", str(tmp_path / "events.duckdb"))
    monkeypatch.setenv("CLAWMETRY_LOCAL_FLUSH_SECS", "0.05")
    monkeypatch.setenv("CLAWMETRY_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("CLAWMETRY_OTEL_EXPORT_MAX_PAGES", raising=False)
    monkeypatch.delenv("CLAWMETRY_OTEL_EXPORT_BACKFILL_HOURS", raising=False)
    import clawmetry.local_store as ls
    ls = importlib.reload(ls)
    from clawmetry import otel_exporter as oe

    store = ls.LocalStore()
    store.start()
    monkeypatch.setattr(ls, "get_store", lambda **kw: store)
    # raising=False: on a build without these the tests must fail on what the
    # exporter delivers, not on the fixture.
    monkeypatch.setattr(oe, "_SETTLE_MS", 0, raising=False)
    monkeypatch.setattr(oe, "_positions", {}, raising=False)
    monkeypatch.setattr(oe, "_refusals", {}, raising=False)
    for name in ("pages_rejected", "events_rejected"):
        monkeypatch.setitem(oe._stats, name, 0)
    monkeypatch.setattr(oe, "_last_watermark", None, raising=False)
    collector = _Collector()

    class Rig:
        pass

    r = Rig()
    r.store, r.oe, r.collector, r.endpoint = store, oe, collector, collector.endpoint

    def add(ids, ts=TS, session="sess-1"):
        for i in ids:
            store.ingest({
                "id": i, "node_id": "node-a", "session_id": session,
                "agent_type": "claude_code", "event_type": "tool_call", "ts": ts,
                "token_count": 10, "cost_usd": 0.01,
                "data": {"tool_calls": [{"name": "Bash", "args": {"n": i}}]},
            })
        store.flush()

    def drain(max_ticks=50):
        seen = -1
        for _ in range(max_ticks):
            oe._flush_once(r.endpoint, {})
            if len(collector.payloads) == seen:
                return
            seen = len(collector.payloads)
        raise AssertionError("exporter never drained")

    r.add, r.drain = add, drain
    yield r
    collector.close()
    store.stop(flush=True)


def _ids(n, prefix="ev"):
    return [f"{prefix}-{i:05d}" for i in range(n)]


def test_every_event_behind_the_newest_page_is_delivered_once(rig):
    """1,201 events sharing one timestamp: no gap and no duplicate."""
    ids = _ids(1201)
    rig.add(ids)
    rig.drain()
    sent = [s["spanId"] for s in rig.collector.spans()]
    assert len(sent) == 1201
    assert set(sent) == {rig.oe._span_id(f"{i}:0") for i in ids}


def test_a_late_arrival_with_an_old_event_time_is_delivered(rig):
    rig.add(_ids(3), ts="2026-07-30T10:00:00+00:00")
    rig.drain()
    rig.add(["late-1"], ts="2020-01-01T00:00:00+00:00")
    rig.drain()
    assert rig.oe._span_id("late-1:0") in {s["spanId"] for s in rig.collector.spans()}


def test_a_refused_page_is_retried_from_the_same_place(rig):
    from clawmetry import otel_export_cursor as cursor
    ids = _ids(7)
    rig.add(ids)
    rig.collector.fail = True
    with pytest.raises(RuntimeError):
        rig.oe._flush_once(rig.endpoint, {})
    assert cursor.load(rig.oe._cursor_key("env", rig.endpoint)) is None
    assert rig.collector.spans() == []
    assert rig.oe.get_stats()["backlog_pending"] is True
    rig.collector.fail = False
    rig.drain()
    assert len(rig.collector.spans()) == 7
    rig.collector.fail = False
    rig.drain()
    assert {s["spanId"] for s in rig.collector.spans()} == {
        rig.oe._span_id(f"{i}:0") for i in ids}


def test_a_restart_continues_without_resending_or_skipping(rig, monkeypatch):
    rig.add(_ids(600, "a"))
    monkeypatch.setenv("CLAWMETRY_OTEL_EXPORT_MAX_PAGES", "1")
    rig.oe._flush_once(rig.endpoint, {})
    assert len(rig.collector.spans()) == 500
    assert rig.oe.get_stats()["backlog_pending"] is True
    rig.oe._positions.clear()  # a new process: only the cursor file survives
    rig.add(_ids(5, "b"))
    monkeypatch.delenv("CLAWMETRY_OTEL_EXPORT_MAX_PAGES")
    rig.drain()
    sent = [s["spanId"] for s in rig.collector.spans()]
    assert len(sent) == 605 and len(set(sent)) == 605
    assert rig.oe.get_stats()["backlog_pending"] is False


def test_a_session_span_carries_the_whole_session(rig):
    rig.add(_ids(4, "a"))
    rig.drain()
    rig.add(_ids(2, "b"))
    rig.drain()
    last = rig.collector.spans("claude_code.session")[-1]
    attrs = {a["key"]: a["value"] for a in last["attributes"]}
    assert attrs["clawmetry.event_count"] == {"intValue": "6"}
    assert attrs["gen_ai.usage.input_tokens"] == {"intValue": "60"}


def test_rows_inside_the_settle_window_wait_for_a_later_tick(rig, monkeypatch):
    rig.add(_ids(3))
    monkeypatch.setattr(rig.oe, "_SETTLE_MS", 3_600_000)
    assert rig.oe._flush_once(rig.endpoint, {}) == 0
    monkeypatch.setattr(rig.oe, "_SETTLE_MS", 0)
    rig.drain()
    assert len(rig.collector.spans()) == 3


def test_a_new_destination_starts_from_the_beginning(rig):
    rig.add(_ids(3))
    rig.drain()
    other = _Collector()
    try:
        for _ in range(20):
            if not rig.oe._flush_once(other.endpoint, {}):
                break
        assert len(other.spans()) == 3
    finally:
        other.close()


def test_an_unreadable_cursor_file_means_start_over(rig, tmp_path):
    from clawmetry import otel_export_cursor as cursor
    (tmp_path / "home").mkdir(exist_ok=True)
    (tmp_path / "home" / "otel_export_cursor.json").write_text("{not json")
    assert cursor.load("anything") is None
    assert cursor.save("k", (5, "x")) is True
    assert cursor.load("k") == (5, "x")
    assert cursor.load("other") is None


def _age(rig, ids, hours):
    """Make stored rows look ingested ``hours`` ago."""
    marks = ",".join("?" * len(ids))
    with rig.store._write_lock:
        rig.store._conn.execute(
            f"UPDATE events SET created_at = created_at - ? WHERE id IN ({marks})",
            [int(hours * 3600 * 1000)] + list(ids))


def test_zero_backfill_delivers_events_after_an_empty_first_poll(rig, monkeypatch):
    monkeypatch.setenv("CLAWMETRY_OTEL_EXPORT_BACKFILL_HOURS", "0")
    rig.add(["old"])
    _age(rig, ["old"], 3)
    # Advance only the exporter's clock. The store still uses real ingest times.
    now = time.time() - 2 * 3600
    monkeypatch.setattr(rig.oe, "time", SimpleNamespace(time=lambda: now))
    assert rig.oe._flush_once(rig.endpoint, {}) == 0
    assert rig.oe._cursor.load(rig.oe._cursor_key("env", rig.endpoint)) is None

    rig.add(["new"])
    _age(rig, ["new"], 1)
    now += 2 * 3600
    rig.drain()
    assert [s["spanId"] for s in rig.collector.spans()] == [rig.oe._span_id("new:0")]


def test_retry_keeps_the_first_page_when_it_ages_out_of_backfill(rig, monkeypatch):
    rig.add(["first"])
    _age(rig, ["first"], 23)
    rig.collector.fail = True
    with pytest.raises(RuntimeError, match="503"):
        rig.oe._flush_once(rig.endpoint, {})
    assert rig.oe._cursor.load(rig.oe._cursor_key("env", rig.endpoint)) is None

    rig.collector.fail = False
    monkeypatch.setattr(rig.oe, "time", SimpleNamespace(time=lambda: time.time() + 2 * 3600))
    rig.drain()
    assert [s["spanId"] for s in rig.collector.spans()] == [rig.oe._span_id("first:0")]


def test_a_first_run_sends_the_last_day_not_the_whole_store(rig, monkeypatch):
    """An upgrade is a first run for every existing user: history older than
    the backfill window is not dumped on a collector that bills per span."""
    rig.add(["old-1", "old-2"])
    _age(rig, ["old-1", "old-2"], 48)
    rig.add(["new-1"])
    rig.drain()
    sent = {s["spanId"] for s in rig.collector.spans()}
    assert sent == {rig.oe._span_id("new-1:0")}

    monkeypatch.setenv("CLAWMETRY_OTEL_EXPORT_BACKFILL_HOURS", "all")
    other = _Collector()
    try:
        for _ in range(20):
            if not rig.oe._flush_once(other.endpoint, {}):
                break
        assert len(other.spans()) == 3
    finally:
        other.close()


@pytest.mark.parametrize("status", [400, 413, 422])
def test_a_page_the_collector_will_never_take_does_not_block_what_follows(rig, status):
    rig.add(_ids(4))
    rig.collector.fail, rig.collector.status = True, status
    for _ in range(2):  # retried first: a brief misconfiguration costs nothing
        with pytest.raises(RuntimeError):
            rig.oe._flush_once(rig.endpoint, {})
    assert rig.oe.get_stats()["pages_rejected"] == 0
    rig.oe._flush_once(rig.endpoint, {})  # third refusal: given up and counted
    stats = rig.oe.get_stats()
    assert (stats["pages_rejected"], stats["events_rejected"]) == (1, 4)
    assert str(status) in stats["last_rejection"]
    rig.collector.fail = False
    rig.add(["after-1"])
    rig.drain()
    assert {s["spanId"] for s in rig.collector.spans()} == {rig.oe._span_id("after-1:0")}


def test_new_events_do_not_inherit_two_refusals(rig, monkeypatch):
    monkeypatch.setenv("CLAWMETRY_OTEL_EXPORT_MAX_PAGES", "1")
    rig.add(["bad"])
    _age(rig, ["bad"], 1)
    rig.collector.fail, rig.collector.status = True, 400
    for _ in range(2):
        with pytest.raises(rig.oe._PageRefused):
            rig.oe._flush_once(rig.endpoint, {})

    rig.add(["later"])
    rig.oe._flush_once(rig.endpoint, {})
    assert rig.oe.get_stats()["events_rejected"] == 1
    assert rig.oe.get_stats()["backlog_pending"] is True
    rig.collector.fail = False
    rig.drain()
    assert [s["spanId"] for s in rig.collector.spans()] == [rig.oe._span_id("later:0")]


def test_server_error_breaks_a_run_of_permanent_refusals(rig):
    rig.add(["retry"])
    rig.collector.fail = True
    for status in (413, 413, 503, 413):
        rig.collector.status = status
        with pytest.raises(RuntimeError, match=f"OTLP HTTP {status}"):
            rig.oe._flush_once(rig.endpoint, {})
    assert rig.oe.get_stats()["pages_rejected"] == 0
    rig.collector.fail = False
    rig.drain()
    assert len(rig.collector.spans()) == 1


def test_replacement_page_gets_its_own_retries(rig):
    rig.add(["expired"])
    rig.collector.fail, rig.collector.status = True, 422
    for _ in range(2):
        with pytest.raises(rig.oe._PageRefused):
            rig.oe._flush_once(rig.endpoint, {})
    with rig.store._write_lock:
        rig.store._conn.execute("DELETE FROM events WHERE id = 'expired'")
    rig.add(["replacement"])
    with pytest.raises(rig.oe._PageRefused):
        rig.oe._flush_once(rig.endpoint, {})
    rig.collector.fail = False
    rig.drain()
    assert [s["spanId"] for s in rig.collector.spans()] == [rig.oe._span_id("replacement:0")]


def test_a_server_error_is_never_given_up(rig):
    rig.add(_ids(2))
    rig.collector.fail = True
    for _ in range(6):
        with pytest.raises(RuntimeError):
            rig.oe._flush_once(rig.endpoint, {})
    assert rig.oe.get_stats()["pages_rejected"] == 0
    rig.collector.fail = False
    rig.drain()
    assert len(rig.collector.spans()) == 2


def test_a_failed_session_read_retries_the_page(rig, monkeypatch):
    """The dashboard's proxy answers [] when the daemon times out. Tool spans
    must not go out without their session span."""
    rig.add(_ids(3))
    real = rig.store.query_sessions
    monkeypatch.setattr(rig.store, "query_sessions", lambda **kw: [])
    with pytest.raises(RuntimeError):
        rig.oe._flush_once(rig.endpoint, {})
    assert rig.collector.payloads == []
    monkeypatch.setattr(rig.store, "query_sessions", real)
    rig.drain()
    assert len(rig.collector.spans()) == 3
    assert len(rig.collector.spans("claude_code.session")) >= 1


def test_ingest_stamps_follow_commit_order(rig, monkeypatch):
    """A batch built before the write lock was free is stamped when it
    commits, so it cannot land behind a row that committed while it waited."""
    import clawmetry.local_store as ls
    real = ls._event_to_row
    monkeypatch.setattr(ls, "_event_to_row",
                        lambda e, u: real(e, u)[:12] + (1000,) + real(e, u)[13:])
    rig.add(["waited-1"])
    monkeypatch.setattr(ls, "_event_to_row", real)
    row = rig.store._fetch("SELECT created_at FROM events WHERE id = ?", ["waited-1"])
    import time
    assert abs(row[0][0] - time.time() * 1000) < 60_000
    rig.drain()
    assert rig.oe._span_id("waited-1:0") in {s["spanId"] for s in rig.collector.spans()}


def test_the_cursor_is_per_store_file(rig, monkeypatch):
    import clawmetry.local_store as ls
    here = rig.oe._cursor_key("env", rig.endpoint)
    monkeypatch.setattr(ls, "DB_PATH", "/somewhere/else.duckdb")
    assert rig.oe._cursor_key("env", rig.endpoint) != here
