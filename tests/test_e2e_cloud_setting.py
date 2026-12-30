"""Cloud encryption policy at the daemon upload boundaries."""
import json
from unittest.mock import Mock

import pytest


@pytest.fixture
def node(tmp_path, monkeypatch):
    from clawmetry import config, local_store, sync

    monkeypatch.setattr(sync, "_CLOUD_E2E_CACHE_PATH", str(tmp_path / "cloud_e2e.json"))
    monkeypatch.setattr(sync, "_e2e_refresh", {})
    monkeypatch.setattr(sync, "_e2e_transition", False)
    monkeypatch.setattr(sync, "_e2e_write_failed", False)
    monkeypatch.setattr(sync, "_brain_push_state", {})
    monkeypatch.setattr(sync, "_memory_push_state", {})
    monkeypatch.setattr(sync, "_Q1_LAST_PUSH", {})
    monkeypatch.setattr(sync, "_LAST_HEARTBEAT_RESPONSE", None)
    monkeypatch.setattr(sync, "_sync_allowed", lambda: True)
    monkeypatch.setattr(config, "is_cloud_disabled", lambda: False)
    monkeypatch.setattr(local_store, "get_store", Mock(return_value=Mock()))
    monkeypatch.setattr(sync, "_post", Mock(return_value={}))
    return sync, {"node_id": "n", "api_key": "test", "encryption_key": sync.generate_encryption_key()}


def test_only_explicit_false_disables(node, tmp_path):
    sync, config = node
    path = tmp_path / "cloud_e2e.json"
    assert sync._e2e_setting_from_cloud() is None
    assert sync._e2e_encryption_enabled(config)
    for invalid in ("{", "null", "[]", "{}", '{"e2e_enabled": 0}', '{"e2e_enabled": "false"}'):
        path.write_text(invalid)
        assert sync._e2e_setting_from_cloud() is None
        assert sync._e2e_encryption_enabled(config)
    path.write_text('{"e2e_enabled": false}')
    assert not sync._e2e_encryption_enabled(config)


def test_mirror_only_on_change(node, tmp_path):
    sync, config = node
    path = tmp_path / "cloud_e2e.json"
    for enabled in (False, True):
        response = {"e2e_enabled": enabled}
        sync._mirror_heartbeat_e2e(response, config)
        assert sync._e2e_transition
        assert sync._e2e_setting_from_cloud() is enabled
        assert json.loads(path.read_text())["updated_at"] > 0
        assert sync._e2e_encryption_enabled({"node_id": "other"})
        sync._e2e_transition = False
        before = path.stat()
        sync._mirror_heartbeat_e2e(response, config)
        assert not sync._e2e_transition
        assert path.stat().st_ino == before.st_ino
        assert path.stat().st_mtime_ns == before.st_mtime_ns


@pytest.mark.parametrize("response", [
    None, {}, {"_cloud_disabled": True}, {"e2e_enabled": 0},
    {"e2e_enabled": 1}, {"e2e_enabled": "true"}, {"e2e_enabled": None},
])
def test_invalid_reply_preserves_mirror(node, response, tmp_path):
    sync, config = node
    sync._mirror_heartbeat_e2e({"e2e_enabled": False}, config)
    sync._e2e_transition = False
    path = tmp_path / "cloud_e2e.json"
    before = path.stat()
    sync._mirror_heartbeat_e2e(response, config)
    assert not sync._e2e_encryption_enabled(config)
    assert not sync._e2e_transition
    assert path.stat().st_ino == before.st_ino and path.stat().st_mtime_ns == before.st_mtime_ns


def test_failed_reenable_write_fails_closed(node, monkeypatch):
    sync, config = node
    sync._mirror_heartbeat_e2e({"e2e_enabled": False}, config)
    monkeypatch.setattr(sync.os, "replace", Mock(side_effect=OSError))
    sync._mirror_heartbeat_e2e({"e2e_enabled": True}, config)
    assert sync._e2e_encryption_enabled(config)


