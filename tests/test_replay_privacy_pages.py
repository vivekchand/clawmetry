"""AC-PROM-017.1: replay copies and byte-bounded reads, using owned data.

Source regressions supplement real native and hosted qualification.
"""
import json

import pytest

SECRET = "ghp_" + "A" * 40


@pytest.fixture
def store(tmp_path, monkeypatch):
    from clawmetry import local_store
    monkeypatch.setenv("CLAWMETRY_HOME", str(tmp_path / "owned-home"))
    monkeypatch.setattr(local_store, "DB_PATH", tmp_path / "replay.duckdb")
    instance = local_store.LocalStore()
    try:
        yield instance
    finally:
        instance.stop(flush=False)


def event(span="owned-span", **kwargs):
    return {"span_id": span, "session_id": "owned-session", "runtime": "openclaw",
            "kind": "tool.call", "ts": 100.0, "payload": {"name": "read"}, **kwargs}


def test_native_identity_sql_punctuation_is_bound_as_a_value(store):
    identity = "owned'); DELETE FROM replay_events; SELECT ('tail"
    store.ingest_replay_events([event(identity, session_id=identity), event("other")])
    page = store.query_replay_page(session_id=identity, span_ids=[identity])
    assert [row["span_id"] for row in page["rows"]] == [identity]
    assert store.query_replay_presence(session_id=identity, span_ids=[identity]) == [identity]
    assert store._conn.execute("SELECT count(*) FROM replay_events").fetchone()[0] == 2


@pytest.mark.parametrize("kind,field", [("tool.call", "payload"),
                                       ("mode.changed", "mode"),
                                       ("approval.requested", "approval")])
def test_replay_scrubs_keys_values_and_sidechannels_before_persistence(store, kind, field):
    value = {SECRET: {"note": SECRET}, "collaboration": SECRET}
    row = event(kind=kind, **{field: value})
    before = json.dumps(row)
    assert store.ingest_replay_events([row]) == 1
    raw = store._conn.execute("SELECT payload,mode,approval FROM replay_events").fetchone()
    assert SECRET not in str(raw)
    assert SECRET not in json.dumps(store.query_replay_events(session_id="owned-session"))
    assert json.dumps(row) == before


def test_mode_projection_is_scrubbed_before_storage(store):
    store.ingest_session({"session_id": "owned-session", "agent_type": "openclaw"})
    store.ingest_replay_events([event(kind="mode.changed", mode={"permission": "default",
        "collaboration": SECRET})])
    assert SECRET not in str(store._conn.execute(
        "SELECT mode_collaboration FROM sessions WHERE session_id='owned-session'").fetchone())


def test_legacy_session_mode_projection_is_repaired_and_read_guarded(store):
    store.ingest_session({"session_id": "owned-session", "agent_type": "openclaw"})
    store._conn.execute("UPDATE sessions SET mode_collaboration=?", [SECRET])
    assert SECRET not in str(store._fetch("SELECT mode_collaboration FROM sessions", []))
    store.sweep_session_content(limit=100)
    assert SECRET not in str(store._conn.execute("SELECT mode_collaboration FROM sessions").fetchall())


def test_scrubber_failure_withholds_replay_content(store, monkeypatch):
    from clawmetry import redaction
    def fail(*args, **kwargs):
        raise RuntimeError("inert scanner failure")
    monkeypatch.setattr(redaction, "scrub_payload", fail)
    store.ingest_replay_events([event(payload={"note": SECRET})])
    assert SECRET not in str(store._conn.execute("SELECT payload FROM replay_events").fetchone())
    page = store.query_replay_page(session_id="owned-session")
    assert page["coverage"]["content_complete"] is False


def test_explicit_raw_optout_is_preserved(store, monkeypatch):
    monkeypatch.setenv("CLAWMETRY_REDACT", "0")
    store.ingest_replay_events([event(payload={"note": SECRET})])
    assert SECRET in str(store._conn.execute("SELECT payload FROM replay_events").fetchone())


def test_old_writer_raw_replay_is_safe_before_and_after_repair(store):
    store.ingest_replay_events([event()])
    store._conn.execute("UPDATE replay_events SET payload=?, mode=?, approval=?",
        [json.dumps({SECRET: SECRET}).encode(), json.dumps({"note": SECRET}).encode(),
         json.dumps({"note": SECRET}).encode()])
    assert SECRET not in json.dumps(store.query_replay_events(session_id="owned-session"))
    store.repair_replay_content(limit=100)
    assert SECRET not in str(store._conn.execute("SELECT payload,mode,approval FROM replay_events").fetchone())
    # A previous sweep or provenance marker cannot certify old-writer content.
    store._conn.execute("UPDATE replay_events SET approval=?", [json.dumps({"note": SECRET}).encode()])
    assert SECRET not in json.dumps(store.query_replay_events(session_id="owned-session"))


