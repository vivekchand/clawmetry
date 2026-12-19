"""OpenClaw 2026.9.x keeps transcripts in SQLite, not ``<sid>.jsonl``.

``clawmetry/openclaw_sqlite.py`` mirrors that store back into the JSONL
layout the daemon reads. These tests build a database with the real table
shapes (captured from OpenClaw 2026.9.7, schema_version 24) and pin:

  * events, the sessions.json index and context.compiled trajectory lines
    all land in the mirror, append-only across passes;
  * a transcript rewritten underneath us never duplicates or reorders
    already-mirrored lines;
  * ``sync._openclaw_sessions_dir`` picks the mirror only when the legacy
    sessions dir has no live transcript;
  * ``sync_sessions`` ingests the mirrored events;
  * a store on the schema that predates ``transcript_events.event_zstd``
    still mirrors (that column arrives with 2026.9.6 / agent schema 23;
    2026.9.2 — the version CI pins — is schema 19 and has only
    ``event_json``).
"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import pytest

from clawmetry import openclaw_sqlite as ocs

SID = "a2a98642-289c-4f06-b989-53f3bfca3b5d"

_SCHEMA = """
CREATE TABLE session_nodes (session_key TEXT PRIMARY KEY,
  current_session_id TEXT NOT NULL, entry_json TEXT NOT NULL);
CREATE TABLE session_windows (session_id TEXT PRIMARY KEY, session_key TEXT,
  created_at INTEGER, updated_at INTEGER, transcript_updated_at INTEGER,
  status TEXT, chat_type TEXT, model_provider TEXT, model TEXT,
  display_name TEXT);
CREATE TABLE transcript_events (session_id TEXT NOT NULL, seq INTEGER NOT NULL,
  event_json TEXT, created_at INTEGER NOT NULL, event_zstd BLOB,
  PRIMARY KEY (session_id, seq));
CREATE TABLE transcript_event_identities (session_id TEXT NOT NULL,
  event_id TEXT NOT NULL, seq INTEGER NOT NULL,
  PRIMARY KEY (session_id, event_id));
CREATE TABLE trajectory_runtime_events (session_id TEXT NOT NULL,
  seq INTEGER NOT NULL, run_id TEXT, event_json TEXT NOT NULL,
  created_at INTEGER NOT NULL, PRIMARY KEY (session_id, seq));
