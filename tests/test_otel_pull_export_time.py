"""The pull OTel export returns stored events with their real times.

AC-OBS-OTEL-PULL-001: a dispatcher ``rows`` body is exported, ISO and epoch
times convert to exact nanoseconds, and an unknown time is marked as unknown
rather than dated 1970.
"""

import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import routes.local_query as local_query  # noqa: E402
import routes.otel_export as O  # noqa: E402
from clawmetry.otlp_time import to_unix_nano  # noqa: E402

ISO = "2026-12-13T09:13:56.870000+00:00"
ISO_NS = 1797153236870000000


def _attrs(rec):
    return {a["key"]: next(iter(a["value"].values())) for a in rec["attributes"]}


@pytest.mark.parametrize(
    "value, expected",
    [
        (ISO, ISO_NS),
        ("2026-12-13T09:13:56.870Z", ISO_NS),
        ("2026-12-13T10:13:56.870+01:00", ISO_NS),
        ("2026-12-13 09:13:56.87+00", ISO_NS),
        ("2026-12-13T03:43:56.870-0530", ISO_NS),
        ("2026-12-13T09:13:56", 1797153236000000000),
        ("2026-12-13 09:13:56.87", ISO_NS),
        ("2026-12-13T09:13:56.123456789Z", 1797153236123456789),
        ("2026-12-13T09:13:56.342000+00:00", 1797153236342000000),
        (1797153236, 1797153236000000000),
        (1797153236870, ISO_NS),
        (1797153236870000, ISO_NS),
        (1797153236870000000, ISO_NS),
        ("1797153236", 1797153236000000000),
        ("1797153236.87", ISO_NS),
        (1717000000.5, 1717000000500000000),
    ],
)
def test_supported_forms_convert_exactly(value, expected):
    assert to_unix_nano(value) == expected


@pytest.mark.parametrize(
    "value",
    [None, "", "   ", 0, 0.0, "0", True, False, -5, "-5", float("nan"),
     float("inf"), "not a time", "2026-13-45T00:00:00Z", [], {}, 10 ** 30,
     "9" * 40, "2026-12-13T09:13:56+99:00"],
)
def test_invalid_times_are_none(value):
    assert to_unix_nano(value) is None


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="tzset is POSIX only")
def test_naive_iso_is_utc_in_any_process_timezone(monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    time.tzset()
    try:
        assert to_unix_nano("2026-12-13T09:13:56") == 1797153236000000000
        rec = O._session_to_log_record({"session_id": "s", "last_active_at": "2026-12-13T09:13:56"})
        assert rec["timeUnixNano"] == "1797153236000000000"
    finally:
        monkeypatch.undo()
        time.tzset()


def test_event_iso_time_is_exported_not_epoch_zero():
    rec = O._event_to_log_record({"ts": ISO, "event_type": "tool_call", "session_id": "codex:a"})
    assert rec["timeUnixNano"] == str(ISO_NS)
    assert "clawmetry.time_unknown" not in _attrs(rec)


def test_event_timestamp_field_is_a_fallback():
    rec = O._event_to_log_record({"ts": None, "timestamp": ISO, "event_type": "x"})
    assert rec["timeUnixNano"] == str(ISO_NS)


@pytest.mark.parametrize("row", [{}, {"ts": "garbage"}, {"ts": 0}, {"ts": True}])
def test_unknown_event_time_is_flagged(row):
    rec = O._event_to_log_record(dict(row, event_type="x"))
    assert rec["timeUnixNano"] == "0"
    assert _attrs(rec)["clawmetry.time_unknown"] is True


def test_session_time_is_exact_and_unknown_is_flagged():
    rec = O._session_to_log_record({"session_id": "s", "last_active_at": "2026-12-13T09:13:19.342000+00:00"})
    assert rec["timeUnixNano"] == "1797153199342000000"
    assert "clawmetry.time_unknown" not in _attrs(rec)
    bad = O._session_to_log_record({"session_id": "s", "last_active_at": "garbage"})
    assert bad["timeUnixNano"] == "0"
    assert _attrs(bad)["clawmetry.time_unknown"] is True


def test_mixed_inputs_keep_chronology():
    rows = [
        {"ts": "2026-12-13T09:00:00Z", "event_type": "a"},
        {"ts": 1797152401, "event_type": "b"},
        {"ts": "2026-12-13T09:00:02.000001+00:00", "event_type": "c"},
        {"ts": 1797152403000, "event_type": "d"},
    ]
    nanos = [int(O._event_to_log_record(r)["timeUnixNano"]) for r in rows]
    assert nanos == sorted(nanos) and len(set(nanos)) == 4


def test_fetch_reads_the_dispatcher_rows_shape(monkeypatch):
    calls = []

    def dispatch(shape, args):
        calls.append((shape, args))
        return {"rows": [{"ts": ISO, "event_type": "tool_call"}], "count": 1, "_shape": "events"}

    monkeypatch.setattr(local_query, "_dispatch", dispatch)
    events = O._fetch_events(7)
    assert calls == [("events", {"limit": 7})]
    assert events == [{"ts": ISO, "event_type": "tool_call"}]
    records = O._build_otlp_envelope(events)["resourceLogs"][0]["scopeLogs"][0]["logRecords"]
    assert [r["timeUnixNano"] for r in records] == [str(ISO_NS)]


def test_fetch_still_accepts_a_legacy_events_list(monkeypatch):
    monkeypatch.setattr(local_query, "_dispatch", lambda shape, args: {"events": [{"ts": 1}]})
    assert O._fetch_events(1) == [{"ts": 1}]


@pytest.mark.parametrize("body", [None, [], {"rows": "x"}, {"rows": None}, {"error": "no daemon"}])
def test_fetch_is_empty_for_unusable_bodies(monkeypatch, body):
    monkeypatch.setattr(local_query, "_dispatch", lambda shape, args: body)
    assert O._fetch_events(1) == []


def test_fetch_is_empty_when_the_dispatcher_raises(monkeypatch):
    def boom(shape, args):
        raise RuntimeError("daemon unavailable")

    monkeypatch.setattr(local_query, "_dispatch", boom)
    assert O._fetch_events(1) == []
