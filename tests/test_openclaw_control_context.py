"""Native controls use only the observed profile; subprocesses are inert.

AC-PROM-046.1: source-level regressions only. Released native/UI acceptance
remains separately required by the private closure ledger.
"""
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from clawmetry import sync


@pytest.fixture(autouse=True)
def current_sync_module(monkeypatch):
    # Bind fixtures to the live module after earlier suites reimport it.
    import importlib
    monkeypatch.setitem(globals(), "sync", importlib.import_module("clawmetry.sync"))


@pytest.fixture
def context(tmp_path, monkeypatch):
    root = tmp_path / "observed"
    root.mkdir()
    (root / "openclaw.json").write_text("{}")
    monkeypatch.setenv("CLAWMETRY_HOME", str(tmp_path / "clawmetry"))
    monkeypatch.setenv("CLAWMETRY_OPENCLAW_DIR", str(root))
    for key in ("OPENCLAW_STATE_DIR", "OPENCLAW_CONFIG_PATH", "OPENCLAW_PROFILE",
                "OPENCLAW_GATEWAY_URL", "OPENCLAW_GATEWAY_PORT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(sync, "_resolve_openclaw_bin", lambda: "/owned/openclaw")
    calls = []
    def run(cmd, **kwargs):
        calls.append((cmd, {key: kwargs["env"].get(key) for key in (
            "OPENCLAW_STATE_DIR", "OPENCLAW_CONFIG_PATH", "OPENCLAW_PROFILE", "PATH")}))
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")
    monkeypatch.setattr(sync.subprocess, "run", run)
    return root, calls


@pytest.mark.parametrize("operation", ["cancel", "cron"])
def test_native_control_binds_observed_root_and_config(context, monkeypatch, operation):
    root, calls = context
    looked_up = []
    def lookup(value, **kwargs):
        looked_up.append(kwargs.get("source_root"))
        return "agent:main:owned-task"
    monkeypatch.setattr(sync, "_openclaw_task_lookup", lookup)
    monkeypatch.setenv("OPENCLAW_PROFILE", "other-default-profile")
    before = dict(os.environ)
    result = (sync._openclaw_cancel_task("owned-task") if operation == "cancel"
              else sync.run_openclaw_cron("disable", ["owned-schedule"]))
    assert result["ok"] is True
    assert len(calls) == 1
    assert calls[0][1].get("OPENCLAW_STATE_DIR") == str(root.resolve())
    assert calls[0][1].get("OPENCLAW_CONFIG_PATH") == str(root.resolve() / "openclaw.json")
    if operation == "cancel":
        assert looked_up == [str(root.resolve())]
    unchanged = dict(os.environ) == before
    assert unchanged


@pytest.mark.parametrize("operation", ["cancel", "cron"])
@pytest.mark.parametrize("override", ["OPENCLAW_STATE_DIR", "OPENCLAW_CONFIG_PATH",
                                      "OPENCLAW_GATEWAY_URL", "OPENCLAW_GATEWAY_PORT"])
def test_conflicting_native_authority_refuses_before_subprocess(context, monkeypatch, operation, override):
    root, calls = context
    foreign = root.parent / "foreign"
    foreign.mkdir()
    (foreign / "openclaw.json").write_text("{}")
    value = (str(foreign) if override == "OPENCLAW_STATE_DIR" else
             str(foreign / "openclaw.json") if override == "OPENCLAW_CONFIG_PATH" else
             "wss://unqualified.invalid" if override == "OPENCLAW_GATEWAY_URL" else "19123")
    monkeypatch.setenv(override, value)
    monkeypatch.setattr(sync, "_openclaw_task_lookup", lambda *a, **k: "agent:main:owned-task")
    result = (sync._openclaw_cancel_task("owned-task") if operation == "cancel"
              else sync.run_openclaw_cron("disable", ["owned-schedule"]))
    assert result["ok"] is False
    assert "No command was sent" in result["error"]
    assert value not in result["error"]
    assert calls == []


def test_missing_observed_config_never_uses_native_defaults(context, monkeypatch):
    root, calls = context
    (root / "openclaw.json").unlink()
    monkeypatch.setattr(sync, "_openclaw_task_lookup", lambda *a, **k: "owned-task")
    assert sync._openclaw_cancel_task("owned-task")["ok"] is False
    assert sync.run_openclaw_cron("disable", ["owned-schedule"])["ok"] is False
    assert calls == []


def test_canonical_state_alias_is_allowed(context, monkeypatch):
    root, calls = context
    alias = root.parent / "alias"
    try:
        alias.symlink_to(root, target_is_directory=True)
    except OSError:
        pytest.skip("This platform cannot create a directory symlink")
    monkeypatch.setenv("OPENCLAW_STATE_DIR", str(alias))
    monkeypatch.setenv("OPENCLAW_CONFIG_PATH", str(alias / "openclaw.json"))
    assert sync.run_openclaw_cron("disable", ["owned-schedule"])["ok"] is True
    assert calls[0][1]["OPENCLAW_STATE_DIR"] == str(root.resolve())


def test_lookup_and_command_keep_one_root_when_process_environment_changes(context, monkeypatch):
    root, calls = context
    foreign = root.parent / "foreign"
    foreign.mkdir()
    def lookup(value, **kwargs):
        assert kwargs.get("source_root") == str(root.resolve())
        monkeypatch.setenv("CLAWMETRY_OPENCLAW_DIR", str(foreign))
        return "agent:main:owned-task"
    monkeypatch.setattr(sync, "_openclaw_task_lookup", lookup)
    assert sync._openclaw_cancel_task("owned-task")["ok"] is True
    assert Path(calls[0][1]["OPENCLAW_STATE_DIR"]) == root.resolve()


@pytest.mark.parametrize("operation", ["cancel", "cron"])
@pytest.mark.parametrize("failure", ["context", "exception", "stderr", "scope", "success"])
def test_native_control_copies_never_expose_inert_diagnostic_canary(
        context, monkeypatch, caplog, operation, failure):
    from clawmetry import openclaw_control_context as native
    # Manufactured credential-shaped bytes, never an actual credential.
    canary = "ghp_" + "A" * 40
    monkeypatch.setattr(sync, "_openclaw_task_lookup", lambda *a, **k: "owned-task")
    if failure == "context":
        def refuse(*a, **k):
            raise native.UnqualifiedControlContext(canary)
        monkeypatch.setattr(native, "native_control_context", refuse)
    else:
        def run(*a, **k):
            if failure == "exception":
                raise OSError(canary)
            return SimpleNamespace(returncode=0 if failure == "success" else 1,
                                   stdout=json.dumps({"jobs": [], "note": canary}),
                                   stderr=("pairing required " if failure == "scope" else "") + canary)
        monkeypatch.setattr(sync.subprocess, "run", run)
    result = (sync._openclaw_cancel_task("owned-task") if operation == "cancel"
              else sync.run_openclaw_cron("list", ["--all"]))
    assert canary not in json.dumps(result)
    assert canary not in caplog.text
    assert result["ok"] is (failure == "success")
    assert result["scope_pending"] is (failure == "scope")
    if failure == "scope":
        assert "openclaw devices approve" in result["error"]
    if operation == "cron" and failure == "success":
        assert result["result"]["jobs"] == []


def test_cron_error_canary_does_not_reach_actual_http_response(context, monkeypatch):
    from flask import Flask

    import dashboard
    from routes import crons
    canary = "ghp_" + "B" * 40
    monkeypatch.setattr(dashboard, "_budget_paused", False)
    monkeypatch.setattr(crons, "_ls_call", lambda *a, **k:
                        [{"cron_id": "owned", "agent_type": "openclaw"}])
    monkeypatch.setattr(sync.subprocess, "run", lambda *a, **k:
                        SimpleNamespace(returncode=1, stdout="", stderr=canary))
    app = Flask(__name__)
    app.register_blueprint(crons.bp_crons)
    response = app.test_client().post("/api/cron/run", json={"runtime": "openclaw", "jobId": "owned"})
    assert response.status_code == 502
    assert canary not in response.get_data(as_text=True)


def test_cancel_error_canary_does_not_reach_actual_guard_trace(context, monkeypatch):
    from clawmetry.guard_actuator import guard_actuate
    canary = "ghp_" + "C" * 40
    monkeypatch.setattr(sync, "_hitl_set_pause", lambda *a, **k: None)
    monkeypatch.setattr(sync, "_openclaw_task_lookup", lambda *a, **k: "owned-task")
    monkeypatch.setattr(sync.subprocess, "run", lambda *a, **k:
                        SimpleNamespace(returncode=1, stdout="", stderr=canary))
    result = guard_actuate("openclaw", "owned-task", "", "stop")
    assert result["ok"] is False
    assert canary not in json.dumps(result)


def test_successful_command_keeps_success_when_scanner_fails(context, monkeypatch, caplog):
    from clawmetry import redaction
    def fail(*a, **k):
        raise RuntimeError("owned scanner failure")
    monkeypatch.setattr(redaction, "scrub_payload", fail)
    result = sync.run_openclaw_cron("list", ["--all"])
    assert result["ok"] is True
    assert result["result"] is None
    assert result["result_content_withheld"] is True
    assert result["raw"] == ""
    assert "owned scanner failure" not in caplog.text


@pytest.mark.parametrize("stdout,expected", [
    ("0", 0), ("false", False), ('{"jobs": []}', {"jobs": []}),
    ('Native status\n{"jobs": []}\nDone', {"jobs": []}),
])
def test_safe_cli_json_result_semantics_survive(context, monkeypatch, stdout, expected):
    monkeypatch.setattr(sync.subprocess, "run", lambda *a, **k:
                        SimpleNamespace(returncode=0, stdout=stdout, stderr=""))
    result = sync.run_openclaw_cron("list", ["--all"])
    assert result["ok"] is True
    assert result["result"] == expected
    assert result["result_content_withheld"] is False


@pytest.mark.parametrize("path,body", [
    ("/api/cron/run", {"runtime": "openclaw", "jobId": "owned"}),
    ("/api/cron/kill-all", {"runtime": "openclaw"}),
])
@pytest.mark.parametrize("catalogue", [None, {}, {"jobs": {}},
                                      {"jobs": [{"id": "owned", "enabled": "yes"}]}])
def test_unavailable_native_catalogue_is_not_empty_success(context, monkeypatch, path, body, catalogue):
    from flask import Flask

    import dashboard
    from clawmetry import redaction
    from routes import crons
    calls = []
    def run(cmd, **kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout=json.dumps(
            {"jobs": [{"id": "owned", "enabled": True}]} if catalogue is None else catalogue), stderr="")
    if catalogue is None:
        def fail(*a, **k):
            raise RuntimeError("owned scanner refusal")
        monkeypatch.setattr(redaction, "scrub_payload", fail)
    monkeypatch.setattr(sync.subprocess, "run", run)
    monkeypatch.setattr(crons, "_ls_call", lambda *a, **k: [])
    monkeypatch.setattr(dashboard, "_budget_paused", False)
    app = Flask(__name__)
    app.register_blueprint(crons.bp_crons)
    response = app.test_client().post(path, json=body)
    assert response.status_code == 503, response.get_json()
    assert len(calls) == 1 and calls[0][1:3] == ["cron", "list"]


def test_valid_empty_bulk_catalogue_remains_measured_zero(context, monkeypatch):
    from flask import Flask

    from routes import crons
    monkeypatch.setattr(sync.subprocess, "run", lambda *a, **k:
                        SimpleNamespace(returncode=0, stdout='{"jobs":[]}', stderr=""))
    app = Flask(__name__)
    app.register_blueprint(crons.bp_crons)
    response = app.test_client().post("/api/cron/kill-all", json={"runtime": "openclaw"})
    assert response.status_code == 200
    assert response.get_json()["ok"] is True
    assert response.get_json()["disabled"] == 0


def test_redacted_native_identity_is_never_used_as_a_command_target(context, monkeypatch):
    from flask import Flask

    from routes import crons
    calls = []
    def run(cmd, **kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout=json.dumps({"jobs": [
            {"id": "ghp_" + "D" * 40, "enabled": True}]}), stderr="")
    monkeypatch.setattr(sync.subprocess, "run", run)
    app = Flask(__name__)
    app.register_blueprint(crons.bp_crons)
    response = app.test_client().post("/api/cron/kill-all", json={"runtime": "openclaw"})
    assert response.status_code == 503
    assert len(calls) == 1 and calls[0][1:3] == ["cron", "list"]


def test_partial_bulk_failure_preserves_count_without_complete_success(context, monkeypatch):
    from flask import Flask

    from routes import crons
    def run(cmd, **kwargs):
        if cmd[2] == "list":
            return SimpleNamespace(returncode=0, stdout=json.dumps({"jobs": [
                {"id": "first", "enabled": True}, {"id": "second", "enabled": True}]}), stderr="")
        return SimpleNamespace(returncode=0 if cmd[-1] == "first" else 1, stdout="{}", stderr="")
    monkeypatch.setattr(sync.subprocess, "run", run)
    app = Flask(__name__)
    app.register_blueprint(crons.bp_crons)
    response = app.test_client().post("/api/cron/kill-all", json={"runtime": "openclaw"})
    assert response.status_code == 502
    result = response.get_json()
    assert result["ok"] is False and result["disabled"] == 1 and len(result["errors"]) == 1


def _relay_capture(monkeypatch, rows=()):
    from clawmetry import local_store
    receipts = []
    class InlineThread:
        def __init__(self, *, target, daemon):
            self.target = target
        def start(self):
            self.target()
    monkeypatch.setattr(sync, "threading", SimpleNamespace(Thread=InlineThread))
    monkeypatch.setattr(sync, "encrypt_payload", lambda body, key: body)
    monkeypatch.setattr(sync, "_post", lambda path, body, key: receipts.append(body["blob"]))
    monkeypatch.setattr(local_store, "get_store", lambda **kwargs:
                        SimpleNamespace(query_crons=lambda **kw: list(rows)))
    config = {"encryption_key": "owned-fixture-only", "api_key": "owned-fixture-only", "node_id": "owned"}
    action = {"id": "owned-action", "cache_key": "owned-cache", "name": "owned",
              "schedule": {"kind": "every", "everyMs": 60000}, "jobId": "owned", "action": "delete"}
    return config, action, receipts


@pytest.mark.parametrize("handler", ["_action_cron_create", "_action_cron_op", "_action_cron_killall", "_action_cron_fix"])
@pytest.mark.parametrize("runtime", ["hermes", False, None, ["openclaw"]])
def test_relay_runtime_refusal_precedes_every_native_command(context, monkeypatch, handler, runtime):
    _, calls = context
    monkeypatch.setattr(sync.subprocess, "Popen", lambda cmd, **kwargs:
                        calls.append(cmd))
    config, action, receipts = _relay_capture(monkeypatch)
    getattr(sync, handler)(config, {**action, "runtime": runtime})
    assert calls == []
    assert len(receipts) == 1 and receipts[0]["status"] == "error"


def test_relay_fix_uses_observed_native_profile(context, monkeypatch):
    root, _ = context
    config, action, receipts = _relay_capture(monkeypatch, [
        {"cron_id": "owned", "agent_type": "openclaw"}])
    started = []
    monkeypatch.setattr(sync.subprocess, "Popen", lambda cmd, **kwargs:
                        started.append((cmd, {key: kwargs["env"].get(key) for key in (
                            "OPENCLAW_STATE_DIR", "OPENCLAW_CONFIG_PATH")})))
    sync._action_cron_fix(config, {**action, "runtime": "openclaw"})
    assert len(started) == 1
    assert started[0][1].get("OPENCLAW_STATE_DIR") == str(root.resolve())
    assert started[0][1].get("OPENCLAW_CONFIG_PATH") == str(root.resolve() / "openclaw.json")
    assert receipts[0]["status"] == "done"


def test_relay_ambiguous_schedule_owner_refuses_before_native_command(context, monkeypatch):
    _, calls = context
    config, action, receipts = _relay_capture(monkeypatch, [
        {"cron_id": "owned", "agent_type": "openclaw"},
        {"cron_id": "owned", "agent_type": "hermes"}])
    sync._action_cron_op(config, action)
    assert calls == []
    assert receipts[0]["status"] == "error"


def test_relay_owned_schedule_positive_keeps_command_success(context, monkeypatch):
    _, calls = context
    config, action, receipts = _relay_capture(monkeypatch, [
        {"cron_id": "owned", "agent_type": "openclaw"}])
    sync._action_cron_op(config, {**action, "runtime": "openclaw"})
    assert len(calls) == 1 and calls[0][0][1:3] == ["cron", "rm"]
    assert receipts[0]["status"] == "done"


def test_relay_withheld_bulk_catalogue_is_error_without_disable(context, monkeypatch):
    from clawmetry import redaction
    config, action, receipts = _relay_capture(monkeypatch)
    calls = []
    def run(cmd, **kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout='{"jobs":[{"id":"owned","enabled":true}]}', stderr="")
    def fail(*a, **k):
        raise RuntimeError("owned scanner refusal")
    monkeypatch.setattr(sync.subprocess, "run", run)
    monkeypatch.setattr(redaction, "scrub_payload", fail)
    sync._action_cron_killall(config, {**action, "runtime": "openclaw"})
    assert len(calls) == 1 and calls[0][1:3] == ["cron", "list"]
    assert receipts[0]["status"] == "error"
    assert receipts[0]["disabled"] == 0
    assert "Emergency stop:" not in receipts[0]["message"]


@pytest.mark.parametrize("handler", ["_action_cron_create", "_action_cron_op", "_action_cron_killall", "_action_cron_fix"])
def test_relay_post_failure_logs_no_diagnostic_content(context, monkeypatch, caplog, handler):
    config, action, _ = _relay_capture(monkeypatch)
    canary = "ghp_" + "E" * 40
    def fail(*a, **k):
        raise OSError(canary)
    monkeypatch.setattr(sync, "_post", fail)
    getattr(sync, handler)(config, {**action, "runtime": "hermes"})
    assert canary not in caplog.text


@pytest.mark.parametrize("qualified", [True, False])
def test_http_fix_uses_persisted_context_and_observed_profile(context, monkeypatch, qualified):
    import threading

    from flask import Flask

    import dashboard
    from routes import crons
    root, calls = context
    if not qualified:
        (root / "openclaw.json").unlink()
    class InlineThread:
        def __init__(self, *, target, daemon):
            self.target = target
        def start(self):
            self.target()
    monkeypatch.setattr(threading, "Thread", InlineThread)
    def forbidden_raw_read():
        raise AssertionError("HTTP repair read native files")
    monkeypatch.setattr(dashboard, "_get_crons", forbidden_raw_read)
    monkeypatch.setattr(crons, "_ls_call", lambda *a, **k:
                        [{"cron_id": "owned", "agent_type": "openclaw", "name": "owned", "data": {}}])
    app = Flask(__name__)
    app.register_blueprint(crons.bp_crons)
    response = app.test_client().post("/api/cron/fix", json={"runtime": "openclaw", "jobId": "owned"})
    assert response.status_code == (202 if qualified else 409)
    assert len(calls) == (1 if qualified else 0)
    if qualified:
        assert calls[0][1]["OPENCLAW_STATE_DIR"] == str(root.resolve())
        assert calls[0][1]["OPENCLAW_CONFIG_PATH"] == str(root.resolve() / "openclaw.json")