def test_heartbeat_reports_current_mode_and_applies_response(node, monkeypatch):
    sync, config = node
    for name in dir(sync):
        if name.endswith("_cache_pushes") or name in (
            "_detect_ollama_for_heartbeat", "_build_node_meta", "_install_id_for_heartbeat",
            "_detect_runtimes_for_heartbeat", "_heartbeat_stuck_payload", "_runtime_tools_payload",
            "_heartbeat_limits_payload", "_detect_agent_install_for_heartbeat",
            "_build_billing_payload", "_collect_activity_counters_today",
        ):
            monkeypatch.setattr(sync, name, Mock(return_value=[]))
    scans = {"codex": {"status": "healthy"}}
    monkeypatch.setattr(sync.parser_coverage, "heartbeat", lambda: scans)
    for expected in (True, False, True):
        sync._post.return_value = {"e2e_enabled": not expected}
        assert sync.send_heartbeat(config)
        path, body, _ = sync._post.call_args.args
        assert path == "/ingest/heartbeat"
        assert body["parser_coverage"] == scans
        assert body["encrypted"] is expected
        assert body["e2e"] is expected


def test_brain_refreshes_unchanged_events_once_per_transition(node, monkeypatch):
    sync, config = node
    events = [{"id": "one"}]
    monkeypatch.setattr(sync, "_build_brain_events", lambda: events)
    keyless = dict(config, encryption_key=None)
    assert sync._build_brain_cache_pushes(keyless) == []
    for enabled in (True, False, True):
        sync._mirror_heartbeat_e2e({"e2e_enabled": enabled}, config)
        entry, = sync._build_brain_cache_pushes(config if enabled else keyless)
        assert ("blob" in entry) is enabled
        assert ("plain" in entry) is not enabled
        data = sync.decrypt_payload(entry["blob"], config["encryption_key"]) if enabled else entry["plain"]
        assert data["events"] == events
        assert not sync._e2e_transition
        sync._commit_cache_push_gates()
        assert sync._build_brain_cache_pushes(config) == []


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("subagent_id", [None, "child"])
def test_events(node, monkeypatch, enabled, subagent_id):
    sync, config = node
    monkeypatch.setattr(sync, "_local_ingest_session_batch", Mock())
    sync._mirror_heartbeat_e2e({"e2e_enabled": enabled}, config)
    events = [{"id": "one"}]
    key = config["encryption_key"]
    sync._flush_session_batch(events, "file", "test", key, "n", subagent_id)
    path, body, _ = sync._post.call_args.args
    assert path == "/ingest/events"
    expected = {"events": events, "node_id": "n", "session_file": "file"}
    if subagent_id:
        expected["subagent_id"] = subagent_id
    if enabled:
        assert body["encrypted"] is True and "events" not in body
        assert sync.decrypt_payload(body["blob"], key) == expected
    else:
        assert body == {**expected, "encrypted": False}


def _stream_one_line(sync, config, tmp_path, monkeypatch):
    class StopStream(BaseException):
        pass

    # Run the worker synchronously. Append after its initial seek to EOF.
    path = tmp_path / "agent.log"
    path.touch()

    def on_sleep(_delay):
        if path.stat().st_size:
            raise StopStream
        with path.open("a") as log:
            log.write("hello\n")

    monkeypatch.setattr(sync.threading.Thread, "start", lambda self: None)
    monkeypatch.setattr(sync, "STREAM_INTERVAL", 0)
    monkeypatch.setattr(sync.time, "sleep", on_sleep)
    worker = sync.start_log_streamer(config, {"log_dir": str(tmp_path)})
    with pytest.raises(StopStream):
        worker.run()


@pytest.mark.parametrize("endpoint", ["/ingest/stream", "/ingest/logs"])
@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("has_key", [True, False])
def test_log_upload(node, tmp_path, monkeypatch, endpoint, enabled, has_key):
    sync, config = node
    if not has_key:
        config.pop("encryption_key")
    sync._mirror_heartbeat_e2e({"e2e_enabled": enabled}, config)
    sync._post.return_value = {"e2e_enabled": not enabled}
    monkeypatch.setattr(sync, "encrypt_payload", Mock(return_value="sealed"))
    monkeypatch.setattr(sync, "_NO_KEY_REFUSALS", {})
    if endpoint == "/ingest/stream":
        _stream_one_line(sync, config, tmp_path, monkeypatch)
        payload = plain = {"node_id": "n", "lines": ["hello"]}
    else:
        entries = [{"message": "hello"}]
        sync._flush_log_batch(entries, "agent.log", config)
        payload = {"node_id": "n", "lines": entries, "log_file": "agent.log"}
        plain = {"node_id": "n", "lines": entries, "encrypted": False}
    if sync._post.called:
        assert sync._e2e_encryption_enabled(config) is not enabled
    if not enabled:
        sync.encrypt_payload.assert_not_called()
        sync._post.assert_called_once_with(endpoint, plain, "test")
    elif has_key:
        sync.encrypt_payload.assert_called_once_with(payload, config["encryption_key"])
        body = {"node_id": "n", "encrypted": True, "blob": "sealed"}
        sync._post.assert_called_once_with(endpoint, body, "test")
    else:
        sync.encrypt_payload.assert_not_called()
        sync._post.assert_not_called()


