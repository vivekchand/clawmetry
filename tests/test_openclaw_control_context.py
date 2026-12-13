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
        calls.append((cmd, kwargs["env"]))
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
    assert dict(os.environ) == before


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
