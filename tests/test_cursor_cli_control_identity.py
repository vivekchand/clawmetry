"""The Cursor adapter and the process resolver must agree on session identity.

AC-PROM-010.1: only proven CLI identities reach the central process resolver.
"""

import json

import pytest

from clawmetry import process_control as pc


@pytest.fixture
def cli(monkeypatch, tmp_path):
    root = tmp_path / "chats"
    session = root / "workspace-hash" / "native-session"
    session.mkdir(parents=True)
    (session / "meta.json").write_text(json.dumps({"cwd": "/audit-project"}))
    monkeypatch.setenv("CLAWMETRY_CURSOR_CHATS_ROOT", str(root))
    calls = []

    def resolve(runtime, cwd):
        calls.append((runtime, cwd))
        return {"ok": True, "runtime": runtime, "pid": 4242, "cwd": cwd}

    monkeypatch.setattr(pc, "resolve_by_cwd", resolve)
    monkeypatch.setattr(pc, "platform_support", lambda: {"controllable": True})
    return calls


@pytest.mark.parametrize("session_id", [
    "native-session", "agent:native-session", "cursor:agent:native-session",
])
def test_native_adapter_and_persisted_cli_ids_reach_same_resolver(cli, session_id):
    result = pc.runtime_control_support("cursor", session_id, "/audit-project")
    assert result["controllable"] is True
    assert result["resolved_pid"] == 4242
    assert result["actions"] == ["pause", "resume", "stop", "kill"]
    assert cli == [("cursor", "/audit-project")]


@pytest.mark.parametrize("session_id", [
    "editor-session", "other:native-session", "agent:other:native-session",
    "agent:../native-session", "cursor:agent:../native-session",
    "agent:..\\native-session", "agent:", "agent:/native-session",
])
def test_unsupported_or_malformed_id_never_reaches_process_resolution(cli, session_id):
    result = pc.runtime_control_support("cursor", session_id, "/audit-project")
    assert result["controllable"] is False
    assert result["actions"] == []
    assert cli == []


def test_generic_namespace_normalizer_does_not_strip_native_colons():
    assert pc.native_session_id("cursor", "cursor:agent:native-session") == "agent:native-session"
    assert pc.native_session_id("cursor", "other:native-session") == "other:native-session"
