"""A saved chat and a process in its cwd are not intended-session proof.

AC-PROM-010.1: stale Cursor A cannot resolve or signal live B in the same project.
All PIDs and file bindings are inert fixture values, never real actuators.
"""

import json
from clawmetry import process_control as pc


def test_stale_session_cannot_resolve_another_live_chat_in_same_cwd(
    tmp_path, monkeypatch
):
    root = tmp_path / "chats"
    session = root / "workspace-hash" / "native-A"
    session.mkdir(parents=True)
    (session / "meta.json").write_text(json.dumps({"cwd": "/owned-project"}))
    (session / "store.db").write_bytes(b"")
    monkeypatch.setenv("CLAWMETRY_CURSOR_CHATS_ROOT", str(root))
    monkeypatch.setattr(pc, "platform_support", lambda: {"controllable": True})
    monkeypatch.setattr(
        pc,
        "resolve_by_cwd",
        lambda *args: {"ok": True, "pid": 4242, "candidates": [4242]},
    )
    monkeypatch.setattr(pc, "_cursor_candidate_pids", lambda: [4242], raising=False)
    monkeypatch.setattr(
        pc, "_cursor_live_session_ids", lambda pid: {"native-B"}, raising=False
    )
    monkeypatch.setattr(pc, "_cursor_process_qualified", lambda pid: True)
    monkeypatch.setattr(pc, "_proc_start_token", lambda pid: "epoch:1000")
    monkeypatch.setattr(pc, "_cursor_process_identity", lambda pid: "fixture-birth")
    support = pc.runtime_control_support(
        "cursor", "cursor:agent:native-A", "/owned-project"
    )
    assert support["controllable"] is False
    assert support["actions"] == []


def test_qualified_inert_binding_can_resolve_the_requested_session(
    tmp_path, monkeypatch
):
    root = tmp_path / "chats"
    (root / "workspace" / "native-A").mkdir(parents=True)
    monkeypatch.setenv("CLAWMETRY_CURSOR_CHATS_ROOT", str(root))
    monkeypatch.setattr(pc, "_cursor_candidate_pids", lambda: [4242])
    monkeypatch.setattr(pc, "_cursor_process_qualified", lambda pid: True)
    monkeypatch.setattr(pc, "_cursor_live_session_ids", lambda pid: {"native-A"})
    monkeypatch.setattr(pc, "_proc_start_token", lambda pid: "epoch:1000")
    monkeypatch.setattr(pc, "_cursor_process_identity", lambda pid: "fixture-birth")
    monkeypatch.setattr(pc, "_proc_cwd", lambda pid: "/actual-project")
    result = pc.resolve_cursor("cursor:agent:native-A", "/untrusted-stale-hint")
    assert result["ok"] is True and result["pid"] == 4242
    assert result["recorded_start"] == "epoch:1000"
    assert result["cwd"] == "/actual-project"


def test_multiple_open_sessions_and_unqualified_sdk_are_refused(tmp_path, monkeypatch):
    root = tmp_path / "chats"
    (root / "workspace" / "native-A").mkdir(parents=True)
    monkeypatch.setenv("CLAWMETRY_CURSOR_CHATS_ROOT", str(root))
    monkeypatch.setattr(pc, "_cursor_candidate_pids", lambda: [4242])
    monkeypatch.setattr(pc, "_proc_start_token", lambda pid: "epoch:1000")
    monkeypatch.setattr(pc, "_cursor_process_identity", lambda pid: "fixture-birth")
    monkeypatch.setattr(pc, "_cursor_process_qualified", lambda pid: True)
    monkeypatch.setattr(
        pc, "_cursor_live_session_ids", lambda pid: {"native-A", "native-B"}
    )
    assert pc.resolve_cursor("agent:native-A", "/project")["ok"] is False
    monkeypatch.setattr(pc, "_cursor_live_session_ids", lambda pid: {"native-A"})
    monkeypatch.setattr(pc, "_cursor_process_qualified", lambda pid: False)
    assert pc.resolve_cursor("agent:native-A", "/project")["ok"] is False


def test_binding_change_before_callback_refuses_without_a_signal(monkeypatch):
    called = []
    monkeypatch.setattr(pc, "_CONTROLLABLE_PLATFORM", True)
    monkeypatch.setattr(
        pc,
        "resolve_session",
        lambda *args: {"ok": True, "pid": 4242, "recorded_start": "epoch:1000"},
    )
    monkeypatch.setattr(pc, "verify_pid", lambda *args: (True, "verified"))
    monkeypatch.setattr(pc, "_cursor_binding_matches", lambda *args: False)
    result = pc._guarded(
        "pause", "cursor", "agent:native-A", "/project", lambda pid: called.append(pid)
    )
    assert result["ok"] is False
    assert result["reason"] == "cursor_cli_session_identity_changed"
    assert called == []


