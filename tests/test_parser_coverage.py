"""Parser counts at discovery, decode and rejection, before usage ingestion."""

import json
import shutil
import subprocess
from types import SimpleNamespace

import pytest
from flask import Flask

from clawmetry import entitlements, local_store, parser_coverage as coverage, sync
from clawmetry.adapters.base import Session
from routes import usage


@pytest.fixture
def store(monkeypatch, tmp_path):
    monkeypatch.setattr(local_store, "DB_PATH", tmp_path / "coverage.duckdb")
    db = local_store.LocalStore()
    monkeypatch.setattr(local_store, "get_store", lambda: db)
    yield db
    db.stop()


def test_latest_scan_and_success(store):
    assert coverage.snapshot() == {}
    assert coverage.status(None) == "unknown"
    coverage.record_scan("codex", files_seen=1, files_parsed=1, errors=0)
    first = coverage.snapshot()["codex"]
    assert first["status"] == "healthy"
    success = first["last_success_at"]
    assert success and success == first["last_attempt_at"]
    for counters, expected in [
        (dict(files_seen=0), "idle"),
        (dict(files_seen=2, files_unchanged=2), "idle"),
        (dict(files_seen=2, files_parsed=0, errors=2), "failed"),
        (dict(records_parsed=1, errors=1), "partial"),
        (dict(records_parsed=1, records_dropped={"malformed": 1}), "partial"),
    ]:
        coverage.record_scan("codex", **counters)
        row = coverage.snapshot()["codex"]
        assert row["status"] == expected
        assert row["last_attempt_at"] > success
        assert row["last_success_at"] == success
    coverage.record_scan("codex", records_parsed=2, records_dropped={"withheld": 1})
    row = coverage.snapshot()["codex"]
    assert row["status"] == "partial"
    assert row["last_success_at"] > success
    assert "files_seen" not in row
    assert store._fetch("SELECT count(*) FROM parser_coverage", []) == [(1,)]