"""


# The same tables as above on the pre-2026.9.6 schema: transcript_events
# carries event_json only. Naming event_zstd against this store raised
# "no such column", which sync_mirror turned into a pass that returned
# None — so on 2026.9.2 the mirror produced nothing at all.
_SCHEMA_PRE_ZSTD = _SCHEMA.replace(
    "  event_json TEXT, created_at INTEGER NOT NULL, event_zstd BLOB,\n",
    "  event_json TEXT, created_at INTEGER NOT NULL,\n",
)


def _event(i: int, role: str = "user") -> dict:
    msg: dict = {"role": role, "content": f"turn {i} — héllo"}
    if role == "assistant":
        msg.update({"model": "gpt-6-astra", "provider": "openai",
                    "content": [{"type": "text", "text": f"reply {i}"}],
                    "usage": {"input": 10, "output": 5, "totalTokens": 15,
                              "cost": {"total": 0.001}}})
    return {"type": "message", "id": f"ev-{i}", "parentId": None,
            "timestamp": f"2026-10-01T22:24:{i:02d}.000Z", "message": msg}


def _add_events(db: Path, events: list, start: int = 0) -> None:
    conn = sqlite3.connect(db)
    for i, ev in enumerate(events, start=start):
        conn.execute("INSERT INTO transcript_events (session_id, seq, event_json,"
                     " created_at) VALUES (?,?,?,0)", (SID, i, json.dumps(ev)))
        conn.execute("INSERT INTO transcript_event_identities VALUES (?,?,?)",
                     (SID, ev["id"], i))
    conn.commit()
    conn.close()


@pytest.fixture
def openclaw_home(tmp_path, monkeypatch):
    """A fake ~/.openclaw with an empty legacy sessions dir + the SQLite
    transcript store, and the mirror redirected under tmp_path."""
    return _build_openclaw_home(tmp_path, monkeypatch, _SCHEMA)


@pytest.fixture
def openclaw_home_pre_zstd(tmp_path, monkeypatch):
    """The same, on the schema that predates transcript_events.event_zstd."""
    return _build_openclaw_home(tmp_path, monkeypatch, _SCHEMA_PRE_ZSTD)


def _build_openclaw_home(tmp_path, monkeypatch, schema: str):
    oc = tmp_path / ".openclaw"
    (oc / "agents" / "main" / "sessions").mkdir(parents=True)
    db = ocs.agent_db_path(oc)
    db.parent.mkdir(parents=True)
    conn = sqlite3.connect(db)
    conn.executescript(schema)
    conn.execute("INSERT INTO session_nodes VALUES (?,?,?)", (
        "agent:main:main", SID,
        json.dumps({"sessionId": SID, "chatType": "direct"})))
    conn.execute("INSERT INTO session_windows VALUES (?,?,?,?,?,?,?,?,?,?)", (
        SID, "agent:main:main", 1, 2, 2, "done", "direct", "openai",
        "gpt-6-astra", "Hello"))
    conn.execute("INSERT INTO trajectory_runtime_events VALUES (?,?,?,?,0)", (
        SID, 0, "r1", json.dumps({"type": "session.started", "sessionId": SID})))
    conn.execute("INSERT INTO trajectory_runtime_events VALUES (?,?,?,?,0)", (
        SID, 1, "r1", json.dumps({"type": "context.compiled", "sessionId": SID,
                                  "seq": 2, "ts": "2026-10-01T22:24:00Z"})))
    conn.commit()
    conn.close()
    monkeypatch.setattr(ocs, "mirror_root", lambda: tmp_path / "mirror")
    monkeypatch.setenv("CLAWMETRY_OPENCLAW_DIR", str(oc))
    ocs._fingerprints.clear()
    return oc


def _lines(path: Path) -> list:
    return [json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()]


def _ids(path: Path) -> list:
    return [e["id"] for e in _lines(path)]


def test_mirror_writes_transcript_index_and_context(openclaw_home):
    _add_events(ocs.agent_db_path(openclaw_home),
                [_event(0), _event(1, "assistant")])
    out = Path(ocs.sync_mirror(openclaw_home, {}))
    transcript = out / f"{SID}.jsonl"

    assert _ids(transcript) == ["ev-0", "ev-1"]
    # Pure ASCII on disk: the JSONL readers open with the platform encoding.
    assert transcript.read_bytes().isascii()
    assert _lines(transcript)[0]["message"]["content"].endswith("héllo")

    index = json.loads((out / "sessions.json").read_text(encoding="utf-8"))
    entry = index["agent:main:main"]
    assert entry["sessionId"] == SID
    assert entry["model"] == "gpt-6-astra"  # filled from session_windows
    assert entry["sessionFile"].endswith(f"{SID}.jsonl")

    # Only context.compiled is mirrored out of the trajectory table.
    traj = _lines(out / f"{SID}.trajectory.jsonl")
    assert [t["type"] for t in traj] == ["context.compiled"]
    # Re-keyed on the table's per-session seq: the event's own seq restarts
    # every run, which would collapse every context row onto one event id.
    assert traj[0]["seq"] == 1


def test_mirror_is_append_only_across_passes(openclaw_home):
    db = ocs.agent_db_path(openclaw_home)
    _add_events(db, [_event(0), _event(1, "assistant")])
    state: dict = {}
    out = Path(ocs.sync_mirror(openclaw_home, state))
    ocs.sync_mirror(openclaw_home, state)  # no-op pass
    assert len(_lines(out / f"{SID}.jsonl")) == 2

    _add_events(db, [_event(2)], start=2)
    ocs._fingerprints.clear()
    ocs.sync_mirror(openclaw_home, state)
    assert _ids(out / f"{SID}.jsonl") == ["ev-0", "ev-1", "ev-2"]


def test_uncompressed_2026_9_3_schema_mirrors_without_optional_zstd_column(openclaw_home):
    db = ocs.agent_db_path(openclaw_home)
    with sqlite3.connect(db) as conn:
        conn.execute("ALTER TABLE transcript_events DROP COLUMN event_zstd")
    _add_events(db, [_event(0), _event(1, "assistant")])
    state = {}
    out = Path(ocs.sync_mirror(openclaw_home, state))
    assert _ids(out / f"{SID}.jsonl") == ["ev-0", "ev-1"]
    ocs._fingerprints.clear()
    ocs.sync_mirror(openclaw_home, state)
    assert _ids(out / f"{SID}.jsonl") == ["ev-0", "ev-1"]


def test_rewritten_transcript_never_duplicates_lines(openclaw_home):
    db = ocs.agent_db_path(openclaw_home)
    _add_events(db, [_event(0), _event(1, "assistant"), _event(2)])
    state: dict = {}
    out = Path(ocs.sync_mirror(openclaw_home, state))

    # OpenClaw compacts: drops ev-1, renumbers, appends ev-3.
    conn = sqlite3.connect(db)
    conn.execute("DELETE FROM transcript_events")
    conn.execute("DELETE FROM transcript_event_identities")
    conn.commit()
    conn.close()
    _add_events(db, [_event(0), _event(2), _event(3, "assistant")])
    ocs._fingerprints.clear()
    ocs.sync_mirror(openclaw_home, state)

    assert _ids(out / f"{SID}.jsonl") == ["ev-0", "ev-2", "ev-3"]
    archived = list(out.glob(f"{SID}.jsonl.reset.*"))
    assert len(archived) == 1
    assert _ids(archived[0]) == ["ev-0", "ev-1", "ev-2"]


def test_undecodable_zstd_event_stalls_instead_of_skipping(openclaw_home, monkeypatch):
    db = ocs.agent_db_path(openclaw_home)
    _add_events(db, [_event(0)])
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO transcript_events (session_id, seq, event_zstd,"
                 " created_at) VALUES (?,?,?,0)", (SID, 1, b"\x28\xb5\x2f\xfd"))
    conn.commit()
    conn.close()
    _add_events(db, [_event(2)], start=2)
    monkeypatch.setattr(ocs, "_zstd_decompress", lambda blob: None)
    state: dict = {}
    out = Path(ocs.sync_mirror(openclaw_home, state))
    assert _ids(out / f"{SID}.jsonl") == ["ev-0"]

    # Decoder shows up: the session resumes at the compressed event, in order.
    monkeypatch.setattr(ocs, "_zstd_decompress",
                        lambda blob: json.dumps(_event(1, "assistant")).encode())
    ocs.sync_mirror(openclaw_home, state)
    assert _ids(out / f"{SID}.jsonl") == ["ev-0", "ev-1", "ev-2"]


def test_no_sqlite_store_returns_none(tmp_path):
    assert ocs.sync_mirror(tmp_path / "nope", {}) is None


def test_sessions_dir_prefers_live_jsonl_over_mirror(openclaw_home):
    from clawmetry import sync
    legacy = openclaw_home / "agents" / "main" / "sessions"
    _add_events(ocs.agent_db_path(openclaw_home), [_event(0)])

    paths = {"sessions_dir": str(legacy)}
    got = sync._openclaw_sessions_dir(paths, {})
    assert Path(got) == ocs.mirror_sessions_dir()
    assert paths["sessions_dir"] == got
    # Without state: plain lookup, same answer, no DB work.
    assert sync._openclaw_sessions_dir() == got

    # An install still writing .jsonl keeps using the real directory.
    (legacy / "live.jsonl").write_text("{}\n")
    assert sync._openclaw_sessions_dir(paths, {}) == str(legacy)
    assert paths["sessions_dir"] == str(legacy)


def test_sync_sessions_ingests_sqlite_transcripts(openclaw_home, monkeypatch):
    from clawmetry import sync
    _add_events(ocs.agent_db_path(openclaw_home),
                [_event(0), _event(1, "assistant")])
    flushed: list = []
    monkeypatch.setattr(sync, "_sync_allowed", lambda: True)
    monkeypatch.setattr(
        sync, "_flush_session_batch",
        lambda batch, fname, *a, **k: flushed.append((fname, list(batch))))
    monkeypatch.setattr(sync, "_sync_trajectory_context", lambda *a, **k: 0)

    paths = {"sessions_dir": str(openclaw_home / "agents" / "main" / "sessions")}
    state: dict = {}
    config = {"api_key": "k", "node_id": "n"}
    assert sync.sync_sessions(config, state, paths) == 2
    assert flushed[0][0] == f"{SID}.jsonl"
    assert [e["id"] for e in flushed[0][1]] == ["ev-0", "ev-1"]
    # Second cycle: cursor held, nothing re-sent.
    assert sync.sync_sessions(config, state, paths) == 0


def test_mirror_reads_a_store_without_event_zstd(openclaw_home_pre_zstd):
    """2026.9.2 (agent schema 19) has no transcript_events.event_zstd.

    The column arrived with 2026.9.6 / schema 23. Selecting it from an
    older store raised ``no such column: event_zstd``, sync_mirror caught
    that and returned None, and the whole mirror came out empty on exactly
    the version ``.github/actions/setup-openclaw`` pins.
    """
    db = ocs.agent_db_path(openclaw_home_pre_zstd)
    cols = {
        row[1]
        for row in sqlite3.connect(db).execute(
            "PRAGMA table_info(transcript_events)")
    }
    assert "event_zstd" not in cols, (
        "fixture no longer models the pre-2026.9.6 schema; this test would "
        "pass vacuously"
    )

    _add_events(db, [_event(0), _event(1, "assistant")])
    out = ocs.sync_mirror(openclaw_home_pre_zstd, {})
    assert out is not None, "mirror pass gave up on a store it can read"
    assert _ids(Path(out) / f"{SID}.jsonl") == ["ev-0", "ev-1"]
    index = json.loads(
        (Path(out) / "sessions.json").read_text(encoding="utf-8"))
    assert index["agent:main:main"]["sessionId"] == SID


def test_session_header_cwd_reaches_the_sessions_row(openclaw_home, monkeypatch, tmp_path):
    """OpenClaw records a session's working directory once, on the v4
    ``{"type": "session", ..., "cwd": ...}`` header that opens every
    transcript (clawmetry-pro#228). The mirror must keep that line and the
    local ingest must harvest it into ``sessions.cwd``, or OpenClaw sessions
    stay a wall of UUIDs with no workspace scan."""
    import importlib

    from clawmetry import sync

    header = {"type": "session", "version": 4, "id": SID,
              "timestamp": "2026-10-01T22:23:59.000Z",
              "cwd": "/Users/test/.openclaw/workspace"}
    _add_events(ocs.agent_db_path(openclaw_home),
                [header, _event(0), _event(1, "assistant")])

    monkeypatch.setenv("CLAWMETRY_LOCAL_STORE_PATH", str(tmp_path / "events.duckdb"))
    monkeypatch.setenv("CLAWMETRY_LOCAL_STORE_READ", "1")
    import clawmetry.local_store as ls
    importlib.reload(ls)
    ls.mark_writer_owner()
    store = ls.get_store()

    flushed: list = []
    monkeypatch.setattr(sync, "_sync_allowed", lambda: True)
    monkeypatch.setattr(
        sync, "_flush_session_batch",
        lambda batch, fname, *a, **k: flushed.append((fname, list(batch))))
    monkeypatch.setattr(sync, "_sync_trajectory_context", lambda *a, **k: 0)
    paths = {"sessions_dir": str(openclaw_home / "agents" / "main" / "sessions")}
    assert sync.sync_sessions({"api_key": "k", "node_id": "n"}, {}, paths) == 3

    fname, batch = flushed[0]
    # The mirror kept the header as the first line of the transcript.
    assert batch[0]["type"] == "session"
    assert batch[0]["cwd"] == "/Users/test/.openclaw/workspace"

    # The sessions row itself comes from sessions.json (no cwd there); the
    # transcript ingest fills the location in afterwards.
    store.ingest_sessions_batch([{"agent_type": "openclaw", "session_id": SID,
                                  "node_id": "n", "status": "done"}])
    sync._local_ingest_session_batch(batch, fname, "n", None)
    row = next(r for r in store.query_sessions_table(limit=50)
               if r.get("session_id") == SID)
    assert row.get("cwd") == "/Users/test/.openclaw/workspace"


@pytest.mark.parametrize("agent", ["main", "research"])
def test_native_mirror_scrubs_actual_files_but_keeps_identity_usage_and_control(openclaw_home, agent):
    import shutil
    from clawmetry import sync
    from clawmetry.openclaw_sources import session_id
    secret = "ghp_1234567890abcdefghijklmnopqrstuvwxyz"
    db = ocs.agent_db_path(openclaw_home, agent)
    if agent != "main":
        db.parent.mkdir(parents=True)
        shutil.copyfile(ocs.agent_db_path(openclaw_home), db)
    con = sqlite3.connect(db)
    key = f"agent:{agent}:main"
    metadata = {"sessionId": SID, "subject": secret, secret: "private-root-key-name",
                "metadata": {"hint": secret, secret: "private-key-name"}}
    con.execute("UPDATE session_nodes SET session_key=?, entry_json=?", (key, json.dumps(metadata)))
    con.execute("UPDATE session_windows SET session_key=?, display_name=?", (key, secret))
    event = _event(0, "assistant")
    event[secret] = "private-envelope-key"
    event["message"][secret] = "private-message-key"
    event["message"]["content"] = [{"type": "toolCall", "id": "real-tool-call", "name": "read",
                                   "arguments": {"credential": secret, "metadata": {"id": secret}}},
                                  {"type": "text", "text": secret}]
    con.execute("INSERT INTO transcript_events VALUES(?,?,?,?,?)", (SID, 0, json.dumps(event), 0, None))
    con.execute("INSERT INTO transcript_event_identities VALUES(?,?,?)", (SID, event["id"], 0))
    context = {"type": "context.compiled", "sessionId": SID, "ts": event["timestamp"],
               "data": {"systemPrompt": secret, "tools": [{"description": secret}]}}
    con.execute("INSERT INTO trajectory_runtime_events VALUES(?,?,?,?,?)", (SID, 2, "owned-run", json.dumps(context), 0))
    con.commit()
    con.close()
    state = {}
    out = Path(ocs.sync_mirror(openclaw_home, state, agent))
    for file in (out / f"{SID}.jsonl", out / f"{SID}.trajectory.jsonl", out / "sessions.json"):
        assert secret not in file.read_text()
    clean = _lines(out / f"{SID}.jsonl")[0]
    assert clean["id"] == event["id"] and clean["timestamp"] == event["timestamp"]
    assert clean["message"]["model"] == event["message"]["model"]
    assert clean["message"]["usage"] == event["message"]["usage"]
    assert clean["message"]["content"][0]["id"] == "real-tool-call"
    index = json.loads((out / "sessions.json").read_text())
    assert index[key]["sessionId"] == SID
    assert sync._openclaw_task_lookup(session_id(agent, SID)) == key


def test_mirror_strict_failure_withholds_fields_and_explicit_optout_is_respected(openclaw_home, monkeypatch):
    from clawmetry import redaction
    secret = "ghp_1234567890abcdefghijklmnopqrstuvwxyz"
    event = _event(0)
    event["message"]["content"] = secret
    _add_events(ocs.agent_db_path(openclaw_home), [event])
    monkeypatch.setattr(redaction, "scrub_payload", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("failed")))
    out = Path(ocs.sync_mirror(openclaw_home, {}))
    clean = _lines(out / f"{SID}.jsonl")[0]
    assert clean["id"] == event["id"]
    assert secret not in json.dumps(clean)
    assert clean["message"]["content"] == redaction.WITHHELD_ERROR
    monkeypatch.setenv("CLAWMETRY_REDACT", "0")
    ocs._fingerprints.clear()
    # A new source record must honor an explicit policy optout.
    raw = _event(1)
    raw["message"]["content"] = secret
    _add_events(ocs.agent_db_path(openclaw_home), [raw], start=1)
    ocs.sync_mirror(openclaw_home, {})
    assert secret in (out / f"{SID}.jsonl").read_text()


def test_legacy_cache_migration_is_bounded_and_atomic_after_failure(openclaw_home, monkeypatch):
    import time
    from clawmetry.openclaw_mirror_privacy import migrate_cache
    # Manufactured credential-shaped bytes confined to this owned legacy fixture.
    inert_canary = "ghp_" + "A" * 40
    out = ocs.mirror_sessions_dir()
    out.mkdir(parents=True)
    record = _event(0, "assistant")
    record["message"]["content"] = inert_canary
    legacy = out / f"{SID}.jsonl"
    legacy.write_text("".join(json.dumps(dict(record, id=f"legacy-{i}")) + "\n" for i in range(3)))
    index = out / "sessions.json"
    index.write_text(json.dumps({"agent:main:main": {"sessionId": SID, "subject": inert_canary}}))
    state = {}
    def budget():
        return {"rows": 1, "bytes": 4 * 1024 * 1024, "deadline": time.monotonic() + 8}
    assert not migrate_cache(out, state, budget())
    assert inert_canary in legacy.read_text()  # no partial replacement of published history
    for stage in out.glob(".cm-scrub-*"):
        assert inert_canary not in stage.read_text()
    original_replace = os.replace
    monkeypatch.setattr(os, "replace", lambda *a, **k: (_ for _ in ()).throw(OSError("retry")))
    with pytest.raises(OSError):
        migrate_cache(out, state, budget())
    monkeypatch.setattr(os, "replace", original_replace)
    state = json.loads(json.dumps(state))
    for _ in range(8):
        if migrate_cache(out, state, budget()):
            break
    assert inert_canary not in legacy.read_text() and inert_canary not in index.read_text()
    assert len(_lines(legacy)) == 3
    assert json.loads(index.read_text())["agent:main:main"]["sessionId"] == SID
    assert not list(out.glob(".cm-scrub-*"))


def test_legacy_oversized_cache_withholds_without_retaining_plaintext(openclaw_home):
    import time
    import tracemalloc
    from clawmetry.openclaw_mirror_privacy import migrate_cache
    out = ocs.mirror_sessions_dir()
    out.mkdir(parents=True)
    secret = "ghp_1234567890abcdefghijklmnopqrstuvwxyz"
    path = out / f"{SID}.jsonl"
    raw = _event(0)
    raw["message"]["content"] = secret + "x" * (8 * 1024 * 1024)
    path.write_text(json.dumps(raw) + "\n")
    del raw
    state = {}
    tracemalloc.start()
    for _ in range(12):
        if migrate_cache(out, state, {"rows": 5, "bytes": 4 * 1024 * 1024, "deadline": time.monotonic() + 8}):
            break
        state = json.loads(json.dumps(state))
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert peak < 5 * 1024 * 1024
    assert secret not in path.read_text()
    markers = _lines(path)
    assert len(markers) == 1 and markers[0]["type"] == "clawmetry.source.withheld"
    assert not markers[0]["clawmetry.source_coverage"]["payload_complete"]
    assert not list(out.glob(".cm-scrub-*"))


def test_unchanged_native_source_rechecks_optout_cache_when_redaction_is_enabled(openclaw_home, monkeypatch):
    secret = "ghp_1234567890abcdefghijklmnopqrstuvwxyz"
    record = _event(0, "assistant")
    record["message"]["content"] = secret
    _add_events(ocs.agent_db_path(openclaw_home), [record])
    state = {}
    monkeypatch.setenv("CLAWMETRY_REDACT", "0")
    out = Path(ocs.sync_mirror(openclaw_home, state))
    assert secret in (out / f"{SID}.jsonl").read_text()
    fingerprint = ocs._fingerprint(ocs.agent_db_path(openclaw_home))
    monkeypatch.delenv("CLAWMETRY_REDACT")
    for _ in range(8):
        ocs.sync_mirror(openclaw_home, state)
        state = json.loads(json.dumps(state))
    assert ocs._fingerprint(ocs.agent_db_path(openclaw_home)) == fingerprint
    assert secret not in (out / f"{SID}.jsonl").read_text()
    assert _ids(out / f"{SID}.jsonl") == ["ev-0"]


def test_orphan_profile_cache_is_migrated_without_native_source(openclaw_home):
    import time
    from clawmetry.openclaw_mirror_privacy import migrate_legacy_caches
    orphan = ocs.mirror_root() / "sources" / "retired-profile" / "agents" / "research" / "sessions"
    orphan.mkdir(parents=True)
    secret = "ghp_1234567890abcdefghijklmnopqrstuvwxyz"
    event = _event(0)
    event["message"]["content"] = secret
    path = orphan / f"{SID}.jsonl"
    path.write_text(json.dumps(event) + "\n")
    state = {}
    for _ in range(8):
        migrate_legacy_caches(ocs.mirror_root(), state, {
            "rows": 5, "bytes": 4 * 1024 * 1024, "deadline": time.monotonic() + 8})
        state = json.loads(json.dumps(state))
    assert secret not in path.read_text()
    assert _ids(path) == ["ev-0"]


def test_one_failed_mirror_stream_does_not_block_sibling_session(openclaw_home, monkeypatch):
    db = ocs.agent_db_path(openclaw_home)
    _add_events(db, [_event(0)])
    con = sqlite3.connect(db)
    con.execute("INSERT INTO session_windows(session_id, session_key) VALUES('z-sibling','agent:main:sibling')")
    con.execute("INSERT INTO transcript_events(session_id,seq,event_json,created_at) VALUES('z-sibling',0,?,0)", (json.dumps(_event(1)),))
    con.execute("INSERT INTO transcript_event_identities VALUES('z-sibling','ev-1',0)")
    con.commit()
    con.close()
    real = ocs._mirror_transcript
    def fail_one(conn, sid, out_dir, cur, budget):
        if sid == SID:
            raise OSError("temporary cache write failure")
        return real(conn, sid, out_dir, cur, budget)
    monkeypatch.setattr(ocs, "_mirror_transcript", fail_one)
    state = {}
    out = ocs.sync_mirror(openclaw_home, state)
    assert out is not None
    assert _ids(Path(out) / "z-sibling.jsonl") == ["ev-1"]
    assert state[ocs._STATE_KEY][str(db.resolve())][SID].get("seq", -1) == -1
    monkeypatch.setattr(ocs, "_mirror_transcript", real)
    ocs.sync_mirror(openclaw_home, state)
    assert _ids(Path(out) / f"{SID}.jsonl") == ["ev-0"]


def test_compressed_oversized_record_is_withheld_and_following_record_progresses(openclaw_home):
    import tracemalloc
    zstd = pytest.importorskip("zstandard")
    event = _event(0)
    event["message"]["content"] = "x" * (8 * 1024 * 1024)
    compressed = zstd.ZstdCompressor().compress(json.dumps(event).encode())
    del event
    db = ocs.agent_db_path(openclaw_home)
    con = sqlite3.connect(db)
    con.execute("INSERT INTO transcript_events(session_id,seq,event_zstd,created_at) VALUES(?,0,?,0)", (SID, compressed))
    con.execute("INSERT INTO transcript_event_identities VALUES(?, 'oversized-native', 0)", (SID,))
    con.commit()
    con.close()
    _add_events(db, [_event(1)], start=1)
    state = {}
    tracemalloc.start()
    out = ocs.sync_mirror(openclaw_home, state)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert peak < 5 * 1024 * 1024
    records = _lines(Path(out) / f"{SID}.jsonl")
    assert [row["id"] for row in records if "id" in row] == ["ev-1"]
    assert records[0]["type"] == "clawmetry.source.withheld"
    coverage = state[ocs._STATE_KEY][str(db.resolve())][SID]["withheld"]["0"]
    assert not coverage["payload_complete"] and not coverage["identity_verified"]
    assert coverage["reason"] == "native_decoded_record_exceeds_decode_budget"
    assert coverage["source_digest"]
    from clawmetry import sync
    metadata_coverage = []
    actual = list(sync._openclaw_metadata_lines([(Path(out) / f"{SID}.jsonl", 0)], metadata_coverage))
    assert len(actual) == 1 and len(metadata_coverage) == 1
    locator = metadata_coverage[0]["original_locator"]
    assert locator["native_session_id"] == SID and locator["native_seq"] == 0
    assert locator["source_locator_hash"] and not locator["payload_complete"]


@pytest.mark.parametrize("backend", ["zstandard", "stdlib"])
def test_bounded_decoder_small_multiframe_and_oversized_values(backend, monkeypatch):
    import sys
    import tracemalloc
    zstd = pytest.importorskip("zstandard")
    if backend == "stdlib":
        pytest.importorskip("compression.zstd")
        monkeypatch.setitem(sys.modules, "zstandard", None)
    small = b'{"id":"native-id","content":"small"}'
    compressed = zstd.ZstdCompressor().compress(small)
    assert ocs._zstd_decompress(compressed) == small
    assert ocs._zstd_decompress(compressed + compressed) == small + small
    oversized = zstd.ZstdCompressor().compress(b"x" * (8 * 1024 * 1024))
    tracemalloc.start()
    try:
        with pytest.raises(ocs._DecodedRecordTooLarge):
            ocs._zstd_decompress(oversized)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 5 * 1024 * 1024


def test_cache_append_rolls_back_partial_failed_write(tmp_path, monkeypatch):
    import builtins
    path = tmp_path / "owned-cache.jsonl"
    path.write_bytes(b'{"id":"durable"}\n')
    original_open = builtins.open
    class FailSecondWrite:
        def __init__(self, stream):
            self.stream = stream
            self.calls = 0
        def __getattr__(self, name):
            return getattr(self.stream, name)
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return self.stream.__exit__(*args)
        def write(self, data):
            self.calls += 1
            if self.calls == 2:
                self.stream.write(data[:4])
                raise OSError("temporary partial write")
            return self.stream.write(data)
    def fail_open(value, *args, **kwargs):
        stream = original_open(value, *args, **kwargs)
        return FailSecondWrite(stream) if value == path else stream
    monkeypatch.setattr(builtins, "open", fail_open)
    with pytest.raises(OSError):
        ocs._append_lines(path, ['{"id":"new-1"}', '{"id":"new-2"}'])
    assert path.read_bytes() == b'{"id":"durable"}\n'
    monkeypatch.setattr(builtins, "open", original_open)
    ocs._append_lines(path, ['{"id":"new-1"}', '{"id":"new-2"}'])
    assert _ids(path) == ["durable", "new-1", "new-2"]


def test_legacy_replacement_resets_staging_without_double_reading_its_budget(openclaw_home, monkeypatch):
    import time
    from clawmetry import native_journal
    from clawmetry.openclaw_mirror_privacy import migrate_cache
    out = ocs.mirror_sessions_dir()
    out.mkdir(parents=True)
    path = out / f"{SID}.jsonl"
    path.write_text("".join(json.dumps(_event(i)) + "\n" for i in range(3)))
    state = {}
    def budget():
        return {"rows": 1, "bytes": 4 * 1024 * 1024, "deadline": time.monotonic() + 8}
    assert not migrate_cache(out, state, budget())
    path.write_text("".join(json.dumps(dict(_event(i), id=f"new-{i}")) + "\n" for i in range(3)))
    calls = []
    real = native_journal.read_page
    def capture(*args, **kwargs):
        page = real(*args, **kwargs)
        calls.append(page["bytes_read"])
        return page
    monkeypatch.setattr(native_journal, "read_page", capture)
    migrate_cache(out, state, budget())
    assert len(calls) == 1
    for _ in range(5):
        if migrate_cache(out, state, budget()):
            break
    assert _ids(path) == ["new-0", "new-1", "new-2"]



def test_deep_native_json_withholds_safely_and_next_record_progresses(openclaw_home):
    db = ocs.agent_db_path(openclaw_home)
    import sys
    depth = sys.getrecursionlimit() + 100
    deep = '{"data":' + '[' * depth + '0' + ']' * depth + '}'
    con = sqlite3.connect(db)
    con.execute("INSERT INTO transcript_events(session_id,seq,event_json,created_at) VALUES(?,0,?,0)", (SID, deep))
    con.execute("INSERT INTO transcript_event_identities VALUES(?, 'deep-native', 0)", (SID,))
    con.commit()
    con.close()
    _add_events(db, [_event(1)], start=1)
    state = {}
    out = Path(ocs.sync_mirror(openclaw_home, state))
    records = _lines(out / f"{SID}.jsonl")
    assert records[0]["type"] == "clawmetry.source.withheld"
    assert records[0]["clawmetry.source_coverage"]["reason"] == "native_record_could_not_be_parsed"
    assert [row["id"] for row in records if "id" in row] == ["ev-1"]


def test_failed_native_cursor_stamp_does_not_publish_an_unacknowledged_append(openclaw_home):
    import time
    db = ocs.agent_db_path(openclaw_home)
    _add_events(db, [_event(0)])
    out = ocs.mirror_sessions_dir()
    out.mkdir(parents=True)
    actual = ocs._connect(db)
    class FailStamp:
        def execute(self, query, *args):
            if query.startswith("SELECT count(*) FROM transcript_events"):
                raise sqlite3.OperationalError("temporary native read failure")
            return actual.execute(query, *args)
    def budget():
        return {"rows": 5, "bytes": 4 * 1024 * 1024, "deadline": time.monotonic() + 8, "complete": True}
    cursor = {}
    try:
        with pytest.raises(sqlite3.OperationalError):
            ocs._mirror_transcript(FailStamp(), SID, out, cursor, budget())
        assert cursor.get("seq", -1) == -1
        assert not (out / f"{SID}.jsonl").exists()
        ocs._mirror_transcript(actual, SID, out, cursor, budget())
        assert _ids(out / f"{SID}.jsonl") == ["ev-0"]
    finally:
        actual.close()


def test_connect_and_sync_handle_uri_special_chars_in_path(tmp_path, monkeypatch):
    oc = tmp_path / "profile#1%20work" / ".openclaw"
    (oc / "agents" / "main" / "sessions").mkdir(parents=True)
    db = ocs.agent_db_path(oc)
    db.parent.mkdir(parents=True)
    conn = sqlite3.connect(db)
    conn.executescript(_SCHEMA)
    conn.execute("INSERT INTO session_nodes VALUES (?,?,?)", (
        "agent:main:main", SID, json.dumps({"sessionId": SID})))
    conn.execute("INSERT INTO session_windows VALUES (?,?,?,?,?,?,?,?,?,?)", (
        SID, "agent:main:main", 1, 2, 2, "done", "direct", "openai", "gpt-6-astra", "Hi"))
    conn.commit()
    conn.close()
    _add_events(db, [_event(0)])
    monkeypatch.setattr(ocs, "mirror_root", lambda: tmp_path / "mirror_uri")
    monkeypatch.setenv("CLAWMETRY_OPENCLAW_DIR", str(oc))
    ocs._fingerprints.clear()

    out = ocs.sync_mirror(oc, {})
    assert out is not None
    assert _ids(Path(out) / f"{SID}.jsonl") == ["ev-0"]


def test_mirror_handles_missing_identities_table_blob_event_json_and_corrupt_zstd(
    openclaw_home, monkeypatch
):
    db = ocs.agent_db_path(openclaw_home)
    con = sqlite3.connect(db)
    con.execute("DROP TABLE transcript_event_identities")
    con.execute(
        "INSERT INTO transcript_events(session_id,seq,event_json,created_at) VALUES(?,0,?,0)",
        (SID, json.dumps(_event(0))),
    )
    con.execute(
        "INSERT INTO transcript_events(session_id,seq,event_json,created_at) VALUES(?,1,?,0)",
        (SID, b"{not valid json"),
    )
    con.execute(
        "INSERT INTO transcript_events(session_id,seq,event_zstd,created_at) VALUES(?,2,?,0)",
        (SID, b"\x28\xb5\x2f\xfdcorrupt"),
    )
    con.execute(
        "INSERT INTO transcript_events(session_id,seq,event_json,created_at) VALUES(?,3,?,0)",
        (SID, json.dumps(_event(3, "assistant"))),
    )
    con.commit()
    con.close()

    monkeypatch.setattr(
        ocs, "_zstd_decompress",
        lambda blob: (_ for _ in ()).throw(OSError("corrupt zstd frame")),
    )
    state = {}
    out = ocs.sync_mirror(openclaw_home, state)
    assert out is not None
    rows = _lines(Path(out) / f"{SID}.jsonl")
    assert [r["id"] for r in rows if "id" in r] == ["ev-0", "ev-3"]
    withheld = [r for r in rows if r.get("type") == "clawmetry.source.withheld"]
    assert len(withheld) == 2
    assert all(
        r["clawmetry.source_coverage"]["reason"] == "native_record_could_not_be_parsed"
        for r in withheld
    )


def test_trajectory_mirror_filters_exact_context_compiled_type_and_handles_blob(openclaw_home):
    db = ocs.agent_db_path(openclaw_home)
    con = sqlite3.connect(db)
    con.execute(
        "INSERT INTO trajectory_runtime_events VALUES (?,?,?,?,0)",
        (SID, 2, "r1", json.dumps({
            "type": "session.note",
            "sessionId": SID,
            "text": 'mentioned "context.compiled" in prose',
        })),
    )
    con.execute(
        "INSERT INTO trajectory_runtime_events VALUES (?,?,?,?,0)",
        (SID, 3, "r1", json.dumps({
            "type": "context.compiled",
            "sessionId": SID,
            "seq": 2,
            "ts": "2026-10-01T22:25:00Z",
        }).encode("utf-8")),
    )
    con.commit()
    con.close()

    out = Path(ocs.sync_mirror(openclaw_home, {}))
    traj = _lines(out / f"{SID}.trajectory.jsonl")
    assert [t["type"] for t in traj] == ["context.compiled", "context.compiled"]
    assert [t["seq"] for t in traj] == [1, 3]


def test_write_index_skips_unsafe_sids_null_keys_and_handles_missing_index_tables(
    tmp_path, monkeypatch
):
    oc = tmp_path / "unsafe_idx" / ".openclaw"
    (oc / "agents" / "main" / "sessions").mkdir(parents=True)
    db = ocs.agent_db_path(oc)
    db.parent.mkdir(parents=True)
    con = sqlite3.connect(db)
    con.executescript("""
    CREATE TABLE session_nodes (session_key TEXT, current_session_id TEXT, entry_json TEXT);
    CREATE TABLE session_windows (session_id TEXT PRIMARY KEY, session_key TEXT,
      created_at INTEGER, updated_at INTEGER, transcript_updated_at INTEGER,
      status TEXT, chat_type TEXT, model_provider TEXT, model TEXT, display_name TEXT);
    CREATE TABLE transcript_events (session_id TEXT NOT NULL, seq INTEGER NOT NULL,
      event_json TEXT, created_at INTEGER NOT NULL, PRIMARY KEY (session_id, seq));
    """)
    con.execute("INSERT INTO session_nodes VALUES (?,?,?)", (
        "agent:main:main", SID, json.dumps({"sessionId": SID})))
    con.execute("INSERT INTO session_nodes VALUES (?,?,?)", (
        "agent:main:bad", "../escape", json.dumps({"sessionId": "../escape"})))
    con.execute("INSERT INTO session_nodes VALUES (?,?,?)", (
        None, SID, json.dumps({"sessionId": SID})))
    con.execute("INSERT INTO session_nodes VALUES (?,?,?)", (
        b"blob-key", SID, json.dumps({"sessionId": SID})))
    con.execute("INSERT INTO session_windows(session_id, session_key) VALUES (?,?)", (
        SID, "agent:main:main"))
    con.execute(
        "INSERT INTO transcript_events(session_id,seq,event_json,created_at) VALUES(?,0,?,0)",
        (SID, json.dumps(_event(0))),
    )
    con.commit()
    con.close()
    monkeypatch.setattr(ocs, "mirror_root", lambda: tmp_path / "mirror_unsafe")
    monkeypatch.setenv("CLAWMETRY_OPENCLAW_DIR", str(oc))
    ocs._fingerprints.clear()

    out = ocs.sync_mirror(oc, {})
    assert out is not None
    idx = json.loads((Path(out) / "sessions.json").read_text(encoding="utf-8"))
    assert list(idx.keys()) == ["agent:main:main"]
    assert idx["agent:main:main"]["sessionId"] == SID

    oc_min = tmp_path / "minimal" / ".openclaw"
    (oc_min / "agents" / "main" / "sessions").mkdir(parents=True)
    db_min = ocs.agent_db_path(oc_min)
    db_min.parent.mkdir(parents=True)
    con = sqlite3.connect(db_min)
    con.execute("""
    CREATE TABLE transcript_events (session_id TEXT NOT NULL, seq INTEGER NOT NULL,
      event_json TEXT, created_at INTEGER NOT NULL, PRIMARY KEY (session_id, seq))
    """)
    con.execute(
        "INSERT INTO transcript_events(session_id,seq,event_json,created_at) VALUES(?,0,?,0)",
        (SID, json.dumps(_event(0))),
    )
    con.commit()
    con.close()
    out_min = ocs.sync_mirror(oc_min, {})
    assert out_min is not None
    assert _ids(Path(out_min) / f"{SID}.jsonl") == ["ev-0"]


def test_sync_mirror_recovers_corrupt_state_rejects_unsafe_agent_id_and_scopes_fingerprints(
    openclaw_home, tmp_path, monkeypatch
):
    db = ocs.agent_db_path(openclaw_home)
    _add_events(db, [_event(0)])

    for bad_agent in ("", ".", "..", "../escape", "a/b", "a\\b", "a\x00b"):
        assert ocs.has_transcript_store(openclaw_home, bad_agent) is False
        assert ocs.sync_mirror(openclaw_home, {}, agent_id=bad_agent) is None

    corrupt_state = {
        ocs._STATE_KEY: "corrupt",
        "openclaw_sqlite_source_generation": "corrupt",
        "openclaw_sqlite_session_turn": 123,
        "openclaw_mirror_index_turn": "bad",
        "openclaw_mirror_index": [],
    }
    out = ocs.sync_mirror(openclaw_home, corrupt_state)
    assert out is not None
    assert _ids(Path(out) / f"{SID}.jsonl") == ["ev-0"]

    key = str(db.resolve())
    bad_cursor_state = {
        ocs._STATE_KEY: {key: {SID: {"seq": True, "tseq": "bad", "generation": "oops", "stream_turn": "x"}}},
    }
    ocs._fingerprints.clear()
    out2 = ocs.sync_mirror(openclaw_home, bad_cursor_state)
    assert out2 is not None
    assert _ids(Path(out2) / f"{SID}.jsonl") == ["ev-0"]

    monkeypatch.setattr(ocs, "mirror_root", lambda: tmp_path / "mirror_second_root")
    out3 = ocs.sync_mirror(openclaw_home, {})
    assert out3 is not None
    assert (Path(out3) / "sessions.json").is_file()
    assert _ids(Path(out3) / f"{SID}.jsonl") == ["ev-0"]
