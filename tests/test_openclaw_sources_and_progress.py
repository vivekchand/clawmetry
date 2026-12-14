"""Concurrent native stores and durable source progress, using disposable data.

AC-PROM-001.1
AC-PROM-002.1
AC-PROM-003.1
Source-level regressions only. Released native/UI acceptance
remains separately required by the private closure ledger.
"""
import json
import sqlite3

import pytest

from clawmetry import openclaw_sqlite as mirror
from clawmetry import sync
from tests.test_openclaw_sqlite_mirror import _SCHEMA, _event


def native_store(root, agent, sid="shared-native-session"):
    db = mirror.agent_db_path(root, agent)
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db)
    con.executescript(_SCHEMA)
    con.execute("INSERT INTO session_nodes VALUES (?,?,?)", (
        f"agent:{agent}:main", sid, json.dumps({"sessionId": sid})))
    con.execute("INSERT INTO session_windows VALUES (?,?,?,?,?,?,?,?,?,?)", (
        sid, f"agent:{agent}:main", 1, 2, 2, "done", "direct", "openai",
        "gpt-4o-mini", agent))
    for i, event in enumerate([_event(0), _event(1, "assistant")]):
        con.execute("INSERT INTO transcript_events VALUES (?,?,?,?,?)", (
            sid, i, json.dumps(event), 0, None))
        con.execute("INSERT INTO transcript_event_identities VALUES (?,?,?)", (
            sid, event["id"], i))
    con.commit()
    con.close()
    return db


@pytest.fixture
def sources(tmp_path, monkeypatch):
    root = tmp_path / "openclaw"
    legacy = root / "agents" / "main" / "sessions"
    legacy.mkdir(parents=True)
    monkeypatch.setenv("CLAWMETRY_OPENCLAW_DIR", str(root))
    monkeypatch.setattr(mirror, "mirror_root", lambda: tmp_path / "mirror")
    mirror._fingerprints.clear()
    monkeypatch.setattr(sync, "_sync_allowed", lambda: True)
    monkeypatch.setattr(sync, "_sync_trajectory_context", lambda *a, **k: 0)
    flushed = []
    monkeypatch.setattr(sync, "_flush_session_batch", lambda batch, fname, *a, **k:
                        flushed.extend((fname, event) for event in batch))
    return root, legacy, flushed


def test_archived_jsonl_does_not_hide_current_sqlite(sources):
    root, legacy, flushed = sources
    native_store(root, "main")
    (legacy / "history.jsonl.reset.2026-01-01").write_text(json.dumps(_event(5)) + "\n")
    state = {}
    sync.sync_sessions({"api_key": "test", "node_id": "test"}, state,
                       {"sessions_dir": str(legacy)})
    assert {event["id"] for _, event in flushed} == {"ev-0", "ev-1", "ev-5"}
    assert sync.sync_sessions({"api_key": "test", "node_id": "test"}, state,
                              {"sessions_dir": str(legacy)}) == 0


def test_named_only_sqlite_and_identical_main_ids_stay_distinct(sources):
    root, legacy, flushed = sources
    native_store(root, "researcher")
    config = {"api_key": "test", "node_id": "test"}
    state = {}
    sync.sync_sessions(config, state, {"sessions_dir": str(legacy)})
    assert len(flushed) == 2
    named_file = flushed[0][0]
    flushed.clear()
    native_store(root, "main")
    # A persisted state round trip represents a new daemon process.
    state = json.loads(json.dumps(state))
    sync.sync_sessions(config, state, {"sessions_dir": str(legacy)})
    assert len(flushed) == 2
    assert flushed[0][0] != named_file


class FailingStore:
    def __init__(self):
        self.fail = True
        self.ids = []

    def ingest_cron_run(self, row):
        if row["id"] == "run-2" and self.fail:
            raise RuntimeError("temporary storage failure")
        self.ids.append(row["id"])