def test_empty_scan_requires_a_detected_source(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(coverage, "record_scan", lambda rt, **kw: calls.append((rt, kw)))
    monkeypatch.setattr(sync, "_sync_allowed", lambda: True)
    monkeypatch.setattr(sync, "_openclaw_state_sqlite", lambda: tmp_path / "missing")
    monkeypatch.setattr(sync, "_openclaw_source_files", lambda *args: [])
    monkeypatch.setattr(sync, "_sync_trajectory_context", lambda *args, **kwargs: 0)
    sources = []
    monkeypatch.setattr(sync, "_openclaw_session_sources", lambda *args: sources)
    config = {"api_key": "", "node_id": "n"}
    sync.sync_sessions(config, {}, {})
    assert calls == []
    sources.append({"agent": "main", "directory": str(tmp_path)})
    sync.sync_sessions(config, {}, {})
    assert len(calls) == 1 and calls[0][0] == "openclaw"
    assert coverage.status(calls[0][1]) == "idle"


def test_openclaw_pages_count_files_once(store, monkeypatch, tmp_path):
    path = tmp_path / "private.jsonl"
    path.write_text('{}\n{}\nbad\n{"type":"clawmetry.source.withheld"}\n')
    source = {"agent": "main", "key": "main"}
    monkeypatch.setattr(sync, "_sync_allowed", lambda: True)
    monkeypatch.setattr(sync, "_openclaw_source_files", lambda *a: [(source, str(path), 0)])
    monkeypatch.setattr(sync, "_openclaw_session_sources", lambda *a: [])
    monkeypatch.setattr(sync, "_openclaw_source_subagent", lambda *a: None)
    monkeypatch.setattr(sync, "_flush_session_batch", lambda *a: None)
    monkeypatch.setattr(sync, "BATCH_SIZE", 1)
    state = {}
    config = {"api_key": "", "node_id": "n"}
    sync.sync_sessions(config, state, {})
    row = coverage.snapshot()["openclaw"]
    assert row["files_seen"] == row["files_parsed"] == 1
    assert row["records_read"] == 4 and row["records_parsed"] == 2
    assert row["records_dropped"] == {"malformed": 1, "withheld": 1}
    assert row["errors"] == 1 and row["last_success_at"] is None
    assert "private" not in json.dumps(row)
    sync.sync_sessions(config, state, {})
    row = coverage.snapshot()["openclaw"]
    assert row["files_unchanged"] == 1 and row["status"] == "idle"


def test_detected_without_usage_and_counts_only(store, monkeypatch):
    class Codex:
        name = "codex"

        def detect(self):
            return SimpleNamespace(detected=True)

        def list_sessions(self, limit):
            return [Session(self.name, "private.jsonl")]

        def list_events(self, session_id, limit):
            raise ValueError("/home/secret/private.jsonl")

    monkeypatch.setattr(sync, "_sync_allowed", lambda: True)
    monkeypatch.setattr(sync, "_family_adapter_classes", lambda: [Codex])
    monkeypatch.setattr(sync, "_openclaw_spawned_claude_ids", set)
    monkeypatch.setattr(entitlements, "get_entitlement", lambda: None)
    sync.sync_family_runtimes({"node_id": "n"}, {}, {})
    coverage.record_scan("claude_code", records_parsed=3, filename="private.jsonl",
                         records_dropped={"invalid": 1, "/home/secret/private.jsonl": 2})
    for runtime in ("claude_code", "goose"):
        store.ingest(dict(id=runtime, session_id=runtime + ":one", node_id="n",
                          event_type="assistant", ts="2026-12-01T12:00:00",
                          model="sample", token_count=7, data={}))
    store.flush()
    rows = coverage.snapshot()
    assert rows["codex"]["status"] == "failed"
    assert rows["claude_code"]["records_dropped"] == {"invalid": 1, "other": 2}
    monkeypatch.setattr(usage, "is_local_store_read_enabled", lambda: True)
    monkeypatch.setattr(usage, "_ls_get_store", lambda: store)
    monkeypatch.setattr(usage, "_ls_call", lambda method: getattr(store, method)())
    with Flask(__name__).test_request_context("/api/runtime-summary"):
        local = usage.api_runtime_summary().get_json()["runtimes"]
    cloud = sync._build_runtime_summary()
    for summary in (local, cloud):
        assert summary["codex"]["sessions"] == 0
        assert summary["claude_code"]["tokens"] == 7
        assert "parserCoverage" not in summary["goose"]
        for runtime, row in rows.items():
            assert summary[runtime]["parserCoverage"] == row
    persisted = store._fetch("SELECT * FROM parser_coverage", [])
    assert "status" not in str(persisted)
    for payload in (persisted, rows, local, cloud):
        assert "private.jsonl" not in json.dumps(payload)
        assert "/home/secret" not in json.dumps(payload)


@pytest.mark.skipif(not shutil.which("node"), reason="Node is unavailable")
def test_overview_only_shows_measured_counts():
    script = """
    global.window = {};
    require('./clawmetry/static/js/provenance.js');
    const render = window.cmProv.parserCoverage;
    console.log(render('openclaw', {files_seen:2, files_parsed:1, status:'partial',
      records_dropped:{malformed:2}, last_success_at:'2026-12-01T00:00:00Z'}));
    console.log(render('codex', {records_parsed:3, status:'healthy'}));
    """
    journal, adapter = subprocess.check_output(["node", "-e", script], text=True).splitlines()
    assert "partial" in journal and "1/2 files parsed" in journal
    assert "2 dropped (2 malformed)" in journal and "2026" in journal
    assert "3 records parsed" in adapter and "Last success unknown" in adapter
    assert "files" not in adapter and "dropped" not in adapter


def test_cloud_coverage_projection(monkeypatch):
    monkeypatch.setattr(coverage, "snapshot", lambda: {
        "codex": {"status": "partial", "records_read": 12, "path": "/private"},
        "/bad/path": {"errors": 1}})
    assert coverage.heartbeat() == {"codex": {"status": "partial", "records_read": 12}}