def test_history_commands_and_prompt_literals_do_not_claim_agent_execution():
    from clawmetry.cursor_identity import agent_execution

    argv = [
        "/opt/cursor-agent/versions/fixture/node",
        "/opt/cursor-agent/versions/fixture/index.js",
    ]
    for command in ["ls", "mcp", "worker", "models", "create-chat", "help"]:
        assert agent_execution(argv + [command]) is False
    assert agent_execution(argv + ["--mode", "ask", "Explain --resume old"]) is True
    assert agent_execution(argv + ["--", "Explain mcp and ls"]) is True
    assert agent_execution(argv + ["--unqualified-new-option"]) is False


def test_unreadable_descriptors_cannot_establish_a_binding(tmp_path, monkeypatch):
    root = tmp_path / "chats"
    (root / "workspace" / "native-A").mkdir(parents=True)
    monkeypatch.setenv("CLAWMETRY_CURSOR_CHATS_ROOT", str(root))
    monkeypatch.setattr(pc, "_cursor_candidate_pids", lambda: [4242])
    monkeypatch.setattr(pc, "_cursor_process_qualified", lambda pid: True)
    monkeypatch.setattr(pc, "_cursor_live_session_ids", lambda pid: None)
    assert pc.resolve_cursor("agent:native-A", "/project")["ok"] is False