def run_record(i):
    return {"id": f"run-{i}", "job_id": "job", "started_at": f"2026-12-01T10:00:0{i}Z",
            "status": "ok", "duration_ms": 10}


def test_sql_cron_cursor_retries_failed_middle_row(tmp_path, monkeypatch):
    db = tmp_path / "state.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE cron_run_logs(entry_json TEXT)")
    con.executemany("INSERT INTO cron_run_logs VALUES (?)", [(json.dumps(run_record(i)),) for i in range(1, 4)])
    con.commit()
    con.close()
    monkeypatch.setattr(sync, "_openclaw_state_sqlite", lambda: db)
    store = FailingStore()
    state = {}
    sync._sync_cron_runs_from_state_sqlite({}, state, store)
    assert store.ids == ["run-1"]
    store.fail = False
    sync._sync_cron_runs_from_state_sqlite({}, json.loads(json.dumps(state)), store)
    assert store.ids == ["run-1", "run-2", "run-3"]


def test_jsonl_cron_cursor_retries_failure_and_waits_for_torn_tail(tmp_path, monkeypatch):
    from clawmetry import local_store
    runs = tmp_path / "runs"
    runs.mkdir()
    path = runs / "job.jsonl"
    path.write_text("".join(json.dumps(run_record(i)) + "\n" for i in range(1, 4)) + '{"id":"torn')
    store = FailingStore()
    monkeypatch.setattr(local_store, "get_store", lambda: store)
    monkeypatch.setattr(sync, "_cron_run_dirs", lambda: [runs])
    monkeypatch.setattr(sync, "_openclaw_state_sqlite", lambda: tmp_path / "absent.sqlite")
    state = {}
    sync.sync_cron_runs({}, state, {})
    assert store.ids == ["run-1"]
    store.fail = False
    sync.sync_cron_runs({}, state, {})
    assert store.ids == ["run-1", "run-2", "run-3"]
    assert next(iter(state["cron_run_offsets"].values())) < path.stat().st_size


def test_named_events_metadata_and_replay_reach_real_store(sources, tmp_path, monkeypatch):
    import importlib
    from clawmetry.openclaw_sources import session_id
    root, legacy, _ = sources
    native_store(root, "main")
    native_store(root, "researcher")
    monkeypatch.setenv("CLAWMETRY_LOCAL_STORE_PATH", str(tmp_path / "events.duckdb"))
    from clawmetry import local_store
    store_module = importlib.reload(local_store)
    store_module.mark_writer_owner()
    store = store_module.get_store()
    monkeypatch.setattr(sync, "_post", lambda *a, **k: None)
    monkeypatch.setattr(sync, "_annotate_public_share", lambda rows: None)
    monkeypatch.setattr(sync, "_trail_decorate_cloud_session_rows", lambda *a: None)
    def flush(batch, fname, _key, _enc, node, child):
        sync._local_ingest_session_batch(batch, fname, node, child)
        store.flush()
    monkeypatch.setattr(sync, "_flush_session_batch", flush)
    config = {"api_key": "test", "node_id": "test"}
    state = {}
    try:
        sync.sync_sessions(config, state, {"sessions_dir": str(legacy)})
        sync.sync_session_metadata(config, state)
        groups = store._fetch("SELECT agent_id, session_id, count(*) FROM events GROUP BY 1,2", [])
        assert sorted(groups) == sorted([
            ("main", "shared-native-session", 2),
            ("researcher", session_id("researcher", "shared-native-session"), 2),
        ])
        sessions = store._fetch("SELECT agent_id, session_id FROM sessions", [])
        assert set(sessions) == {(row[0], row[1]) for row in groups}
        assert sync._openclaw_task_lookup(session_id("researcher", "shared-native-session")) == "agent:researcher:main"
        assert sync._openclaw_task_lookup(session_id("missing", "shared-native-session")) is None
    finally:
        store.stop(flush=False)
        store_module._reset_singleton_for_tests()


