"""`clawmetry update --unattended` must defer to the daemon's update policy.

Bug pinned here: the desktop shell's 6h auto-upgrade path shelled the venv's
`clawmetry update`, which was a bare `pip install --upgrade clawmetry` that
read neither CLAWMETRY_AUTOUPDATE_MIN_AGE_HOURS nor CLAWMETRY_AUTO_UPDATE —
so a desktop install silently ignored the operator's stability window and
kill switch that the daemon's own updater (routes/update_check.py) honors.
The fix adds `--unattended`, which routes target selection through the very
same policy helpers (no duplicated semantics) and pins the pip install to
the newest aged-in release.
"""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import clawmetry.cli as cli  # noqa: E402
import routes.update_check as uc  # noqa: E402


def _iso(hours_ago):
    return (
        datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    ).isoformat().replace("+00:00", "Z")


def _pypi_payload(latest, releases_spec):
    """releases_spec: {version: hours_ago}."""
    return {
        "info": {"version": latest},
        "releases": {
            ver: [{"upload_time_iso_8601": _iso(ago)}]
            for ver, ago in releases_spec.items()
        },
    }


class _FakeResp:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _patch_pypi(monkeypatch, payload):
    import urllib.request

    monkeypatch.setattr(
        urllib.request, "urlopen", lambda req, timeout=10: _FakeResp(payload)
    )


def _arm(monkeypatch):
    """Explicitly re-arm auto-update so the test is deterministic even on a
    CI runner (where the implicit CI disable would otherwise kick in)."""
    monkeypatch.setenv("CLAWMETRY_AUTO_UPDATE", "1")


# ── kill switch ──────────────────────────────────────────────────────────────

def test_kill_switch_blocks_unattended_before_any_network(monkeypatch):
    monkeypatch.setenv("CLAWMETRY_AUTO_UPDATE", "0")
    import urllib.request

    def _boom(*a, **k):
        raise AssertionError("PyPI must not be contacted when the kill switch is on")

    monkeypatch.setattr(urllib.request, "urlopen", _boom)
    target, reason = cli._unattended_update_target("0.12.500")
    assert target is None
    assert "kill switch" in reason.lower() or "disabled" in reason.lower()


def test_richer_falsy_values_block_unattended(monkeypatch):
    # The daemon's parser accepts false/no/off, not just the literal "0".
    for val in ("false", "no", "off", "FALSE"):
        monkeypatch.setenv("CLAWMETRY_AUTO_UPDATE", val)
        target, _ = cli._unattended_update_target("0.12.500")
        assert target is None, val


def test_ci_environment_implicitly_blocks_unattended(monkeypatch):
    monkeypatch.delenv("CLAWMETRY_AUTO_UPDATE", raising=False)
    monkeypatch.setenv("CI", "true")
    target, _ = cli._unattended_update_target("0.12.500")
    assert target is None


# ── stability window ─────────────────────────────────────────────────────────

def test_min_age_window_pins_newest_aged_in_release(monkeypatch):
    _arm(monkeypatch)
    monkeypatch.setenv("CLAWMETRY_AUTOUPDATE_MIN_AGE_HOURS", "48")
    _patch_pypi(monkeypatch, _pypi_payload("0.12.518", {
        "0.12.500": 200, "0.12.510": 60, "0.12.518": 2,
    }))
    target, reason = cli._unattended_update_target("0.12.500")
    # 0.12.518 is the absolute latest but only 2h old; 0.12.510 has aged in.
    assert target == "0.12.510"
    assert "0.12.510" in reason


def test_min_age_window_installs_nothing_when_all_too_fresh(monkeypatch):
    _arm(monkeypatch)
    monkeypatch.setenv("CLAWMETRY_AUTOUPDATE_MIN_AGE_HOURS", "48")
    _patch_pypi(monkeypatch, _pypi_payload("0.12.518", {
        "0.12.500": 200, "0.12.514": 20, "0.12.518": 2,
    }))
    target, reason = cli._unattended_update_target("0.12.500")
    assert target is None
    assert "stability window" in reason


def test_default_zero_window_targets_latest(monkeypatch):
    _arm(monkeypatch)
    monkeypatch.delenv("CLAWMETRY_AUTOUPDATE_MIN_AGE_HOURS", raising=False)
    _patch_pypi(monkeypatch, _pypi_payload("0.12.518", {
        "0.12.500": 200, "0.12.518": 0.01,
    }))
    target, _ = cli._unattended_update_target("0.12.500")
    assert target == "0.12.518"