def test_byte_pages_continue_at_equal_timestamps_without_loss(store):
    for i in range(24):
        store.ingest_replay_events([event(f"span-{i:03d}", payload={"text": "x" * 300000})])
    seen = []
    cursor = {}
    for _ in range(30):
        page = store.query_replay_page(session_id="owned-session", limit=8000, **cursor)
        assert len(json.dumps(page).encode()) <= 4 * 1024 * 1024
        seen.extend(row["span_id"] for row in page["rows"])
        if not page["has_more"]:
            break
        assert page["next_cursor"] != cursor
        cursor = page["next_cursor"]
    assert seen == [f"span-{i:03d}" for i in range(24)]


def test_oversized_legacy_blob_is_not_materialized_and_does_not_block_tail(store):
    import tracemalloc
    store.ingest_replay_events([event("span-a"), event("span-b", payload={"text": "tail"})])
    store._conn.execute("UPDATE replay_events SET payload=? WHERE span_id='span-a'", [b"x" * (17 * 1024 * 1024)])
    tracemalloc.start()
    try:
        page = store.query_replay_page(session_id="owned-session")
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 4 * 1024 * 1024
    assert [row["span_id"] for row in page["rows"]] == ["span-a", "span-b"]
    assert page["coverage"]["content_complete"] is False
    assert page["rows"][1]["payload"]["text"] == "tail"


def test_exact_presence_is_independent_of_content_page_budget(store):
    for i in range(24):
        store.ingest_replay_events([event(f"span-{i:03d}", payload={"text": "x" * 300000})])
    assert store.query_replay_presence(session_id="owned-session",
        span_ids=[f"span-{i:03d}" for i in range(24)]) == [f"span-{i:03d}" for i in range(24)]


def test_withheld_latest_mode_does_not_keep_an_older_known_mode(store):
    from clawmetry.replay_store import build_replay_page_tree
    store.ingest_replay_events([
        event("mode-a", kind="mode.changed", mode={"permission": "default"}),
        event("mode-b", ts=200.0, kind="mode.changed", mode={"permission": "plan"}),
    ])
    store._conn.execute("UPDATE replay_events SET mode=? WHERE span_id='mode-b'", [b"x" * (17 * 1024 * 1024)])
    tree = build_replay_page_tree("owned-session", store.query_replay_page(session_id="owned-session"))
    assert tree["mode"].get("permission") is None
    assert tree["coverage"]["content_complete"] is False


def test_mode_projection_does_not_update_another_runtime_with_the_same_session_id(store):
    store.ingest_session({"session_id": "owned-session", "agent_type": "openclaw"})
    store.ingest_session({"session_id": "owned-session", "agent_type": "foreign-app"})
    store.ingest_replay_events([event(kind="mode.changed", mode={"permission": "plan"})])
    rows = store._conn.execute("SELECT agent_type,mode_permission FROM sessions ORDER BY agent_type").fetchall()
    assert rows == [("foreign-app", None), ("openclaw", "plan")]


def test_redacted_mapping_key_collision_is_explicitly_incomplete(store):
    store.ingest_replay_events([event(payload={"alice@example.com": 1, "bob@example.com": 2})])
    page = store.query_replay_page(session_id="owned-session")
    assert page["coverage"]["content_complete"] is False
    assert "example.com" not in json.dumps(page)


def test_replay_repair_rolls_back_a_failed_page(store, monkeypatch):
    import clawmetry.replay_store as replay
    store.ingest_replay_events([event("repair-a"), event("repair-b")])
    store._conn.execute("UPDATE replay_events SET payload=?", [json.dumps({"note": SECRET}).encode()])
    before = store._conn.execute("SELECT span_id,payload,created_at FROM replay_events ORDER BY span_id").fetchall()
    original = replay._decode_cell
    calls = []
    def fail_later(raw):
        calls.append(None)
        if len(calls) == 4:
            raise RuntimeError("inert interrupted repair")
        return original(raw)
    monkeypatch.setattr(replay, "_decode_cell", fail_later)
    with pytest.raises(RuntimeError, match="inert interrupted repair"):
        store.repair_replay_content(limit=100)
    after = store._conn.execute("SELECT span_id,payload,created_at FROM replay_events ORDER BY span_id").fetchall()
    assert after == before


def test_replay_and_mode_projection_commit_atomically(store, monkeypatch):
    original = store._conn
    class FailProjection:
        def __getattr__(self, key):
            return getattr(original, key)
        def execute(self, sql, *args, **kwargs):
            if "UPDATE sessions SET mode_permission" in sql:
                raise RuntimeError("inert projection failure")
            return original.execute(sql, *args, **kwargs)
    monkeypatch.setattr(store, "_conn", FailProjection())
    with pytest.raises(RuntimeError, match="inert projection failure"):
        store.ingest_replay_events([event(kind="mode.changed", mode={"permission": "plan"})])
    assert original.execute("SELECT COUNT(*) FROM replay_events").fetchone()[0] == 0


def test_small_encoded_legacy_json_cannot_expand_into_unbounded_objects(store):
    import tracemalloc
    store.ingest_replay_events([event()])
    body = json.dumps({"items": [{} for _ in range(100000)]}).encode()
    assert len(body) < 1024 * 1024
    store._conn.execute("UPDATE replay_events SET payload=?", [body])
    tracemalloc.start()
    try:
        page = store.query_replay_page(session_id="owned-session")
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 4 * 1024 * 1024
    assert page["coverage"]["content_complete"] is False
