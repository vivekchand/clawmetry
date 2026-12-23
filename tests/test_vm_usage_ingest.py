"""sync_vm_usage_log: hosted-VM per-call LLM usage → DuckDB cost events.

The only cost source for token-blind runtimes (picoclaw — live-hit
2026-07-20: BYOK picoclaw showed $0 forever). Allowlist prevents double
counting on self-reporting runtimes."""
from __future__ import annotations

import importlib
import json
import os
import time

import pytest


@pytest.fixture
def iso_sync(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAWMETRY_LOCAL_STORE_PATH", str(tmp_path / "e.duckdb"))
    monkeypatch.setenv("CLAWMETRY_LOCAL_FLUSH_SECS", "0.05")
    monkeypatch.setenv("CLAWMETRY_LOCAL_FLUSH_BATCH", "5")
    import clawmetry.local_store as ls
    import clawmetry.sync as sync
    importlib.reload(ls)
    importlib.reload(sync)
    monkeypatch.setattr(ls, "_daemon_registered", lambda: False)
    monkeypatch.delenv("CLAWMETRY_ROLE", raising=False)
    yield sync, ls
    try:
        ls.get_store().stop(flush=True)
    except Exception:
        pass


def _write_log(path, n=3, session="telegram-chat42", start=None):
    with open(path, "a") as fh:
        for i in range(n):
            fh.write(json.dumps({
                "ts": time.time() if start is None else start + i,
                "model": "claude-haiku-4-5",
                "input_tokens": 1000, "output_tokens": 200,
                "cache_read_tokens": 100, "cache_write_tokens": 50,
                "session": session}) + "\n")


def _wait_flush(store, timeout=3.0):
    import time as _t
    end = _t.monotonic() + timeout
    while _t.monotonic() < end:
        if store.health()["ring_depth"] == 0:
            return
        _t.sleep(0.02)
    raise AssertionError("flush did not drain")


def test_ingests_priced_events_for_allowlisted_runtime(iso_sync, tmp_path, monkeypatch):
    sync, ls = iso_sync
    log = tmp_path / "llm-usage.jsonl"
    _write_log(log, n=3)
    monkeypatch.setenv("CLAWMETRY_VM_USAGE_LOG", str(log))
    monkeypatch.setenv("CLAWMETRY_VM_USAGE_RUNTIME", "picoclaw")
    state = {}
    from unittest.mock import patch
    with patch.object(sync, "_sync_allowed", return_value=True), \
         patch.object(sync, "_post", return_value={}):
        n = sync.sync_vm_usage_log({"node_id": "n1", "api_key": "k"}, state, {})
    assert n == 3
    store = ls.get_store()
    _wait_flush(store)
    rows = store._fetch(
        "SELECT session_id, event_type, model, cost_usd, token_count "
        "FROM events WHERE session_id LIKE 'picoclaw:vmusage:%'", [])
    assert len(rows) == 3
    for sid, etype, model, cost, tokens in rows:
        assert etype == "llm_usage" and model == "claude-haiku-4-5"
        assert sid == "picoclaw:vmusage:telegram-chat42"
        assert cost is not None and cost > 0, "ingest-time cost derivation"
        assert tokens == 1200
    # hand-check one line's cost against the pricing helper
    from clawmetry.providers_pricing import estimate_event_cost_usd
    expect = estimate_event_cost_usd(
        "claude-haiku-4-5", input_tokens=1000, output_tokens=200,
        cache_read_tokens=100, cache_write_tokens=50)
    assert abs(rows[0][3] - expect) < 1e-9
    # replay with fresh state: PK-deduped, no inflation
    with patch.object(sync, "_sync_allowed", return_value=True), \
         patch.object(sync, "_post", return_value={}):
        sync.sync_vm_usage_log({"node_id": "n1", "api_key": "k"}, {}, {})
    _wait_flush(store)
    rows2 = store._fetch(
        "SELECT COUNT(*) FROM events WHERE session_id LIKE 'picoclaw:vmusage:%'", [])
    assert rows2[0][0] == 3


def test_offset_advances_and_rotation_resets(iso_sync, tmp_path, monkeypatch):
    sync, ls = iso_sync
    log = tmp_path / "llm-usage.jsonl"
    _write_log(log, n=2)
    monkeypatch.setenv("CLAWMETRY_VM_USAGE_LOG", str(log))
    monkeypatch.setenv("CLAWMETRY_VM_USAGE_RUNTIME", "picoclaw")
    state = {}
    from unittest.mock import patch
    with patch.object(sync, "_sync_allowed", return_value=True), \
         patch.object(sync, "_post", return_value={}):
        assert sync.sync_vm_usage_log({"node_id": "n"}, state, {}) == 2
        # nothing new: offset holds, zero ingested
        assert sync.sync_vm_usage_log({"node_id": "n"}, state, {}) == 0
        # rotation: replace the file (new inode) -> offset resets, new lines land
        os.replace(log, str(log) + ".1")
        _write_log(log, n=1, session="web-web")
        assert sync.sync_vm_usage_log({"node_id": "n"}, state, {}) == 1


def test_vm_usage_skips_malformed_rows_between_calls(iso_sync, tmp_path, monkeypatch):
    from unittest.mock import patch

    sync, ls = iso_sync
    log = tmp_path / "usage.jsonl"
    monkeypatch.setenv("CLAWMETRY_VM_USAGE_LOG", str(log))
    monkeypatch.setenv("CLAWMETRY_VM_USAGE_RUNTIME", "picoclaw")
    monkeypatch.setattr(sync, "_sync_allowed", lambda: True)
    _write_log(log, n=1, start=1700000000)
    with log.open("a") as fh:
        fh.write('{"model":"demo","input_tokens":"unknown","output_tokens":1}\n')
        fh.write('{"model":"demo","input_tokens":1,"output_tokens":[2]}\n')
        fh.write('{"model":"demo","input_tokens":1,"cache_read_tokens":1e400}\n')
        fh.write('{"model":"demo","input_tokens":1,"cache_write_tokens":"N/A"}\n')
        fh.write('null\nnot JSON\n')
    _write_log(log, n=1, start=1700000001)

    state = {}
    with patch.object(sync.log, "warning") as warn:
        assert sync.sync_vm_usage_log({"node_id": "n1"}, state, {}) == 2
        warn.assert_called_once_with("vm-usage skipped malformed records (count=%d)", 6)
    assert state["vm_usage_log"]["offset"] == log.stat().st_size
    assert sync.sync_vm_usage_log({"node_id": "n1"}, state, {}) == 0
    assert ls.get_store()._fetch(
        "SELECT message_count, total_tokens FROM sessions", []
    ) == [(2, 2400)]


def test_vm_usage_skips_bad_record_but_retries_partial_tail(iso_sync, tmp_path, monkeypatch):
    sync, _ = iso_sync
    log = tmp_path / "usage.jsonl"
    monkeypatch.setenv("CLAWMETRY_VM_USAGE_LOG", str(log))
    monkeypatch.setenv("CLAWMETRY_VM_USAGE_RUNTIME", "picoclaw")
    monkeypatch.setattr(sync, "_sync_allowed", lambda: True)
    log.write_bytes(b'[]\n{"model":"demo","input_tokens":"')
    state = {}
    assert sync.sync_vm_usage_log({"node_id": "n1"}, state, {}) == 0
    assert state["vm_usage_log"]["offset"] == len(b"[]\n")
    with log.open("ab") as fh:
        fh.write(b'10"}\n')
    assert sync.sync_vm_usage_log({"node_id": "n1"}, state, {}) == 1
    assert state["vm_usage_log"]["offset"] == log.stat().st_size


def test_allowlist_blocks_self_reporting_runtimes(iso_sync, tmp_path, monkeypatch):
    sync, ls = iso_sync
    log = tmp_path / "llm-usage.jsonl"
    _write_log(log, n=2)
    monkeypatch.setenv("CLAWMETRY_VM_USAGE_LOG", str(log))
    monkeypatch.setenv("CLAWMETRY_VM_USAGE_RUNTIME", "nanoclaw")
    from unittest.mock import patch
    with patch.object(sync, "_sync_allowed", return_value=True):
        assert sync.sync_vm_usage_log({"node_id": "n"}, {}, {}) == 0
    # override allowlist opts a verified runtime in
    monkeypatch.setenv("CLAWMETRY_VM_USAGE_ALLOW", "nanoclaw")
    with patch.object(sync, "_sync_allowed", return_value=True), \
         patch.object(sync, "_post", return_value={}):
        assert sync.sync_vm_usage_log({"node_id": "n", "api_key": "k"}, {}, {}) == 2


def test_vm_usage_summaries_count_calls_across_polls_and_replay(iso_sync, tmp_path, monkeypatch):
    sync, ls = iso_sync
    log = tmp_path / "llm-usage.jsonl"
    monkeypatch.setenv("CLAWMETRY_VM_USAGE_LOG", str(log))
    monkeypatch.setenv("CLAWMETRY_VM_USAGE_RUNTIME", "picoclaw")
    monkeypatch.setattr(sync, "_sync_allowed", lambda: True)
    posted = []
    monkeypatch.setattr(sync, "_post", lambda path, body, key: posted.append(body["sessions"]))
    config = {"node_id": "n1", "api_key": "k"}
    state = {}
    store = ls.get_store()

    _write_log(log, n=2, session="a", start=1700000000)
    assert sync.sync_vm_usage_log(config, state, {}) == 2
    _write_log(log, n=1, session="b", start=1700000000)
    _write_log(log, n=1, session="a", start=1700000002)
    assert sync.sync_vm_usage_log(config, state, {}) == 2

    expected = {"picoclaw:vmusage:a": (3, 3600), "picoclaw:vmusage:b": (1, 1200)}

    def totals(rows):
        return {r["session_id"]: (r["message_count"], r["total_tokens"]) for r in rows}

    assert totals(posted[-1]) == expected
    assert totals(store.query_sessions_table()) == expected
    assert store._fetch(
        "SELECT message_count, total_tokens FROM sessions WHERE session_id = ?",
        ["picoclaw:vmusage:a"],
    ) == [(3, 3600)]
    assert sync.sync_vm_usage_log(config, state, {}) == 0
    assert len(posted) == 2
    assert sync.sync_vm_usage_log(config, {}, {}) == 4
    assert totals(posted[-1]) == expected
    assert totals(store.query_sessions_table()) == expected


@pytest.mark.parametrize("age,status", [(10, "active"), (300, "idle"), (900, "ended")])
def test_late_vm_usage_does_not_move_last_activity_backwards(
    iso_sync, tmp_path, monkeypatch, age, status
):
    sync, ls = iso_sync
    log = tmp_path / "llm-usage.jsonl"
    monkeypatch.setenv("CLAWMETRY_VM_USAGE_LOG", str(log))
    monkeypatch.setenv("CLAWMETRY_VM_USAGE_RUNTIME", "picoclaw")
    monkeypatch.setattr(sync, "_sync_allowed", lambda: True)
    posted = []
    monkeypatch.setattr(sync, "_post", lambda path, body, key: posted.extend(body["sessions"]))
    config = {"node_id": "n1", "api_key": "k"}
    store = ls.get_store()
    state = {}
    newest = int(time.time()) - age
    earlier = newest - 3600
    for ts in (newest, earlier):
        _write_log(log, n=1, start=ts)
        assert sync.sync_vm_usage_log(config, state, {}) == 1

    last = sync._epoch_to_iso(newest)
    ended = last if status == "ended" else None
    assert store._fetch(
        "SELECT last_active_at, status, ended_at FROM sessions", []
    ) == [(last, status, ended)]
    assert posted[-1]["started_at"] == sync._epoch_to_iso(earlier)
    assert posted[-1]["last_active_at"] == last
    assert posted[-1]["status"] == status
    assert posted[-1]["ended_at"] == ended


def test_vm_usage_retries_missing_summary_without_counting_twice(iso_sync, tmp_path, monkeypatch):
    sync, ls = iso_sync
    log = tmp_path / "llm-usage.jsonl"
    monkeypatch.setenv("CLAWMETRY_VM_USAGE_LOG", str(log))
    monkeypatch.setenv("CLAWMETRY_VM_USAGE_RUNTIME", "picoclaw")
    monkeypatch.setattr(sync, "_sync_allowed", lambda: True)
    store = ls.get_store()
    config = {"node_id": "n1"}
    state = {}
    _write_log(log, n=2, start=1700000000)
    assert sync.sync_vm_usage_log(config, state, {}) == 2
    offset = state["vm_usage_log"]["offset"]
    _write_log(log, n=1, start=1700000002)
    with monkeypatch.context() as m:
        m.setattr(store, "vm_usage_totals", lambda ids: {})
        assert sync.sync_vm_usage_log(config, state, {}) == 0
    assert state["vm_usage_log"]["offset"] == offset
    assert sync.sync_vm_usage_log(config, state, {}) == 1
    assert store._fetch("SELECT message_count, total_tokens FROM sessions", []) == [(3, 3600)]