def test_recent_tail_does_not_skip_historical_backfill(sources):
    from datetime import datetime, timezone
    root, legacy, flushed = sources
    old = _event(0)
    new = _event(1)
    new["timestamp"] = datetime.now(timezone.utc).isoformat()
    (legacy / "history.jsonl").write_text(json.dumps(old) + "\n" + json.dumps(new) + "\n")
    config = {"api_key": "test", "node_id": "test"}
    state = {}
    paths = {"sessions_dir": str(legacy)}
    assert sync.sync_sessions_recent(config, state, paths) == 1
    assert [event["id"] for _, event in flushed] == ["ev-1"]
    flushed.clear()
    sync.sync_sessions(config, state, paths)
    assert [event["id"] for _, event in flushed] == ["ev-0", "ev-1"]


def test_source_failure_keeps_history_cursor_uncommitted(sources, monkeypatch):
    root, legacy, _ = sources
    (legacy / "pending.jsonl").write_text(json.dumps(_event(0)) + "\n")
    monkeypatch.setattr(sync, "_flush_session_batch", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("storage failed")))
    state = {}
    assert sync.sync_sessions({"api_key": "test", "node_id": "test"}, state, {"sessions_dir": str(legacy)}) == 0
    assert not state["last_event_ids"]


def test_source_replacement_rewinds_even_when_first_write_fails(sources, monkeypatch):
    root, legacy, flushed = sources
    path = legacy / "rotating.jsonl"
    path.write_text(json.dumps(_event(0)) + "\n")
    config, state = {"api_key": "test", "node_id": "test"}, {}
    paths = {"sessions_dir": str(legacy)}
    sync.sync_sessions(config, state, paths)
    replacement = legacy / "new.tmp"
    replacement.write_text(json.dumps(_event(2)) + "\n")
    replacement.replace(path)
    original_flush = sync._flush_session_batch
    monkeypatch.setattr(sync, "_flush_session_batch", lambda *a, **k:
                        (_ for _ in ()).throw(RuntimeError("temporary failure")))
    sync.sync_sessions(config, state, paths)
    monkeypatch.setattr(sync, "_flush_session_batch", original_flush)
    flushed.clear()
    sync.sync_sessions(config, json.loads(json.dumps(state)), paths)
    assert [event["id"] for _, event in flushed] == ["ev-2"]


def test_cron_sqlite_source_replacement_and_root_switch_retry(tmp_path, monkeypatch):
    def make(path, record):
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE cron_run_logs(entry_json TEXT)")
        con.execute("INSERT INTO cron_run_logs VALUES (?)", (json.dumps(record),))
        con.commit()
        con.close()
    first, second = tmp_path / "first.sqlite", tmp_path / "second.sqlite"
    make(first, run_record(1))
    make(second, run_record(3))
    monkeypatch.setattr(sync, "_openclaw_state_sqlite", lambda: first)
    store, state = FailingStore(), {}
    sync._sync_cron_runs_from_state_sqlite({}, state, store)
    monkeypatch.setattr(sync, "_openclaw_state_sqlite", lambda: second)
    sync._sync_cron_runs_from_state_sqlite({}, state, store)
    rebuilt = tmp_path / "rebuilt.sqlite"
    make(rebuilt, run_record(2))
    rebuilt.replace(first)
    monkeypatch.setattr(sync, "_openclaw_state_sqlite", lambda: first)
    sync._sync_cron_runs_from_state_sqlite({}, state, store)
    store.fail = False
    sync._sync_cron_runs_from_state_sqlite({}, json.loads(json.dumps(state)), store)
    assert store.ids == ["run-1", "run-3", "run-2"]