def test_policy_reuses_daemon_helpers_not_a_copy(monkeypatch):
    """Drift guard: the CLI must consult routes/update_check.py's selection
    logic, so a future policy change there automatically applies here."""
    _arm(monkeypatch)
    _patch_pypi(monkeypatch, _pypi_payload("0.12.518", {"0.12.518": 100}))
    sentinel = {"called": False}

    def _fake_newest(releases, current, min_age):
        sentinel["called"] = True
        return "9.9.9"

    monkeypatch.setattr(uc, "_newest_aged_in_version", _fake_newest)
    target, _ = cli._unattended_update_target("0.12.500")
    assert sentinel["called"]
    assert target == "9.9.9"


def test_policy_import_failure_fails_closed(monkeypatch):
    """If the policy helpers cannot be evaluated, an unattended run must
    install NOTHING (never more than the policy allows)."""
    import builtins

    real_import = builtins.__import__

    def _blocked(name, *a, **k):
        if name.startswith("routes.update_check") or name == "routes":
            raise ImportError("simulated broken install")
        return real_import(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", _blocked)
    target, reason = cli._unattended_update_target("0.12.500")
    assert target is None
    assert "policy unavailable" in reason.lower()


# ── _cmd_update wiring ───────────────────────────────────────────────────────

def _run_recorder(monkeypatch, returncode=0, stdout=""):
    import subprocess

    calls = []

    def _fake_run(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    return calls


def test_cmd_update_unattended_skip_runs_no_pip(monkeypatch, capsys):
    calls = _run_recorder(monkeypatch)
    monkeypatch.setattr(
        cli, "_unattended_update_target",
        lambda current: (None, "Unattended updates disabled (test)"),
    )
    cli._cmd_update(SimpleNamespace(unattended=True))
    assert calls == []
    assert "disabled" in capsys.readouterr().out.lower()


def test_cmd_update_unattended_pins_target_version(monkeypatch):
    from dashboard import __version__ as current

    # Report the current version back from the post-install probe so the
    # command takes the quiet "already latest" branch (no daemon restart).
    calls = _run_recorder(monkeypatch, returncode=0, stdout=current + "\n")
    monkeypatch.setattr(
        cli, "_unattended_update_target",
        lambda cur: ("0.12.999", "Unattended target: v0.12.999"),
    )
    cli._cmd_update(SimpleNamespace(unattended=True))
    pip_cmd = calls[0]
    assert "clawmetry==0.12.999" in pip_cmd
    assert "clawmetry" not in pip_cmd[pip_cmd.index("clawmetry==0.12.999") + 1:]


def test_cmd_update_plain_still_upgrades_unpinned(monkeypatch):
    from dashboard import __version__ as current

    calls = _run_recorder(monkeypatch, returncode=0, stdout=current + "\n")

    def _no_policy(cur):
        raise AssertionError("plain update must not consult unattended policy")

    monkeypatch.setattr(cli, "_unattended_update_target", _no_policy)
    cli._cmd_update(SimpleNamespace(unattended=False))
    assert "clawmetry" in calls[0]


# ── #5357: a failed upgrade must never leave zero packages installed ───────
#
# `pip install --upgrade` uninstalls the old version before installing the
# new one. Live-hit on Windows 2026-08-29: the daemon still held
# `clawmetry.exe` open seconds after a fresh wheel upload, so pip's overwrite
# failed AFTER the uninstall already ran, leaving the venv with the launcher
# stub but no `clawmetry` package at all. `_cmd_update` must roll back to the
# version that was running before the attempt, mirroring the rollback
# `routes/meta.py::perform_self_update` already does for the daemon path
# (tests/test_self_update_timeout_rollback.py).

def _multi_run_recorder(monkeypatch, responses):
    """Like ``_run_recorder`` but returns a DIFFERENT canned result per call,
    so a test can tell the failed upgrade call apart from the rollback call
    that follows it."""
    import subprocess

    calls = []

    def _fake_run(cmd, **kw):
        calls.append(cmd)
        idx = len(calls) - 1
        if idx < len(responses):
            return responses[idx]
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    return calls


def test_cmd_update_failure_restores_previous_version(monkeypatch, capsys):
    from dashboard import __version__ as current

    calls = _multi_run_recorder(monkeypatch, [
        SimpleNamespace(returncode=1, stdout="", stderr="boom"),  # failed upgrade
        SimpleNamespace(returncode=0, stdout="", stderr=""),      # rollback reinstall
    ])
    with pytest.raises(SystemExit) as exc:
        cli._cmd_update(SimpleNamespace(unattended=False))
    assert exc.value.code == 1
    assert len(calls) == 2, calls
    rollback_cmd = calls[1]
    assert "--force-reinstall" in rollback_cmd
    assert f"clawmetry=={current}" in rollback_cmd
    assert "Restored previous version" in capsys.readouterr().out


def test_cmd_update_timeout_restores_previous_version(monkeypatch):
    from dashboard import __version__ as current
    import subprocess

    calls = []

    def _fake_run(cmd, **kw):
        calls.append(cmd)
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(cmd, 120)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    with pytest.raises(SystemExit) as exc:
        cli._cmd_update(SimpleNamespace(unattended=False))
    assert exc.value.code == 1
    assert len(calls) == 2, calls
    assert "--force-reinstall" in calls[1]
    assert f"clawmetry=={current}" in calls[1]


def test_cmd_update_success_never_rolls_back(monkeypatch):
    from dashboard import __version__ as current

    # stdout echoes `current` back so the command takes the quiet
    # "already latest" branch (no daemon-restart shell-out to record too).
    calls = _run_recorder(monkeypatch, returncode=0, stdout=current + "\n")
    cli._cmd_update(SimpleNamespace(unattended=False))
    assert not any("--force-reinstall" in c for c in calls)


def test_restore_previous_install_skips_unknown_version(monkeypatch):
    """No version to roll back to (the pre-upgrade probe itself failed) must
    never shell out — reinstalling ``clawmetry==unknown`` can only fail."""
    import subprocess

    def _boom(*a, **k):
        raise AssertionError("must not attempt a reinstall with no known version")

    monkeypatch.setattr(subprocess, "run", _boom)
    cli._restore_previous_install("unknown")
    cli._restore_previous_install("")


def test_real_parser_wires_unattended_into_cmd_update(monkeypatch):
    """The desktop shell shells `clawmetry update --unattended`; if the flag
    ever disappears from the real parser, every desktop install would trip
    the shell's one-shot compat fallback and silently run policy-free
    upgrades forever."""
    captured = {}
    monkeypatch.setattr(
        cli, "_cmd_update", lambda args=None: captured.setdefault("args", args)
    )
    monkeypatch.setattr(sys, "argv", ["clawmetry", "update", "--unattended"])
    # cli.main() tags the process CLAWMETRY_ROLE=dashboard in os.environ.
    # Registering the variable with monkeypatch restores it at teardown;
    # left set, every later test in the process got a read-only _ProxyStore
    # from local_store.get_store() and could not write a row.
    monkeypatch.delenv("CLAWMETRY_ROLE", raising=False)
    cli.main()
    assert getattr(captured["args"], "unattended", False) is True


# ── update_respawn & update_guard reliability ────────────────────────────────


def test_update_respawn_relaunch_survives_pip_timeout_and_oserror(monkeypatch, tmp_path):
    """A pip TimeoutExpired or OSError must retry and still relaunch the service."""
    import subprocess
    from clawmetry import update_respawn as ur

    lockdir = tmp_path / ".clawmetry"
    lockdir.mkdir()
    lock = lockdir / "update-in-progress.lock"
    lock.write_text("held")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(ur, "_wait_for_pid_exit", lambda pid, timeout_secs=90.0: True)
    sleeps = []
    monkeypatch.setattr(ur.time, "sleep", lambda s: sleeps.append(s))

    attempts = []

    def _flaky_run(cmd, **kw):
        attempts.append(cmd)
        if len(attempts) == 2:
            raise OSError("pip launcher unavailable")
        raise subprocess.TimeoutExpired(cmd, 300)

    relaunched = []
    monkeypatch.setattr(ur.subprocess, "run", _flaky_run)
    monkeypatch.setattr(
        ur.subprocess, "Popen", lambda cmd, **kw: relaunched.append(cmd)
    )

    rc = ur.main(["1234", "0.12.99", str(tmp_path / "r.log"), "clawmetry", "serve"])
    assert rc == 1
    assert len(attempts) == 3, f"expected 3 pip attempts, got {len(attempts)}"
    assert sleeps == [20, 60]
    assert not lock.exists(), "lock must be released even after TimeoutExpired/OSError"
    assert relaunched == [["clawmetry", "serve"]], (
        "daemon must still be relaunched after pip TimeoutExpired/OSError"
    )


def test_update_respawn_does_not_sleep_after_final_failed_attempt(monkeypatch, tmp_path):
    """When all 3 pip attempts fail, do not waste 120s sleeping after attempt 3."""
    from clawmetry import update_respawn as ur

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(ur, "_wait_for_pid_exit", lambda pid, timeout_secs=90.0: True)
    sleeps = []
    monkeypatch.setattr(ur.time, "sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr(
        ur.subprocess, "run", lambda cmd, **kw: SimpleNamespace(returncode=1)
    )
    relaunched = []
    monkeypatch.setattr(
        ur.subprocess, "Popen", lambda cmd, **kw: relaunched.append(cmd)
    )

    log_path = tmp_path / "r.log"
    rc = ur.main(["1234", "0.12.99", str(log_path), "clawmetry", "serve"])
    assert rc == 1
    assert sleeps == [20, 60]
    assert relaunched == [["clawmetry", "serve"]]
    log_text = log_path.read_text(encoding="utf-8")
    assert "retrying in 120s" not in log_text


def test_update_respawn_closes_log_handle_on_abort_and_relaunch(monkeypatch, tmp_path):
    """The opened restart.log handle must be closed on both early abort and normal exit."""
    import builtins
    from clawmetry import update_respawn as ur

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(ur.time, "sleep", lambda s: None)

    opened = []
    real_open = builtins.open

    def _track_open(path, *args, **kwargs):
        fh = real_open(path, *args, **kwargs)
        if str(path).endswith(".log"):
            opened.append(fh)
        return fh

    monkeypatch.setattr(builtins, "open", _track_open)

    # Case 1: early abort when parent does not exit.
    monkeypatch.setattr(ur, "_wait_for_pid_exit", lambda pid, timeout_secs=90.0: False)
    assert ur.main(["1234", "0.12.99", str(tmp_path / "abort.log"), "x.exe"]) == 1
    assert len(opened) == 1 and opened[-1].closed is True

    # Case 2: normal relaunch path.
    monkeypatch.setattr(ur, "_wait_for_pid_exit", lambda pid, timeout_secs=90.0: True)
    monkeypatch.setattr(
        ur.subprocess, "run", lambda cmd, **kw: SimpleNamespace(returncode=0)
    )
    monkeypatch.setattr(ur.subprocess, "Popen", lambda cmd, **kw: None)
    assert ur.main(["1234", "0.12.99", str(tmp_path / "ok.log"), "x.exe"]) == 0
    assert len(opened) == 2 and opened[-1].closed is True


def test_update_guard_pip_install_uses_only_binary_on_windows(monkeypatch):
    """Windows rollback pip install must pass --only-binary=:all: to avoid MSVC builds."""
    import os
    from clawmetry import update_guard as ug

    class _WinOsProxy:
        name = "nt"

        def __getattr__(self, attr):
            return getattr(os, attr)

    calls = []

    def _fake_run(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(ug, "os", _WinOsProxy())
    monkeypatch.setattr(ug.subprocess, "run", _fake_run)

    assert ug._pip_install_version("0.12.1") is True
    pip_calls = [c for c in calls if "pip" in c and "install" in c]
    assert len(pip_calls) == 1
    assert "--only-binary=:all:" in pip_calls[0]
    assert "clawmetry==0.12.1" in pip_calls[0]


def test_update_guard_expires_nonfinite_ts_and_ignores_bool_boots(monkeypatch, tmp_path):
    """Non-finite ts (NaN/inf) must expire the guard; bool boots must not count as 1."""
    import time
    from clawmetry import update_guard as ug

    state_path = tmp_path / "update_state.json"
    monkeypatch.setattr(ug, "STATE_PATH", state_path)
    monkeypatch.setattr(ug, "ROLLBACK_MARKER", tmp_path / "update_rollback.json")

    for bad_ts in ("NaN", "Infinity", "-Infinity"):
        state_path.write_text(
            f'{{"prev": "0.12.1", "target": "0.12.2", "ts": {bad_ts}, "boots": 0}}'
        )
        assert ug.check_boot_and_maybe_rollback("0.12.2") == "expired"
        assert not state_path.exists()

    # Bool boots must be normalized to 0 before incrementing to 1.
    state_path.write_text(
        json.dumps({"prev": "0.12.1", "target": "0.12.2", "ts": time.time(), "boots": True})
    )
    timers = []
    monkeypatch.setattr(
        ug.threading,
        "Timer",
        lambda delay, fn: SimpleNamespace(
            daemon=False, start=lambda: timers.append((delay, fn))
        ),
    )
    assert ug.check_boot_and_maybe_rollback("0.12.2") == "armed"
    saved = json.loads(state_path.read_text())
    assert saved["boots"] == 1
    assert len(timers) == 1