def test_plain_event_post_failure(node, monkeypatch):
    sync, config = node
    sync._mirror_heartbeat_e2e({"e2e_enabled": False}, config)
    monkeypatch.setattr(sync, "_local_ingest_session_batch", Mock())
    monkeypatch.setattr(sync, "_dlq_enqueue_encryption_failure", Mock())
    monkeypatch.setattr(sync, "encrypt_payload", Mock())
    sync._post.side_effect = OSError
    sync._flush_session_batch([{}], "file", "test", None, "n")
    sync.encrypt_payload.assert_not_called()
    assert sync._dlq_enqueue_encryption_failure.call_args.kwargs["kind"] == "post_failure"


def test_plain_snapshot_without_key(node, tmp_path, monkeypatch):
    from clawmetry import local_store

    monkeypatch.setattr(local_store, "get_store", lambda **kwargs: None)
    sync, config = node
    config.pop("encryption_key")
    sync._mirror_heartbeat_e2e({"e2e_enabled": False}, config)
    paths = {"workspace": str(tmp_path), "sessions_dir": str(tmp_path)}
    sync._post.return_value = {"e2e_enabled": True}
    assert sync.sync_system_snapshot(config, {"spending": {}}, paths) == 1
    assert sync._e2e_encryption_enabled(config)
    path, body, _ = sync._post.call_args.args
    assert path == "/ingest/system-snapshot"
    assert body["node_id"] == "n" and body["encrypted"] is False
    assert isinstance(body["snapshot"], dict) and "blob" not in body


def test_plain_pending_result_without_key(node, monkeypatch):
    sync, config = node
    config.pop("encryption_key")
    sync._mirror_heartbeat_e2e({"e2e_enabled": False}, config)
    monkeypatch.setattr(sync, "_build_brain_events", lambda: [{"id": "one"}])
    query = {"id": "q", "shape": "events", "cache_key": "brain:test:n:recent"}
    sync._post.return_value = {"e2e_enabled": True}
    sync._dispatch_pending_queries(config, [query])
    assert sync._e2e_encryption_enabled(config)
    path, body, _ = sync._post.call_args.args
    assert path == "/ingest/cache"
    assert body["cache_key"] == query["cache_key"] and body["ttl"] == 3600
    assert body["plain"]["events"] == [{"id": "one"}] and "blob" not in body


@pytest.mark.parametrize("enabled", [False, True])
def test_session_label_and_intent(node, tmp_path, monkeypatch, enabled):
    from clawmetry import local_store

    sync, config = node
    sync._mirror_heartbeat_e2e({"e2e_enabled": enabled}, config)
    source = {"directory": str(tmp_path), "key": "main", "agent": "main"}
    session = tmp_path / "session123.jsonl"
    session.write_text(json.dumps({"type": "session", "label": "Example title"}) + "\n")
    monkeypatch.setattr(sync, "_openclaw_session_sources", lambda **kwargs: [source])
    monkeypatch.setattr(sync, "_list_session_jsonls", lambda directory: [str(session)])
    monkeypatch.setattr(sync, "_local_ingest_sessions_batch", Mock())
    monkeypatch.setattr(sync, "_annotate_public_share", Mock())
    writer = local_store.get_store()
    writer.query_session_intents.return_value = {"session123": "Example intent"}
    writer.query_session_git_counts.return_value = {}
    assert sync.sync_session_metadata(config) == 1
    path, body, _ = sync._post.call_args.args
    assert path == "/ingest/sessions"
    row, = body["sessions"]
    assert row["cost_origin"] == "unknown"
    assert "intent" not in row
    if enabled:
        assert row["display_name"] != "Example title"
        assert row["display_name_blob"] and row["intent_blob"]
    else:
        assert row["display_name"] == "Example title"
        assert row["display_name_blob"] is None and "intent_blob" not in row