def test_archives_and_live_metadata_merge_without_old_status_overwrite(sources, monkeypatch):
    from datetime import datetime, timezone
    from clawmetry import local_store
    from unittest.mock import Mock
    root, legacy, _ = sources
    old = _event(0)
    ended = {"id": "end", "type": "session", "timestamp": old["timestamp"], "endReason": "done"}
    new = _event(1)
    new["timestamp"] = datetime.now(timezone.utc).isoformat()
    (legacy / "same.jsonl.reset.old").write_text(json.dumps(old) + "\n" + json.dumps(ended) + "\n")
    (legacy / "same.jsonl").write_text(json.dumps(old) + "\n" + json.dumps(new) + "\n")
    rows = []
    writer = Mock(_read_only=False)
    writer.query_event_totals_by_session.return_value = {}
    monkeypatch.setattr(local_store, "get_store", lambda: writer)
    monkeypatch.setattr(sync, "_local_ingest_sessions_batch", lambda batch, node: rows.extend(batch))
    monkeypatch.setattr(sync, "_post", lambda *a, **k: None)
    monkeypatch.setattr(sync, "_annotate_public_share", lambda rows: None)
    monkeypatch.setattr(sync, "_trail_decorate_cloud_session_rows", lambda *a: None)
    sync.sync_session_metadata({"api_key": "test", "node_id": "test"}, {})
    assert len(rows) == 1
    assert sync._iso_to_epoch(rows[0]["updated_at"]) == sync._iso_to_epoch(new["timestamp"])
    assert rows[0]["event_count"] == 3
    assert rows[0]["end_reason"] == ""
    assert rows[0]["status"] != "completed"


def test_named_identity_roundtrip_is_portable_and_unambiguous():
    from clawmetry.openclaw_sources import session_id, native_identity
    for agent in ("research", "a~b", "中文", "a:b"):
        sid = session_id(agent, "same~native-id")
        assert ":" not in sid and "/" not in sid and "\\" not in sid
        assert native_identity(sid) == (agent, "same~native-id")
    assert session_id("main", "existing") == "existing"
    with pytest.raises(ValueError):
        native_identity("openclaw-agent~..~session")


def test_history_budget_rotates_agents_without_prefix_rescans(sources, monkeypatch):
    root, legacy, flushed = sources
    native_store(root, "main")
    native_store(root, "research")
    monkeypatch.setattr(sync, "BATCH_SIZE", 1)
    monkeypatch.setattr(sync, "MAX_EVENTS_PER_CYCLE", 1)
    config, state, paths = {"api_key": "test", "node_id": "test"}, {}, {"sessions_dir": str(legacy)}
    sync.sync_sessions(config, state, paths)
    sync.sync_sessions(config, state, paths)
    assert len({fname for fname, event in flushed}) == 2
    sync.sync_sessions(config, state, paths)
    sync.sync_sessions(config, state, paths)
    assert len(flushed) == 4
    assert len(state["openclaw_history_offsets"]) == 2


def test_metadata_write_failure_keeps_source_stamp_for_retry(sources, monkeypatch):
    from clawmetry import local_store
    from unittest.mock import Mock
    root, legacy, _ = sources
    (legacy / "pending.jsonl").write_text(json.dumps(_event(0)) + "\n")
    writer = Mock(_read_only=False)
    writer.flush.side_effect = RuntimeError("write unavailable")
    writer.query_event_totals_by_session.return_value = {}
    rows = []
    monkeypatch.setattr(local_store, "get_store", lambda: writer)
    monkeypatch.setattr(sync, "_local_ingest_sessions_batch", lambda batch, node: rows.extend(batch))
    monkeypatch.setattr(sync, "_post", lambda *a, **k: None)
    monkeypatch.setattr(sync, "_annotate_public_share", lambda rows: None)
    monkeypatch.setattr(sync, "_trail_decorate_cloud_session_rows", lambda *a: None)
    monkeypatch.setenv("CLAWMETRY_RESYNC_RECENT_SESSIONS", "0")
    config, state = {"api_key": "test", "node_id": "test"}, {}
    sync.sync_session_metadata(config, state)
    assert state["session_mtimes"] == {}
    writer.flush.side_effect = None
    assert sync.sync_session_metadata(config, json.loads(json.dumps(state))) == 1
    assert len(rows) == 2


