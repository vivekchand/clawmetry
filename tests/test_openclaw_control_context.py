"""Native controls use only the observed profile; subprocesses are inert.

AC-PROM-046.1: source-level regressions only. Released native/UI acceptance
remains separately required by the private closure ledger.
"""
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
