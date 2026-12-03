"""Claude Code hooks → ClawMetry: pre-execution gate + phone push.

Covers clawmetry/hooks_claude_code.py and its approvals.py integration:
fail-open contract, deny-one-call (kill_on_deny=False), explicit allow on
human approval, installer idempotency/merging, uninstall, Notification
pushes, the disk policy cache, and the watcher runtime-skip guard.
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import clawmetry.approvals as ap
from clawmetry import hooks_claude_code as h


RAW_POLICY = {"name": "Block destructive deletes", "tool": "exec",
              "pattern_type": "command_regex", "pattern": r"rm -rf",
              "action": "require_approval", "timeout": 60,
              "on_timeout": "deny"}


def _policies():
    return [ap._compile_policy(dict(RAW_POLICY))]


def _evt(cmd="rm -rf /tmp/x", tool="Bash"):
    return {"hook_event_name": "PreToolUse", "tool_name": tool,
            "tool_input": {"command": cmd}, "session_id": "claude_code:abc",
            "tool_use_id": "tu_1"}


def _wire(monkeypatch, decision, policy="Block destructive deletes",
          capture=None):
    monkeypatch.setattr(h, "_load_api_key", lambda: "cm_x")
    monkeypatch.setattr(h, "_node_id", lambda: "n1")
    monkeypatch.setattr(h, "_load_policies_fast", lambda k: _policies())

    def fake_process(**kw):
        if capture is not None:
            capture.update(kw)
        return {"decision": decision, "policy": policy, "killed": False}

    monkeypatch.setattr(ap, "process_tool_call", fake_process)


# ── evaluate(): decision mapping ─────────────────────────────────────────

def test_no_api_key_allows(monkeypatch):
    monkeypatch.setattr(h, "_load_api_key", lambda: "")
    assert h.evaluate(_evt()) is None


def test_no_policies_fast_path_skips_engine(monkeypatch):
    monkeypatch.setattr(h, "_load_api_key", lambda: "cm_x")
    monkeypatch.setattr(h, "_load_policies_fast", lambda k: [])

    def boom(**kw):
        raise AssertionError("process_tool_call must not run with no policies")

    monkeypatch.setattr(ap, "process_tool_call", boom)
    assert h.evaluate(_evt()) is None


def test_policy_miss_skips_engine(monkeypatch):
    capture = {}
    _wire(monkeypatch, "denied", capture=capture)
    assert h.evaluate(_evt(cmd="ls -la")) is None  # doesn't match rm -rf
    assert capture == {}, "engine must not be invoked on a policy miss"


def test_denied_produces_deny_payload_without_kill(monkeypatch):
    capture = {}
    _wire(monkeypatch, "denied", capture=capture)
    p = h.evaluate(_evt())
    assert p["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert p["decision"] == "block"  # legacy fallback for old builds
    assert "Block destructive deletes" in p["reason"]
    # THE parity fix: hook denies one call; the session must survive.
    assert capture["kill_on_deny"] is False
    assert capture["runtime"] == "claude_code"


def test_approved_produces_explicit_allow(monkeypatch):
    """Approve on the phone must SKIP Claude Code's own prompt — returning
    no opinion would make the user answer twice."""
    _wire(monkeypatch, "approved")
    p = h.evaluate(_evt())
    assert p["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert p["decision"] == "approve"


def test_on_timeout_raw_strings_map_correctly(monkeypatch):
    _wire(monkeypatch, "deny")     # on_timeout leaves raw "deny"
    assert h.evaluate(_evt())["decision"] == "block"
    _wire(monkeypatch, "approve")  # on_timeout: approve
    assert h.evaluate(_evt())["decision"] == "approve"


def test_timeout_deny_is_not_blamed_on_the_human(monkeypatch):
    """A lapsed window must read as a timeout, not 'the human declined' —
    live confusion 2026-07-26: user never saw the request, agent was told
    a human said no."""
    _wire(monkeypatch, "deny")
    reason = h.evaluate(_evt())["reason"]
    assert "timed out" in reason
    assert "declined" not in reason
    _wire(monkeypatch, "denied")
    reason = h.evaluate(_evt())["reason"]
    assert "declined" in reason
    assert "timed out" not in reason


def test_error_and_monitored_have_no_opinion(monkeypatch):
    for decision in ("error", "monitored", "no_policy"):
        _wire(monkeypatch, decision)
        assert h.evaluate(_evt()) is None


def test_always_allow_rule_outranks_catchall(monkeypatch):
    """An action:approve rule beats the catch-all ask rule regardless of
    list order, and short-circuits with no cloud round-trip."""
    catchall = ap._compile_policy({"name": "ask-everything", "tool": "exec",
                                   "pattern_type": "command_regex",
                                   "pattern": ".*",
                                   "action": "require_approval"})
    allow = ap._compile_policy({"name": "always: git ls-files", "tool": "exec",
                                "pattern_type": "command_regex",
                                "pattern": r"^git ls-files",
                                "action": "approve"})
    # Catch-all FIRST in the list — approve-rule must still win.
    matched = ap.match_policy([catchall, allow], "Bash",
                              {"command": "git ls-files | head"})
    assert matched["name"] == "always: git ls-files"

    def boom(*a, **k):
        raise AssertionError("auto-approve must not round-trip the cloud")

    monkeypatch.setattr(ap, "_post_approval_request", boom)
    monkeypatch.setattr(ap, "_poll_decision", boom)
    result = ap.process_tool_call(
        api_key="cm_x", node_id="n", session_id="claude_code:s",
        tool_call_id="t1", tool_name="Bash",
        args={"command": "git ls-files | head"},
        policies=[catchall, allow])
    assert result["decision"] == "approved"
    assert result["auto"] is True

    # And the hook reports it as an auto-approval.
    monkeypatch.setattr(h, "_load_api_key", lambda: "cm_x")
    monkeypatch.setattr(h, "_load_policies_fast",
                        lambda k: [catchall, allow])
    monkeypatch.setattr(ap, "process_tool_call",
                        lambda **kw: {"decision": "approved", "policy":
                                      "always: git ls-files", "auto": True})
    p = h.evaluate(_evt(cmd="git ls-files | head"))
    assert p["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert "Auto-approved" in p["reason"]


def test_autonomous_mode_skips_blanket_ask_but_keeps_risk_gates(monkeypatch):
    """auto/dontAsk/bypassPermissions sessions must not be nagged by the
    catch-all ask gates — but targeted risk gates still protect them."""
    catchall = ap._compile_policy({"name": "Ask my phone before shell commands",
                                   "tool": "exec", "pattern_type": "command_regex",
                                   "pattern": ".*", "action": "require_approval"})
    risk = ap._compile_policy(dict(RAW_POLICY))  # rm -rf gate
    monkeypatch.setattr(h, "_load_api_key", lambda: "cm_x")
    monkeypatch.setattr(h, "_load_policies_fast", lambda k: [catchall, risk])

    calls = []
    monkeypatch.setattr(ap, "process_tool_call", lambda **kw: (
        calls.append(kw["policies"]),
        {"decision": "denied", "policy": kw["policies"][0]["name"]})[1])

    # Benign command in auto mode: catch-all filtered out -> no gate at all.
    evt = _evt(cmd="ls -la")
    evt["permission_mode"] = "auto"
    assert h.evaluate(evt) is None
    assert calls == []

    # Risky command in auto mode: the rm -rf gate still fires.
    evt = _evt(cmd="rm -rf /tmp/x")
    evt["permission_mode"] = "bypassPermissions"
    assert h.evaluate(evt) is not None
    assert calls and all(p["name"] != "Ask my phone before shell commands"
                         for p in calls[0])

    # Default mode: catch-all still gates benign commands.
    calls.clear()
    evt = _evt(cmd="ls -la")
    evt["permission_mode"] = "default"
    assert h.evaluate(evt) is not None


def test_engine_exception_fails_open(monkeypatch):
    monkeypatch.setattr(h, "_load_api_key", lambda: "cm_x")
    monkeypatch.setattr(h, "_load_policies_fast", lambda k: _policies())

    def boom(**kw):
        raise RuntimeError("cloud down")

    monkeypatch.setattr(ap, "process_tool_call", boom)
    assert h.evaluate(_evt()) is None


def test_wrong_event_name_allows(monkeypatch):
    monkeypatch.setattr(h, "_load_api_key", lambda: "cm_x")
    assert h.evaluate({"hook_event_name": "PostToolUse", "tool_name": "Bash",
                       "tool_input": {}}) is None


# ── main_pretooluse(): wire protocol ─────────────────────────────────────

def test_pretooluse_deny_exits_2_with_stderr(monkeypatch):
    _wire(monkeypatch, "denied", policy="P")
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(_evt())))
    out, err = io.StringIO(), io.StringIO()
    monkeypatch.setattr("sys.stdout", out)
    monkeypatch.setattr("sys.stderr", err)
    rc = h.main_pretooluse()
    assert rc == 2, "deny must exit 2 (the universal block)"
    assert "P" in err.getvalue()
    body = json.loads(out.getvalue())
    assert body["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_pretooluse_approve_exits_0_with_allow_json(monkeypatch):
    _wire(monkeypatch, "approved")
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(_evt())))
    out = io.StringIO()
    monkeypatch.setattr("sys.stdout", out)
    rc = h.main_pretooluse()
    assert rc == 0
    body = json.loads(out.getvalue())
    assert body["hookSpecificOutput"]["permissionDecision"] == "allow"


def test_pretooluse_garbage_stdin_allows(monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("not json {"))
    assert h.main_pretooluse() == 0


# ── installer ────────────────────────────────────────────────────────────

def test_install_idempotent_and_correct_timeouts(monkeypatch, tmp_path):
    monkeypatch.setattr(h, "_MARKER_PATH", str(tmp_path / "marker.json"))
    sp = str(tmp_path / "settings.json")
    r1 = h.install(settings_path=sp)
    assert r1["status"] == "installed"
    # The three originals always; the lifecycle events (WO-61) follow the
    # binary probe on this machine, so only their membership is pinned here
    # (tests/test_hook_lifecycle.py drives the probe explicitly).
    assert {"Notification", "PreToolUse", "Stop"} <= set(r1["added"])
    assert set(r1["added"]) - {"Notification", "PreToolUse", "Stop"} <= set(h.LIFECYCLE_EVENTS)
    r2 = h.install(settings_path=sp)
    assert r2["status"] == "already_present"
    s = json.load(open(sp))
    pre = s["hooks"]["PreToolUse"]
    assert len(pre) == 1, "must not duplicate on re-install"
    hk = pre[0]["hooks"][0]
    assert hk["command"] == "clawmetry hooks run pretooluse"
    # Load-bearing in two directions: long enough that Claude Code does not
    # time the hook out (= block) before the human decides, but BOUNDED so a
    # wedged hook cannot sit on the call for the full 7-day policy window
    # (WO-8). See hook_ownership.clamp_hook_timeout.
    from clawmetry import hook_ownership
    assert hk["timeout"] == hook_ownership.clamp_hook_timeout(605100)
    assert hk["timeout"] <= hook_ownership.DEFAULT_HOOK_TIMEOUT_CEILING_S
    assert s["hooks"]["Notification"][0]["hooks"][0]["command"] == \
        "clawmetry hooks run notification"
    marker = json.load(open(str(tmp_path / "marker.json")))
    assert "PreToolUse" in marker["claude_code"]["events"]


def test_install_preserves_existing_settings(monkeypatch, tmp_path):
    monkeypatch.setattr(h, "_MARKER_PATH", str(tmp_path / "marker.json"))
    sp = str(tmp_path / "settings.json")
    json.dump({"model": "opus",
               "hooks": {"PostToolUse": [{"matcher": "Bash"}]}},
              open(sp, "w"))
    h.install(settings_path=sp)
    s = json.load(open(sp))
    assert s["model"] == "opus"
    assert "PostToolUse" in s["hooks"]
    assert "PreToolUse" in s["hooks"]


def test_uninstall_removes_only_ours(monkeypatch, tmp_path):
    monkeypatch.setattr(h, "_MARKER_PATH", str(tmp_path / "marker.json"))
    sp = str(tmp_path / "settings.json")
    h.install(settings_path=sp)
    # Simulate a user-authored unrelated hook alongside ours.
    s = json.load(open(sp))
    s["hooks"]["PreToolUse"].append(
        {"matcher": "Bash", "hooks": [{"type": "command", "command": "my-linter"}]})
    json.dump(s, open(sp, "w"))
    r = h.uninstall(settings_path=sp)
    assert r["status"] == "uninstalled"
    s = json.load(open(sp))
    assert s["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == "my-linter"
    assert "Notification" not in s["hooks"]
    marker = json.load(open(str(tmp_path / "marker.json")))
    assert "claude_code" not in marker


# ── Notification hook → phone push ───────────────────────────────────────

def test_notification_permission_prompt_pushes(monkeypatch):
    calls = []
    monkeypatch.setattr(h, "_load_api_key", lambda: "cm_x")
    monkeypatch.setattr(h, "_node_id", lambda: "mac")
    monkeypatch.setattr(h, "_push_notify",
                        lambda k, kind, title, body, extra=None:
                        calls.append((kind, title, body, extra)))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(
        {"hook_event_name": "Notification",
         "notification_type": "permission_prompt",
         "message": "Claude needs permission to run rm",
         "session_id": "abc123", "cwd": "/tmp/proj"})))
    assert h.main_notification() == 0
    assert calls and calls[0][0] == "input"
    assert "rm" in calls[0][2]
    # Session context rides along so the inbox can show WHICH terminal.
    assert calls[0][3]["session_id"] == "claude_code:abc123"
    assert calls[0][3]["cwd"] == "/tmp/proj"


def test_stop_hook_sends_silent_clear(monkeypatch):
    calls = []
    monkeypatch.setattr(h, "_load_api_key", lambda: "cm_x")
    monkeypatch.setattr(h, "_node_id", lambda: "mac")
    monkeypatch.setattr(h, "_push_notify",
                        lambda k, kind, title, body, extra=None:
                        calls.append((kind, extra)))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(
        {"hook_event_name": "Stop", "session_id": "abc123"})))
    assert h.main_stop() == 0
    assert calls == [("clear", {"node_id": "mac",
                                "session_id": "claude_code:abc123"})]


def test_notification_idle_prompt_pushes_stop(monkeypatch):
    calls = []
    monkeypatch.setattr(h, "_load_api_key", lambda: "cm_x")
    monkeypatch.setattr(h, "_push_notify",
                        lambda k, kind, title, body, extra=None: calls.append(kind))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(
        {"notification_type": "idle_prompt", "message": "done"})))
    assert h.main_notification() == 0
    assert calls == ["stop"]


def test_notification_other_types_and_no_key_are_silent(monkeypatch):
    calls = []
    monkeypatch.setattr(h, "_push_notify",
                        lambda *a: calls.append(a))
    monkeypatch.setattr(h, "_load_api_key", lambda: "cm_x")
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(
        {"notification_type": "auth_success", "message": "x"})))
    assert h.main_notification() == 0
    monkeypatch.setattr(h, "_load_api_key", lambda: "")
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(
        {"notification_type": "permission_prompt", "message": "x"})))
    assert h.main_notification() == 0
    assert calls == []


# ── policy disk cache ────────────────────────────────────────────────────

def test_policy_cache_stale_fallback_on_fetch_failure(monkeypatch, tmp_path):
    cache = tmp_path / "cache.json"
    json.dump({"policies": [dict(RAW_POLICY)]}, open(cache, "w"))
    old = time.time() - 3600
    os.utime(cache, (old, old))  # stale — forces a fetch attempt
    monkeypatch.setattr(h, "_POLICY_CACHE_PATH", str(cache))

    def boom(api_key):
        raise RuntimeError("cloud down")

    monkeypatch.setattr(ap, "_fetch_cloud_policies", boom)
    monkeypatch.setattr(ap, "POLICIES_PATH", tmp_path / "nope.yml")
    policies = h._load_policies_fast("cm_x")
    assert len(policies) == 1
    assert policies[0]["name"] == "Block destructive deletes"


# ── watcher skip guard ───────────────────────────────────────────────────

def test_watcher_skips_hook_covered_runtimes(monkeypatch, tmp_path):
    marker = tmp_path / "hooks_installed.json"
    json.dump({"claude_code": {"events": ["PreToolUse", "Notification"]}},
              open(marker, "w"))
    monkeypatch.setattr(ap, "_HOOKS_MARKER_PATH", marker)
    monkeypatch.setattr(ap, "_hooks_marker_cache", (0.0, frozenset()))
    covered = ap._hook_covered_runtimes()
    assert "claude_code" in covered
    assert ap._session_runtime("claude_code:abc") in covered
    assert ap._session_runtime("codex:abc") not in covered


def test_watcher_guard_empty_without_marker(monkeypatch, tmp_path):
    monkeypatch.setattr(ap, "_HOOKS_MARKER_PATH", tmp_path / "absent.json")
    monkeypatch.setattr(ap, "_hooks_marker_cache", (0.0, frozenset()))
    assert ap._hook_covered_runtimes() == frozenset()


# ── CLAUDE_CONFIG_DIR & settings.json robustness ─────────────────────────

def test_install_status_uninstall_honor_claude_config_dir(monkeypatch, tmp_path):
    custom_dir = tmp_path / "claude-profile"
    marker = tmp_path / "hooks_installed.json"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(custom_dir))
    monkeypatch.setattr(h, "_MARKER_PATH", str(marker))
    monkeypatch.setattr(h, "_load_api_key", lambda: "")

    probe = {ev: False for ev in h.LIFECYCLE_EVENTS}
    res = h.install(probe=probe)
    expected = str(custom_dir / "settings.json")
    assert res["status"] == "installed"
    assert res["path"] == expected
    assert (custom_dir / "settings.json").is_file()
    assert not (tmp_path / ".claude" / "settings.json").exists()

    st = h.status()
    assert st["settings_path"] == expected
    assert "PreToolUse" in st["installed_events"]
    assert "settings_error" not in st

    un = h.uninstall()
    assert un["status"] == "uninstalled"
    assert un["path"] == expected
    assert "PreToolUse" in un["removed"]
    assert h.status()["installed_events"] == []


def test_hooks_and_gate_expand_tilde_in_claude_config_dir(monkeypatch, tmp_path):
    from clawmetry import claude_code_gate as gate

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "~/work-claude")
    expected = os.path.join(str(tmp_path), "work-claude", "settings.json")

    assert h._resolve_settings_path() == expected
    assert gate._settings_path() == expected


def test_write_settings_handles_bare_relative_filename(monkeypatch, tmp_path):
    marker = tmp_path / "hooks_installed.json"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(h, "_MARKER_PATH", str(marker))

    res = h.install(settings_path="settings.json",
                    probe={ev: False for ev in h.LIFECYCLE_EVENTS})
    assert res["status"] == "installed"
    assert (tmp_path / "settings.json").is_file()


def test_status_ignores_malformed_non_list_hook_entries(monkeypatch, tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({
        "hooks": {
            "PreToolUse": "corrupt-string",
            "Stop": ["not-a-dict", {"hooks": "also-not-a-list"}],
            "Notification": [{
                "hooks": [{"type": "command", "command": h._HOOK_CMD_NOTIFICATION}],
            }],
        }
    }))
    monkeypatch.setattr(h, "_load_api_key", lambda: "")

    st = h.status(settings_path=str(settings))
    assert "settings_error" not in st
    assert st["installed_events"] == ["Notification"]