def test_main_cancel_lookup_does_not_target_named_uuid_collision(sources):
    root, legacy, _ = sources
    native_store(root, "research", "reused")
    state = {}
    sync._openclaw_session_sources({"sessions_dir": str(legacy)}, state)
    assert sync._openclaw_task_lookup("reused") is None
    native_store(root, "main", "reused")
    sync._openclaw_session_sources({"sessions_dir": str(legacy)}, state)
    assert sync._openclaw_task_lookup("reused") == "agent:main:main"


def test_snapshot_tools_and_brain_include_named_agents_without_mirror_duplicates(sources):
    from datetime import datetime, timezone
    from clawmetry.openclaw_sources import session_id
    root, legacy, _ = sources
    named = root / "agents" / "research" / "sessions"
    named.mkdir(parents=True)
    event = _event(0, "assistant")
    event["timestamp"] = datetime.now(timezone.utc).isoformat()
    event["message"]["content"] = [{"type": "toolCall", "name": "read", "arguments": {}}]
    text = json.dumps(event) + "\n"
    (legacy / "same.jsonl").write_text(text)
    (legacy / "same.jsonl.reset.old").write_text(text)
    (named / "same.jsonl").write_text(text)
    tools = sync._build_tool_stats()
    assert tools["counts"]["read"] == 2
    brain = sync._build_brain_data()
    assert {row["session"] for row in brain["calls"]} == {"same", session_id("research", "same")}
    assert brain["stats"]["today_tokens"]["input"] == 20


@pytest.mark.parametrize("replacement_extra", [0, 1000])
def test_same_inode_rewrite_uses_content_generation_even_after_failed_write(sources, monkeypatch, replacement_extra):
    root, legacy, flushed = sources
    path = legacy / "rewrite.jsonl"
    first = _event(0)
    first["message"]["content"] = "a" * 1000
    path.write_text(json.dumps(first) + "\n")
    inode = path.stat().st_ino
    config, state, paths = {"api_key": "test", "node_id": "test"}, {}, {"sessions_dir": str(legacy)}
    sync.sync_sessions(config, state, paths)
    new = _event(1)
    new["message"]["content"] = "b" * (1000 + replacement_extra)
    path.write_text(json.dumps(new) + "\n")
    assert path.stat().st_ino == inode
    original_flush = sync._flush_session_batch
    monkeypatch.setattr(sync, "_flush_session_batch", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("temporary failure")))
    sync.sync_sessions(config, state, paths)
    monkeypatch.setattr(sync, "_flush_session_batch", original_flush)
    flushed.clear()
    state = json.loads(json.dumps(state))
    sync.sync_sessions(config, state, paths)
    assert [row["id"] for _, row in flushed] == ["ev-1"]
    assert next(iter(state["openclaw_source_files"].values()))["generation"] == 1


@pytest.mark.parametrize("shape", ["ms", "seconds", "offset", "z"])
def test_recent_native_instants_are_compared_in_utc(sources, shape):
    from datetime import datetime, timezone, timedelta
    root, legacy, flushed = sources
    now = datetime.now(timezone.utc)
    event = _event(1)
    event["timestamp"] = {"ms": int(now.timestamp() * 1000), "seconds": now.timestamp(),
        "offset": now.astimezone(timezone(timedelta(hours=8))).isoformat(),
        "z": now.isoformat().replace("+00:00", "Z")}[shape]
    (legacy / "current.jsonl").write_text(json.dumps(event) + "\n")
    assert sync.sync_sessions_recent({"api_key": "test", "node_id": "test"}, {}, {"sessions_dir": str(legacy)}) == 1
    assert flushed[0][1]["id"] == "ev-1"


