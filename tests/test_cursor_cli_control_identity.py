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

    def bindings(pid):
        calls.append(("cursor", "native-session"))
        return {"native-session"}

    monkeypatch.setattr(pc, "_cursor_candidate_pids", lambda: [4242])
    monkeypatch.setattr(pc, "_cursor_process_qualified", lambda pid: True)
    monkeypatch.setattr(pc, "_cursor_live_session_ids", bindings)
    monkeypatch.setattr(pc, "_proc_start_token", lambda pid: "epoch:1000")
    monkeypatch.setattr(pc, "_cursor_process_identity", lambda pid: "fixture-birth")
    monkeypatch.setattr(pc, "_proc_cwd", lambda pid: "/audit-project")
    monkeypatch.setattr(pc, "platform_support", lambda: {"controllable": True})
    return calls


@pytest.mark.parametrize(
    "session_id",
    [
        "native-session",
        "agent:native-session",
        "cursor:agent:native-session",
    ],
)
def test_native_adapter_and_persisted_cli_ids_reach_same_resolver(cli, session_id):
    result = pc.runtime_control_support("cursor", session_id, "/audit-project")
    assert result["controllable"] is True
    assert result["resolved_pid"] == 4242
    assert result["actions"] == ["pause", "resume", "stop", "kill"]
    assert cli == [("cursor", "native-session")]


@pytest.mark.parametrize(
    "session_id",
    [
        "editor-session",
        "other:native-session",
        "agent:other:native-session",
        "agent:../native-session",
        "cursor:agent:../native-session",
        "agent:..\\native-session",
        "agent:",
        "agent:/native-session",
    ],
)
def test_unsupported_or_malformed_id_never_reaches_process_resolution(cli, session_id):
    result = pc.runtime_control_support("cursor", session_id, "/audit-project")
    assert result["controllable"] is False
    assert result["actions"] == []
    assert cli == []


def test_generic_namespace_normalizer_does_not_strip_native_colons():
    assert (
        pc.native_session_id("cursor", "cursor:agent:native-session")
        == "agent:native-session"
    )
    assert (
        pc.native_session_id("cursor", "other:native-session") == "other:native-session"
    )