@pytest.mark.parametrize("enabled", [True, False])
def test_events_refresh_all_gates_once(node, monkeypatch, enabled):
    sync, config = node
    monkeypatch.setattr(sync, "_local_ingest_session_batch", Mock())
    sync._mirror_heartbeat_e2e({"e2e_enabled": not enabled}, config)
    sync._e2e_transition = False
    sync._e2e_refresh.clear()
    for gate in (sync._brain_push_state, sync._memory_push_state):
        gate.update(fingerprint="old", pending=("old", 1))
    sync._Q1_LAST_PUSH["shape"] = 1
    sync._post.return_value = {"e2e_enabled": enabled}
    sync._flush_session_batch([{}], "file", "test", config["encryption_key"], "n")
    assert sync._e2e_encryption_enabled(config) is enabled
    assert sync._e2e_transition
    sync._commit_cache_push_gates()
    for gate in (sync._brain_push_state, sync._memory_push_state):
        assert gate["fingerprint"] is None and "pending" not in gate
    assert not sync._Q1_LAST_PUSH
    monkeypatch.setattr(sync, "_build_brain_events", lambda: [{"id": "one"}])
    rows = [{"path": "/m/a.md", "sha256": "h", "blob": b"x", "root": "/m"}]
    monkeypatch.setattr(sync, "_memory_rows_by_runtime", lambda store: rows)
    for build in (sync._build_brain_cache_pushes, sync._build_memory_cache_pushes):
        entry, = build(config)
        assert ("blob" in entry) is enabled
        assert ("plain" in entry) is not enabled
        sync._commit_cache_push_gates()
        assert not build(config)
    # The transition arms one-shot loop gates, consumed by the first due check.
    assert sync._STALL_WATCH.pop("e2e_refresh_snapshot", False)
    assert not sync._STALL_WATCH.pop("e2e_refresh_snapshot", False)
    assert sync._STALL_WATCH.pop("e2e_refresh_family", False)
    assert not sync._STALL_WATCH.pop("e2e_refresh_family", False)


def test_metadata_refresh_keeps_event_cursor(node, monkeypatch, tmp_path):
    from clawmetry import local_store

    sync, config = node
    monkeypatch.setenv("CLAWMETRY_RESYNC_RECENT_SESSIONS", "0")
    source = {"directory": str(tmp_path), "key": "main", "agent": "main"}
    session = tmp_path / "session123.jsonl"
    session.write_text(json.dumps({"type": "session", "label": "Example title"}) + "\n")
    monkeypatch.setattr(sync, "_openclaw_session_sources", lambda **kwargs: [source])
    monkeypatch.setattr(sync, "_list_session_jsonls", lambda directory: [str(session)])
    monkeypatch.setattr(sync, "_local_ingest_sessions_batch", Mock())
    monkeypatch.setattr(sync, "_annotate_public_share", Mock())
    local_store.get_store().query_session_intents.return_value = {}
    state = {"last_event_ids": {"session123": 42}}
    for enabled in (True, False, True):
        sync._mirror_heartbeat_e2e({"e2e_enabled": enabled}, config)
        assert sync.sync_session_metadata(config, state) == 1
        row, = sync._post.call_args.args[1]["sessions"]
        assert bool(row["display_name_blob"]) is enabled
        assert sync.sync_session_metadata(config, state) == 0
        assert state["last_event_ids"] == {"session123": 42}


def test_family_refresh_skips_transcript_replay(node, monkeypatch):
    from clawmetry.adapters.base import Session
    from clawmetry import entitlements, local_store

    sync, config = node
    adapter = Mock()
    adapter.name = "goose"
    sessions = [
        Session("goose", sid, title="Private title", started_at=100, ended_at=200)
        for sid in ("current", "older", "unseen")
    ]
    adapter.list_sessions.side_effect = lambda limit: sessions[:limit]
    monkeypatch.setattr(sync, "_effective_family_limit", lambda runtime: 2)
    adapter.list_events.return_value = []
    monkeypatch.setattr(sync, "_family_adapter_classes", lambda: [lambda: adapter])
    monkeypatch.setattr(sync, "_ingest_keepalive_heartbeat", Mock())
    monkeypatch.setattr(sync, "_openclaw_spawned_claude_ids", set)
    monkeypatch.setattr(entitlements, "get_entitlement", Mock())
    state = {}
    for enabled in (True, False, True):
        sync._mirror_heartbeat_e2e({"e2e_enabled": enabled}, config)
        sync.sync_family_runtimes(config, state, {})
        rows = sync._post.call_args.args[1]["sessions"]
        assert [row["session_id"] for row in rows] == ["goose:current", "goose:older"]
        assert all(bool(row["title_blob"]) is enabled for row in rows)
        monkeypatch.setattr(sync, "_effective_family_limit", lambda runtime: 1)
        sync._post.reset_mock()
        sync.sync_family_runtimes(config, state, {})
        sync._post.assert_not_called()
    local_store.get_store().ingest_many.assert_not_called()