def test_oversized_record_has_bounded_memory_evidence_and_does_not_block_following_record(sources, monkeypatch):
    import tracemalloc
    root, legacy, flushed = sources
    large = _event(0)
    large["message"]["content"] = "x" * (8 * 1024 * 1024)
    path = legacy / "large.jsonl"
    path.write_text(json.dumps(large) + "\n" + json.dumps(_event(1)) + "\n")
    del large
    monkeypatch.setattr(sync, "MAX_EVENTS_PER_CYCLE", 1)
    config, state, paths = {"api_key": "test", "node_id": "test"}, {}, {"sessions_dir": str(legacy)}
    tracemalloc.start()
    sync.sync_sessions(config, state, paths)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert peak < 5 * 1024 * 1024
    assert state["openclaw_history_offsets"][next(iter(state["openclaw_history_offsets"]))] == 0
    # Continuation survives fresh JSON state rather than a process-only buffer.
    for _ in range(6):
        state = json.loads(json.dumps(state))
        sync.sync_sessions(config, state, paths)
    assert [row["id"] for _, row in flushed] == ["ev-1"]
    withheld = next(iter(state["openclaw_source_coverage"].values()))
    record = next(iter(withheld.values()))
    assert record["status"] == "withheld" and not record["payload_complete"]
    assert not record["identity_verified"] and len(record["digest"]) == 64
    assert next(iter(state["openclaw_history_offsets"].values())) == path.stat().st_size


def test_sql_mirror_session_turn_survives_restart_while_hot_session_keeps_appending(sources, monkeypatch):
    import time
    root, legacy, _ = sources
    db = native_store(root, "main", "hot")
    con = sqlite3.connect(db)
    con.execute("INSERT INTO session_nodes VALUES(?,?,?)", ("agent:main:cold", "cold", json.dumps({"sessionId": "cold"})))
    con.execute("INSERT INTO session_windows VALUES(?,?,?,?,?,?,?,?,?,?)", ("cold", "agent:main:cold", 0, 0, 0, "done", "direct", "openai", "model", "cold"))
    con.execute("INSERT INTO transcript_events VALUES(?,?,?,?,?)", ("cold", 0, json.dumps(_event(9)), 0, None))
    con.execute("INSERT INTO transcript_event_identities VALUES(?,?,?)", ("cold", "ev-9", 0))
    con.commit()
    con.close()
    state = {}
    for i in range(8):
        con = sqlite3.connect(db)
        con.execute("INSERT INTO transcript_events VALUES(?,?,?,?,?)", ("hot", i + 2, json.dumps(_event(i + 10)), 0, None))
        con.execute("INSERT INTO transcript_event_identities VALUES(?,?,?)", ("hot", f"ev-{i+10}", i + 2))
        con.execute("UPDATE session_windows SET transcript_updated_at=? WHERE session_id='hot'", (i + 100,))
        con.commit()
        con.close()
        mirror.sync_mirror(root, state, budget={"rows": 1, "bytes": 4 * 1024 * 1024,
                                              "deadline": time.monotonic() + 8, "complete": True})
        state = json.loads(json.dumps(state))
    assert (mirror.mirror_sessions_dir("main", root) / "cold.jsonl").is_file()


def test_replay_session_turn_is_independent_of_rotating_history_file_order(sources, monkeypatch):
    from clawmetry import local_store
    root, legacy, _ = sources
    native_store(root, "main", "first")
    native_store(root, "research", "second")
    monkeypatch.setattr(local_store, "is_writer_owner", lambda: True)
    monkeypatch.setattr(local_store, "get_store", lambda: object())
    visited = []
    monkeypatch.setattr(sync, "_ingest_openclaw_replay_events", lambda _store, sid: visited.append(sid))
    state = {}
    for _ in range(4):
        sync.sync_sessions({"api_key": "test", "node_id": "test"}, state, {"sessions_dir": str(legacy)})
        state = json.loads(json.dumps(state))
    assert set(visited) == {"first", "openclaw-agent~research~second"}