def test_store_descriptors_must_name_one_native_session(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from clawmetry import cursor_identity as identity

    root = tmp_path / "chats"
    monkeypatch.setenv("CLAWMETRY_CURSOR_CHATS_ROOT", str(root))
    files = [
        SimpleNamespace(path=str(root / "workspace" / "native-A" / "store.db")),
        SimpleNamespace(path=str(root / "workspace" / "native-A" / "store.db-wal")),
        SimpleNamespace(path=str(tmp_path / "unrelated" / "store.db")),
    ]
    monkeypatch.setattr(
        pc,
        "_psutil",
        SimpleNamespace(Process=lambda pid: SimpleNamespace(open_files=lambda: files)),
    )
    assert identity.live_session_ids(4242) == {"native-A"}
    files.append(
        SimpleNamespace(path=str(root / "workspace" / "native-B" / "store.db"))
    )
    assert identity.live_session_ids(4242) == {"native-A", "native-B"}


def test_foreign_process_and_unqualified_protocol_cannot_authorize_control(monkeypatch):
    from types import SimpleNamespace
    from clawmetry import cursor_identity as identity
    import os

    monkeypatch.setattr(pc, "_IS_WINDOWS", False)
    monkeypatch.setattr(
        pc,
        "_psutil",
        SimpleNamespace(
            Process=lambda pid: SimpleNamespace(
                uids=lambda: SimpleNamespace(
                    real=os.getuid() + 1, effective=os.geteuid() + 1
                )
            )
        ),
    )
    assert identity.owned_process(4242) is False
    monkeypatch.setattr(identity, "owned_process", lambda pid: True)
    monkeypatch.setattr(
        identity,
        "exact_argv",
        lambda pid: [
            "/opt/cursor-agent/versions/unqualified/node",
            "/opt/cursor-agent/versions/unqualified/index.js",
        ],
    )
    assert identity.qualified_process(4242) is False


def test_fixed_cursor_refusals_pass_shared_english_checker():
    from clawmetry.english import check_text

    for code in (
        "cursor_cli_session_identity_not_verified",
        "cursor_cli_session_identity_changed",
    ):
        assert check_text(pc._SPLIT_SUPPORT_REASONS[code]) == []


def test_exact_darwin_vector_keeps_prompt_boundaries_and_discards_environment():
    import struct
    from clawmetry.cursor_identity import _decode_darwin_argv

    argv = ["node", "/runtime/index.js", "Explain --resume old and café"]
    blob = (
        struct.pack("=i", len(argv))
        + b"/runtime/node\0\0"
        + b"\0".join(value.encode() for value in argv)
        + b"\0SECRET=synthetic\0"
    )
    assert _decode_darwin_argv(blob) == argv
    assert _decode_darwin_argv(blob[:7]) == []


def test_fixture_qualification_does_not_change_default_unqualified_protocol(
    monkeypatch,
):
    import sys
    from clawmetry import cursor_identity as identity

    argv = [
        "/opt/cursor-agent/versions/fixture/node",
        "/opt/cursor-agent/versions/fixture/index.js",
        "--mode",
        "ask",
    ]
    monkeypatch.setattr(identity, "owned_process", lambda pid: True)
    monkeypatch.setattr(identity, "exact_argv", lambda pid: argv)
    monkeypatch.setattr(identity, "actual_executable", lambda pid: argv[0])
    assert identity.qualified_process(4242) is False
    monkeypatch.setattr(
        identity, "QUALIFIED_PROTOCOLS", frozenset({(sys.platform, "fixture")})
    )
    assert identity.qualified_process(4242) is True


def test_two_unrelated_bound_processes_and_missing_start_identity_are_refused(
    tmp_path, monkeypatch
):
    root = tmp_path / "chats"
    (root / "workspace" / "native-A").mkdir(parents=True)
    monkeypatch.setenv("CLAWMETRY_CURSOR_CHATS_ROOT", str(root))
    monkeypatch.setattr(pc, "_cursor_candidate_pids", lambda: [4242, 4243])
    monkeypatch.setattr(pc, "_cursor_process_qualified", lambda pid: True)
    monkeypatch.setattr(pc, "_cursor_live_session_ids", lambda pid: {"native-A"})
    monkeypatch.setattr(pc, "_proc_start_token", lambda pid: "epoch:1000")
    monkeypatch.setattr(pc, "_cursor_process_identity", lambda pid: "fixture-birth")
    monkeypatch.setattr(pc, "descendant_pids", lambda pid: [])
    assert pc.resolve_cursor("agent:native-A", "/project")["ok"] is False
    monkeypatch.setattr(pc, "_cursor_candidate_pids", lambda: [4242])
    monkeypatch.setattr(pc, "_proc_start_token", lambda pid: None)
    assert pc.resolve_cursor("agent:native-A", "/project")["ok"] is False


def test_process_recycled_during_binding_probe_is_refused_before_callback(monkeypatch):
    seen = []
    live = {"start": "epoch:1000"}
    monkeypatch.setattr(pc, "_CONTROLLABLE_PLATFORM", True)
    monkeypatch.setattr(
        pc,
        "resolve_session",
        lambda *args: {"ok": True, "pid": 4242, "recorded_start": "epoch:1000"},
    )
    monkeypatch.setattr(pc, "is_alive", lambda pid: True)
    monkeypatch.setattr(pc, "_proc_start_token", lambda pid: live["start"])

    def probe(*args):
        live["start"] = "epoch:2000"
        return True

    monkeypatch.setattr(pc, "_cursor_binding_matches", probe)
    result = pc._guarded(
        "pause",
        "cursor",
        "agent:native-A",
        "/project",
        lambda pid: seen.append(pid) or {"ok": True},
    )
    assert result["ok"] is False
    assert seen == []


def test_spoofed_argv_runtime_path_cannot_qualify_another_executable(monkeypatch):
    import sys
    from clawmetry import cursor_identity as identity

    argv = [
        "/opt/cursor-agent/versions/fixture/node",
        "/opt/cursor-agent/versions/fixture/index.js",
    ]
    monkeypatch.setattr(identity, "owned_process", lambda pid: True)
    monkeypatch.setattr(identity, "exact_argv", lambda pid: argv)
    monkeypatch.setattr(
        identity, "QUALIFIED_PROTOCOLS", frozenset({(sys.platform, "fixture")})
    )
    monkeypatch.setattr(
        identity, "actual_executable", lambda pid: "/usr/bin/python3", raising=False
    )
    assert identity.qualified_process(4242) is False


def test_precise_birth_identity_refuses_reuse_inside_same_rounded_second(monkeypatch):
    called = []
    live = {"birth": "birth:1000.1"}
    monkeypatch.setattr(pc, "_CONTROLLABLE_PLATFORM", True)
    monkeypatch.setattr(
        pc,
        "resolve_session",
        lambda *args: {
            "ok": True,
            "pid": 4242,
            "recorded_start": "epoch:1000",
            "recorded_identity": "birth:1000.1",
        },
    )
    monkeypatch.setattr(pc, "verify_pid", lambda *args: (True, "verified"))
    monkeypatch.setattr(
        pc, "_cursor_process_identity", lambda pid: live["birth"], raising=False
    )

    def probe(*args):
        live["birth"] = "birth:1000.2"
        return True

    monkeypatch.setattr(pc, "_cursor_binding_matches", probe)
    result = pc._guarded(
        "pause",
        "cursor",
        "agent:native-A",
        "/project",
        lambda pid: called.append(pid) or {"ok": True},
    )
    assert result["ok"] is False
    assert called == []