@pytest.mark.parametrize("env, flag, answer, expected", [
    ("OFF", True, None, False), ("0", True, None, False),
    ("false", True, None, False), ("No", True, None, False),
    ("ON", False, None, True), ("1", False, None, True),
    ("true", False, None, True), ("Yes", False, None, True),
    ("", False, None, False), ("", True, None, True),
    ("", None, "", True), ("", None, "n", False), ("", None, "No", False),
    ("", None, "yes", True), ("", None, "garbage", True),
])
def test_preference(monkeypatch, env, flag, answer, expected, capsys):
    import argparse
    from clawmetry import connect_e2e

    parser = argparse.ArgumentParser()
    connect_e2e.add_options(parser)
    args = parser.parse_args([] if flag is None else ["--e2e" if flag else "--no-e2e"])
    monkeypatch.setenv("CLAWMETRY_E2E", env)
    read = Mock(return_value=answer)
    monkeypatch.setattr("builtins.input", read)
    assert connect_e2e.preference(args, "cm_test", "cm_old", "n", True, input) is expected
    assert read.called == (answer is not None)
    if answer == "garbage":
        assert "Encryption stays on" in capsys.readouterr().out


@pytest.mark.parametrize("flag, flow, expected", [
    (False, "", False), (True, "", True), (None, "", True), (None, "reconnect", None),
    (None, "interactive", False), (None, "start_sync_now", True), (None, "defer_sync", True), (None, "keep_local", True),
])
def test_connect_auth_and_mirror(node, monkeypatch, tmp_path, capsys, flag, flow, expected):
    import argparse
    from clawmetry import cli, config, license, onboarding_state

    sync, _ = node
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CLAWMETRY_E2E", raising=False)
    monkeypatch.delenv("CM_KEY", raising=False)
    monkeypatch.setattr(config, "NOCLOUD_MARKER_PATH", str(tmp_path / "nocloud"))
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: bool(flow))
    if not flow:
        monkeypatch.setattr(cli, "open", Mock(side_effect=OSError), raising=False)
    read = Mock(return_value="n")
    monkeypatch.setattr("builtins.input", read)
    for name in ("_stop_existing_daemon", "_verify_key_ownership", "_keychain_set",
                 "_reset_family_sync_marks", "_activate_signup_trial"):
        monkeypatch.setattr(cli, name, Mock(return_value=False))
    monkeypatch.setattr(cli, "_keychain_get", lambda node: "")
    monkeypatch.setattr(config, "enable_cloud", lambda: False)
    monkeypatch.setattr(license, "auto_provision_pro", lambda *args: (False, ""))
    monkeypatch.setattr(onboarding_state, "record_choice", Mock())
    monkeypatch.setattr(sync, "get_machine_id", lambda: "machine")
    monkeypatch.setattr(sync, "save_config", Mock())
    sync._post.return_value = {"node_id": "assigned"}
    if flow == "reconnect":
        saved = tmp_path / ".clawmetry" / "config.json"
        saved.parent.mkdir(exist_ok=True)
        saved.write_text(json.dumps({"api_key": "cm_test", "node_id": "assigned"}))
    args = argparse.Namespace(key="cm_test", key_only=True, e2e=flag, enc_key="secret")
    if flow:
        setattr(args, flow, True)
    if flow == "keep_local":
        monkeypatch.setattr(cli, "_ensure_local_dashboard", lambda: True)
    cli._cmd_connect(args)
    assert read.call_count == int(flow == "interactive")
    path, body, _ = sync._post.call_args.args
    assert path == "/auth"
    if expected is None:
        assert "e2e_enabled" not in body
    else:
        assert body["e2e_enabled"] is expected
    assert sync.save_config.call_args.args[0]["encryption_key"]
    mirror = tmp_path / "cloud_e2e.json"
    assert mirror.exists() == (expected is False)
    assert ("Encryption is off for this node" in capsys.readouterr().out) == (expected is False)
    if expected is False:
        data = json.loads(mirror.read_text())
        assert data["node_id"] == "assigned" and data["e2e_enabled"] is False
        assert data["updated_at"] > 0