@pytest.mark.parametrize("shape", ["v3", "legacy"])
@pytest.mark.parametrize("native_format", ["milliseconds", "seconds", "offset"])
def test_native_local_event_timestamp_is_queryable_in_the_current_iso_window(tmp_path, monkeypatch, shape, native_format):
    from datetime import datetime, timedelta, timezone
    from clawmetry import local_store
    now = datetime.now(timezone.utc)
    native = (int(now.timestamp() * 1000) if native_format == "milliseconds" else
              int(now.timestamp()) if native_format == "seconds" else
              now.astimezone(timezone(timedelta(hours=2))).isoformat())
    event = {"id": "owned-current-event", "type": "message" if shape == "v3" else "model.completed",
             "timestamp": native, "message": {"role": "assistant", "content": "authored local fixture"},
             "data": {"completionText": "authored local fixture"}}
    monkeypatch.setattr(local_store, "DB_PATH", tmp_path / "isolated.duckdb")
    store = local_store.LocalStore()
    monkeypatch.setattr(local_store, "get_store", lambda: store)
    try:
        sync._local_ingest_session_batch([event], "owned-session.jsonl", "owned-node", None)
        store.flush()
        rows = store.query_events(session_id="owned-session",
            since=(now - timedelta(hours=1)).isoformat().replace("+00:00", "Z"),
            until=(now + timedelta(hours=1)).isoformat().replace("+00:00", "Z"))
        assert len(rows) == 1
        assert rows[0]["ts"].endswith("Z")
        assert datetime.fromisoformat(rows[0]["ts"].replace("Z", "+00:00")).utcoffset() == timedelta(0)
        assert rows[0]["data"]["timestamp"] == native
    finally:
        store.stop(flush=False)


@pytest.mark.parametrize("value", ["2026-12-13T23:30:00", "2026-12-13 00:30:00.123", "unparsed-native-time"])
def test_native_timestamp_keeps_zone_less_or_unparsed_text(value):
    assert sync._native_event_timestamp(value) == value


@pytest.mark.parametrize("shape", ["v3", "legacy"])
@pytest.mark.parametrize("zone,native", [
    ("Europe/Amsterdam", "2026-12-13T23:30:00"),
    ("America/Los_Angeles", "2026-12-13T00:30:00"),
])
def test_native_zone_less_timestamp_preserves_node_calendar_day(tmp_path, monkeypatch, shape, zone, native):
    import os
    import time
    from clawmetry import cost_windows, local_store
    if not hasattr(time, "tzset"):
        pytest.skip("Runtime timezone switching requires POSIX tzset")
    original_zone = os.environ.get("TZ")
    monkeypatch.setenv("TZ", zone)
    time.tzset()
    store = None
    try:
        monkeypatch.setattr(local_store, "DB_PATH", tmp_path / "isolated-local-day.duckdb")
        store = local_store.LocalStore()
        monkeypatch.setattr(local_store, "get_store", lambda: store)
        event = {"id": "owned-zone-less-event", "type": "message" if shape == "v3" else "model.completed",
                 "timestamp": native, "message": {"role": "assistant", "content": "authored local fixture"},
                 "data": {"completionText": "authored local fixture"}}
        sync._local_ingest_session_batch([event], "owned-local-session.jsonl", "owned-node", None)
        store.flush()
        rows = store.query_events(session_id="owned-local-session")
        assert len(rows) == 1
        assert rows[0]["data"]["timestamp"] == native
        assert rows[0]["ts"] == native
        assert cost_windows.local_day(rows[0]["ts"]) == "2026-12-13"
        sql_day = store._conn.execute("SELECT " + cost_windows.day_expr_sql("ts") +
            " FROM events WHERE session_id = ?", ["owned-local-session"]).fetchone()[0]
        assert str(sql_day) == "2026-12-13"
    finally:
        if store is not None:
            store.stop(flush=False)
        if original_zone is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = original_zone
        time.tzset()
