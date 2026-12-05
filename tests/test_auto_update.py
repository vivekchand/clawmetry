"""Auto-update gating: default ON for the supervised sync-daemon role
(0.12.494+), opt-in for the dashboard role; never re-triggers pip once a
restart is pending; honours the CLAWMETRY_AUTO_UPDATE kill switch and the
release-age stability rail.

The upgrade itself goes through the same vetted path as the manual "Update
now" button (routes.meta.perform_self_update), which is mocked here — these
tests are about the *gating*, not the pip/restart mechanics.
"""
from __future__ import annotations

import importlib
import os
import time


def _uc():
    import routes.update_check as uc
    return importlib.reload(uc)


def _as_daemon(uc, monkeypatch):
    """Run the checker as the supervised sync daemon (the default-on role).

    Pins the restart plan to the supervised-POSIX "exit" path so these
    gating tests behave identically on every CI OS — on a Windows runner
    the real plan would be "respawn" (out-of-process helper, no in-process
    pip), which is covered by its own dedicated tests below.
    """
    monkeypatch.delenv("CLAWMETRY_AUTO_UPDATE", raising=False)
    # These tests simulate a USER machine; GitHub Actions exports CI=true,
    # which now implicitly disables auto-update (ephemeral runners must
    # never swap themselves for a newer wheel mid-job).
    monkeypatch.delenv("CI", raising=False)
    uc._process_role = "daemon"
    monkeypatch.setattr(uc, "_daemon_supervised", lambda: True)
    monkeypatch.setattr(uc, "_restart_plan", lambda r, p, s: "exit")
    monkeypatch.setattr(uc, "_record_update_attempt", lambda *a, **k: None)


def _mock_self_update(monkeypatch, calls, ok=True, restarts=None):
    import routes.meta as meta

    def _fake(reason="manual", restart=True, target_version=None):
        calls.append(reason)
        if restarts is not None:
            restarts.append(restart)
        return ({"ok": ok, "old_version": "0.12.1", "new_version": "0.12.2"},
                200 if ok else 500)

    monkeypatch.setattr(meta, "perform_self_update", _fake)


def test_auto_update_off_does_not_upgrade(monkeypatch):
    uc = _uc()
    _as_daemon(uc, monkeypatch)
    monkeypatch.setattr(uc, "_get_update_check_config", lambda: {"auto_update": False})
    calls = []
    _mock_self_update(monkeypatch, calls)
    uc._maybe_auto_update("0.12.1", "0.12.2")
    assert calls == [], "must not upgrade when auto_update is off"


def test_auto_update_on_upgrades_once(monkeypatch):
    uc = _uc()
    _as_daemon(uc, monkeypatch)
    monkeypatch.setattr(uc, "_get_update_check_config", lambda: {"auto_update": True})
    calls = []
    _mock_self_update(monkeypatch, calls)
    uc._maybe_auto_update("0.12.1", "0.12.2")
    assert calls == ["auto"], "must upgrade once when auto_update is on"
    # Guard: a second check before the restart lands must NOT re-trigger pip.
    uc._maybe_auto_update("0.12.1", "0.12.2")
    assert calls == ["auto"], "must not re-trigger while a restart is pending"


def test_auto_update_failure_allows_retry_after_backoff(monkeypatch):
    """A failed install is retryable, but only after the failure backoff —
    with the 60s check loop an immediately-retryable failure would re-run
    pip against a broken target every minute."""
    uc = _uc()
    _as_daemon(uc, monkeypatch)
    monkeypatch.setattr(uc, "_get_update_check_config", lambda: {"auto_update": True})
    calls = []
    _mock_self_update(monkeypatch, calls, ok=False)
    uc._maybe_auto_update("0.12.1", "0.12.2")
    assert calls == ["auto"]
    # Within the backoff window the same target is NOT retried.
    uc._maybe_auto_update("0.12.1", "0.12.2")
    assert calls == ["auto"], "failed target must back off, not retry every check"
    # A DIFFERENT (newer) target is not blocked by the failed one's backoff.
    uc._maybe_auto_update("0.12.1", "0.12.3")
    assert calls == ["auto", "auto"], "a new target must not inherit the backoff"
    # Once the backoff deadline passes, the original target is retryable.
    import time as _t
    uc._failed_update_attempts["0.12.2"] = _t.monotonic() - 1
    uc._maybe_auto_update("0.12.1", "0.12.2")
    assert calls == ["auto", "auto", "auto"], \
        "a failed auto-update must be retryable after the backoff"


def test_propagation_lag_gets_short_backoff(monkeypatch):
    """'No matching distribution' is the PyPI simple-index propagation race
    (the JSON API advertises a release 1-3 minutes before pip can install
    it) — it must retry in ~2 minutes, NOT the full broken-target backoff.
    Caught live 2026-07-10: the very first fast-loop update attempt hit this
    and sat out a 30-minute backoff for a 2-minute lag."""
    import time as _t
    import routes.meta as meta
    uc = _uc()
    _as_daemon(uc, monkeypatch)
    monkeypatch.setattr(uc, "_get_update_check_config", lambda: {"auto_update": True})

    def _fake(reason="manual", restart=True, target_version=None):
        return ({"ok": False,
                 "error": "pip exit 1: No matching distribution found for "
                          "clawmetry==0.12.551"}, 500)

    monkeypatch.setattr(meta, "perform_self_update", _fake)
    t0 = _t.monotonic()
    uc._maybe_auto_update("0.12.550", "0.12.551")
    deadline = uc._failed_update_attempts.get("0.12.551")
    assert deadline is not None
    wait = deadline - t0
    assert wait <= uc._propagation_retry_secs() + 5, (
        f"propagation lag backed off {wait:.0f}s; must be ~"
        f"{uc._propagation_retry_secs():.0f}s, not the broken-target backoff"
    )
    # A non-propagation failure still gets the long backoff.
    def _fake_broken(reason="manual", restart=True, target_version=None):
        return ({"ok": False, "error": "pip exit 1: some real build error"}, 500)

    monkeypatch.setattr(meta, "perform_self_update", _fake_broken)
    uc._maybe_auto_update("0.12.550", "0.12.552")
    deadline2 = uc._failed_update_attempts.get("0.12.552")
    assert deadline2 is not None
    assert (deadline2 - _t.monotonic()) > uc._propagation_retry_secs() + 60, \
        "a real install failure must keep the long backoff"


def test_auto_update_in_allowed_config_keys(monkeypatch):
    """The config setter must accept `auto_update` (else the toggle is a no-op).

    A real POST also stamps auto_update_user_set=True, so the universal
    self-heal (test_auto_update_self_heal.py) never overwrites a choice a
    human actually made."""
    from flask import Flask
    uc = _uc()
    captured = {}
    monkeypatch.setattr(uc, "_set_update_check_config", lambda u: captured.update(u))
    app = Flask(__name__)
    with app.test_request_context(json={"auto_update": True, "bogus": "x"}):
        uc.api_update_check_config_post()
    assert captured == {"auto_update": True, "auto_update_user_set": True}, \
        "auto_update must pass the allow-list, bogus keys filtered, and be marked user-set"


def test_auto_update_installs_given_target(monkeypatch):
    """The stability-window rail now lives in target SELECTION
    (_newest_aged_in_version, covered in test_autoupdate_newest_aged.py). Once a
    concrete aged-in ``target`` reaches _maybe_auto_update, it installs it and
    passes it through to perform_self_update as ``target_version``."""
    uc = _uc()
    _as_daemon(uc, monkeypatch)
    monkeypatch.setattr(uc, "_get_update_check_config", lambda: {"auto_update": True})
    import routes.meta as meta
    seen = {}

    def _fake(reason="manual", restart=True, target_version=None):
        seen["reason"] = reason
        seen["target"] = target_version
        return ({"ok": True}, 200)

    monkeypatch.setattr(meta, "perform_self_update", _fake)
    uc._maybe_auto_update("0.12.1", "0.12.10", latest="0.12.18")
    assert seen == {"reason": "auto", "target": "0.12.10"}, \
        "must install the chosen aged-in target, pinned via target_version"


def test_auto_update_ignores_target_not_newer(monkeypatch):
    """A target equal to or older than current is a no-op (defensive)."""
    uc = _uc()
    _as_daemon(uc, monkeypatch)
    calls = []
    _mock_self_update(monkeypatch, calls)
    monkeypatch.setattr(uc, "_get_update_check_config", lambda: {"auto_update": True})
    uc._maybe_auto_update("0.12.10", "0.12.10")
    assert calls == [], "must not upgrade to the same (or an older) version"


# ── Default-on policy + rails (0.12.494) ────────────────────────────────────


def test_auto_update_default_is_on(monkeypatch):
    """REGRESSION GUARD for the 2026-06-09 stale-fleet audit: with no stored
    config at all, auto_update must default to True. (Fails on the old
    opt-in default — that default left 92% of active nodes months stale.)"""
    uc = _uc()
    # Empty config store: every read falls through to the defaults dict.
    monkeypatch.setattr(uc, "_get_fleet_db_lock", lambda: __import__("threading").Lock())

    class _EmptyDb:
        def execute(self, *a, **k):
            class _R:
                def fetchall(self):
                    return []

                def fetchone(self):
                    return None
            return _R()

        def close(self):
            pass

    monkeypatch.setattr(uc, "_get_fleet_db", lambda: _EmptyDb())
    assert uc._get_update_check_config()["auto_update"] is True


def test_env_kill_switch_blocks_auto_update(monkeypatch):
    uc = _uc()
    _as_daemon(uc, monkeypatch)
    monkeypatch.setenv("CLAWMETRY_AUTO_UPDATE", "0")
    monkeypatch.setattr(uc, "_get_update_check_config", lambda: {"auto_update": True})
    calls = []
    _mock_self_update(monkeypatch, calls)
    uc._maybe_auto_update("0.12.1", "0.12.2")
    assert calls == [], "CLAWMETRY_AUTO_UPDATE=0 must hard-disable auto-update"


def test_dashboard_role_default_on_installs(monkeypatch):
    """REGRESSION GUARD for the 2026-07-28 founder directive: a release must
    reach EVERY install within minutes, so the dashboard role acts on the
    default-on policy too. (Fails on the old daemon-only rail, which left
    every local-only install — no daemon — permanently stale: the founder's
    Windows demo box sat a full release behind with the banner reporting
    update_available=true.)"""
    uc = _uc()
    monkeypatch.delenv("CLAWMETRY_AUTO_UPDATE", raising=False)
    # These tests simulate a USER machine; GitHub Actions exports CI=true,
    # which now implicitly disables auto-update (ephemeral runners must
    # never swap themselves for a newer wheel mid-job).
    monkeypatch.delenv("CI", raising=False)
    assert uc._process_role == "dashboard"  # reload resets the role
    monkeypatch.setattr(uc, "_get_update_check_config", lambda: {"auto_update": True})
    monkeypatch.setattr(uc, "_dashboard_supervised", lambda: False)
    monkeypatch.setattr(uc, "_restart_plan", lambda r, p, s: "exec")
    monkeypatch.setattr(uc, "_record_update_attempt", lambda *a, **k: None)
    scheduled = []
    monkeypatch.setattr(uc, "_schedule_exec_restart", lambda: scheduled.append("exec"))
    monkeypatch.setattr(uc, "_schedule_windows_respawn", lambda: scheduled.append("respawn"))
    calls, restarts = [], []
    _mock_self_update(monkeypatch, calls, restarts=restarts)
    uc._maybe_auto_update("0.12.1", "0.12.2")
    assert calls == ["auto"], "dashboard role must install on the default-on policy"
    # Unsupervised process must not exit-and-die: it restarts in place.
    assert restarts == [False]
    assert scheduled == ["exec"]


def test_restart_plan_matrix():
    """Every role/platform/supervision combination actively restarts."""
    uc = _uc()
    # Windows: always the detached respawn (no supervisor, no usable execv).
    assert uc._restart_plan("daemon", "win32", False) == "respawn"
    assert uc._restart_plan("dashboard", "win32", True) == "respawn"
    # POSIX supervised: exit and let launchd/systemd respawn.
    assert uc._restart_plan("daemon", "darwin", True) == "exit"
    assert uc._restart_plan("dashboard", "linux", True) == "exit"
    # POSIX unsupervised: in-place re-exec.
    assert uc._restart_plan("daemon", "linux", False) == "exec"
    assert uc._restart_plan("dashboard", "darwin", False) == "exec"


def test_respawn_cmdline_console_script_vs_module(monkeypatch, tmp_path):
    uc = _uc()
    import sys as _sys
    exe = tmp_path / "clawmetry.exe"
    exe.write_bytes(b"MZ")
    monkeypatch.setattr(_sys, "argv", [str(exe), "--port", "8900"])
    assert uc._respawn_cmdline() == [str(exe), "--port", "8900"], \
        "console-script installs must relaunch via the launcher exe"
    monkeypatch.setattr(_sys, "argv", ["dashboard.py", "--port", "8900"])
    assert uc._respawn_cmdline() == [_sys.executable, "dashboard.py", "--port", "8900"], \
        "module runs must relaunch via the interpreter"
    # Windows console-script quirk: inside a clawmetry.exe process argv[0]
    # is the EXTENSIONLESS launcher path. Revert-proof for the Errno 2
    # relaunch failure on the first live unattended update (2026-07-28):
    # a perfect install died at the relaunch because the fallback built
    # `python ...\Scripts\clawmetry`, a file that does not exist.
    import os as _os
    if _os.name == "nt":
        stem = str(exe)[:-4]
        monkeypatch.setattr(_sys, "argv", [stem, "--port", "8900"])
        assert uc._respawn_cmdline() == [str(exe), "--port", "8900"], \
            "extensionless console-script argv0 must relaunch via the .exe"


def test_update_lock_serializes_concurrent_updaters(monkeypatch, tmp_path):
    """Daemon + dashboard both run the fast loop now; only one may pip at a
    time in a shared environment."""
    uc = _uc()
    lock = tmp_path / "update.lock"
    monkeypatch.setattr(uc, "_UPDATE_LOCK_PATH", str(lock))
    assert uc._acquire_update_lock() is True
    assert uc._acquire_update_lock() is False, "second acquire must skip"
    uc._release_update_lock()
    assert uc._acquire_update_lock() is True, "released lock must reacquire"
    # Stale lock (crashed updater) is broken rather than wedging the fleet.
    uc._release_update_lock()
    lock.write_text("999 0")
    old = time.time() - uc._UPDATE_LOCK_STALE_SECS - 60
    os.utime(lock, (old, old))
    assert uc._acquire_update_lock() is True, "stale lock must be broken"
    uc._release_update_lock()


def test_dashboard_fast_loop_gating(monkeypatch):
    """The dashboard polls on the fast cadence iff auto-update is on."""
    uc = _uc()
    monkeypatch.delenv("CLAWMETRY_AUTO_UPDATE", raising=False)
    # These tests simulate a USER machine; GitHub Actions exports CI=true,
    # which now implicitly disables auto-update (ephemeral runners must
    # never swap themselves for a newer wheel mid-job).
    monkeypatch.delenv("CI", raising=False)
    assert uc._process_role == "dashboard"
    monkeypatch.setattr(uc, "_get_update_check_config", lambda: {"auto_update": True})
    assert uc._fast_loop_active() is True, \
        "default-on dashboard must poll on the install cadence"
    monkeypatch.setattr(uc, "_get_update_check_config", lambda: {"auto_update": False})
    assert uc._fast_loop_active() is False, "opted-out dashboard keeps the banner cadence"
    monkeypatch.setattr(uc, "_get_update_check_config", lambda: {"auto_update": True})
    monkeypatch.setenv("CLAWMETRY_AUTO_UPDATE", "0")
    assert uc._fast_loop_active() is False, "kill switch wins"
    uc._process_role = "daemon"
    assert uc._fast_loop_active() is True, "daemon always polls fast"


def test_unsupervised_daemon_execs_in_place(monkeypatch):
    """A daemon with no launchd/systemd supervisor installs the new wheel and
    must NOT exit (nothing would respawn it → ingest stops); it re-execs the
    process image in place instead (POSIX plan)."""
    uc = _uc()
    monkeypatch.delenv("CLAWMETRY_AUTO_UPDATE", raising=False)
    # These tests simulate a USER machine; GitHub Actions exports CI=true,
    # which now implicitly disables auto-update (ephemeral runners must
    # never swap themselves for a newer wheel mid-job).
    monkeypatch.delenv("CI", raising=False)
    uc._process_role = "daemon"
    monkeypatch.setattr(uc, "_daemon_supervised", lambda: False)
    monkeypatch.setattr(uc, "_restart_plan", lambda r, p, s: "exec")
    scheduled = []
    monkeypatch.setattr(uc, "_schedule_exec_restart", lambda: scheduled.append("exec"))
    monkeypatch.setattr(uc, "_get_update_check_config", lambda: {"auto_update": True})
    calls, restarts = [], []
    _mock_self_update(monkeypatch, calls, restarts=restarts)
    uc._maybe_auto_update("0.12.1", "0.12.2")
    assert calls == ["auto"]
    assert restarts == [False], "unsupervised daemon must not exit-to-restart"
    assert scheduled == ["exec"], "unsupervised daemon must re-exec onto the new wheel"


def test_supervised_daemon_restarts(monkeypatch):
    uc = _uc()
    _as_daemon(uc, monkeypatch)
    monkeypatch.setattr(uc, "_restart_plan", lambda r, p, s: "exit")
    monkeypatch.setattr(uc, "_get_update_check_config", lambda: {"auto_update": True})
    calls, restarts = [], []
    _mock_self_update(monkeypatch, calls, restarts=restarts)
    uc._maybe_auto_update("0.12.1", "0.12.2")
    assert calls == ["auto"]
    assert restarts == [True], "supervised daemon restarts to apply the wheel"


def test_windows_hands_off_to_out_of_process_helper(monkeypatch):
    """Windows must NOT run pip in-process: while any process runs
    Scripts/clawmetry.exe, pip's overwrite AND the pre-rename both fail with
    WinError 32 (measured live 2026-07-28), so every in-process attempt died
    into a silent 30-minute backoff. The respawn plan stashes the target and
    hands everything to clawmetry.update_respawn, which installs AFTER this
    process exits."""
    uc = _uc()
    monkeypatch.delenv("CLAWMETRY_AUTO_UPDATE", raising=False)
    # These tests simulate a USER machine; GitHub Actions exports CI=true,
    # which now implicitly disables auto-update (ephemeral runners must
    # never swap themselves for a newer wheel mid-job).
    monkeypatch.delenv("CI", raising=False)
    uc._process_role = "daemon"
    monkeypatch.setattr(uc, "_daemon_supervised", lambda: True)
    monkeypatch.setattr(uc, "_restart_plan", lambda r, p, s: "respawn")
    scheduled = []
    monkeypatch.setattr(uc, "_schedule_windows_respawn", lambda: scheduled.append("respawn"))
    monkeypatch.setattr(uc, "_get_update_check_config", lambda: {"auto_update": True})
    monkeypatch.setattr(uc, "_record_update_attempt", lambda *a, **k: None)
    calls, restarts = [], []
    _mock_self_update(monkeypatch, calls, restarts=restarts)
    uc._maybe_auto_update("0.12.1", "0.12.2")
    assert calls == [], "Windows must never pip in-process (WinError 32)"
    assert scheduled == ["respawn"], "the out-of-process helper must be armed"
    assert uc._pending_update_target.get("version") == "0.12.2", \
        "the helper's install target must be stashed before handoff"


def test_update_respawn_helper_waits_pips_and_relaunches(monkeypatch, tmp_path):
    """The helper's contract: wait for the parent, pip the target, relaunch
    the exact command line."""
    from clawmetry import update_respawn as ur

    events = []
    monkeypatch.setattr(
        ur, "_wait_for_pid_exit",
        lambda pid, timeout_secs=90.0: events.append(("wait", pid)) or True,
    )

    class _Proc:
        returncode = 0

    monkeypatch.setattr(ur.subprocess, "run",
                        lambda cmd, **k: events.append(("pip", cmd)) or _Proc())
    monkeypatch.setattr(ur.subprocess, "Popen",
                        lambda cmd, **k: events.append(("relaunch", cmd)))
    log = tmp_path / "restart.log"
    rc = ur.main(["1234", "0.12.99", str(log), "clawmetry.exe", "--port", "8900"])
    assert rc == 0
    assert [e[0] for e in events] == ["wait", "pip", "relaunch"]
    pip_cmd = [e for e in events if e[0] == "pip"][0][1]
    assert "clawmetry==0.12.99" in pip_cmd
    assert [e for e in events if e[0] == "relaunch"][0][1] == \
        ["clawmetry.exe", "--port", "8900"]


def test_update_respawn_helper_relaunches_even_on_pip_failure(monkeypatch, tmp_path):
    """A failed install must still bring the service back on the old wheel;
    a machine left with nothing running is worse than a stale one."""
    from clawmetry import update_respawn as ur

    monkeypatch.setattr(ur, "_wait_for_pid_exit", lambda pid, timeout_secs=90.0: True)
    monkeypatch.setattr(ur.time, "sleep", lambda s: None)

    class _Fail:
        returncode = 1

    relaunched = []
    monkeypatch.setattr(ur.subprocess, "run", lambda cmd, **k: _Fail())
    monkeypatch.setattr(ur.subprocess, "Popen", lambda cmd, **k: relaunched.append(cmd))
    rc = ur.main(["1234", "0.12.99", str(tmp_path / "r.log"), "clawmetry.exe"])
    assert rc == 1
    assert relaunched, "failed install must still relaunch the service"


def test_entitled_plan_enables_auto_update(monkeypatch):
    import clawmetry.sync as S
    import routes.update_check as uc
    state = {"auto_update": False}
    monkeypatch.setattr(uc, "_get_update_check_config", lambda: dict(state))
    monkeypatch.setattr(uc, "_set_update_check_config", lambda upd: state.update(upd))
    monkeypatch.delenv("CLAWMETRY_AUTO_UPDATE", raising=False)
    # These tests simulate a USER machine; GitHub Actions exports CI=true,
    # which now implicitly disables auto-update (ephemeral runners must
    # never swap themselves for a newer wheel mid-job).
    monkeypatch.delenv("CI", raising=False)
    # free / inactive → unchanged
    S._sync_auto_update_with_plan("cloud_free"); assert state["auto_update"] is False
    S._sync_auto_update_with_plan(None);         assert state["auto_update"] is False
    # entitled → enabled
    S._sync_auto_update_with_plan("trial");      assert state["auto_update"] is True
    S._sync_auto_update_with_plan("cloud_pro");  assert state["auto_update"] is True


def test_entitled_plan_respects_optout_and_never_disables(monkeypatch):
    import clawmetry.sync as S
    import routes.update_check as uc
    state = {"auto_update": False}
    monkeypatch.setattr(uc, "_get_update_check_config", lambda: dict(state))
    monkeypatch.setattr(uc, "_set_update_check_config", lambda upd: state.update(upd))
    monkeypatch.setenv("CLAWMETRY_AUTO_UPDATE", "0")
    S._sync_auto_update_with_plan("cloud_pro");  assert state["auto_update"] is False  # opt-out
    # never auto-DISABLES a user's manual choice on downgrade
    monkeypatch.delenv("CLAWMETRY_AUTO_UPDATE", raising=False)
    # These tests simulate a USER machine; GitHub Actions exports CI=true,
    # which now implicitly disables auto-update (ephemeral runners must
    # never swap themselves for a newer wheel mid-job).
    monkeypatch.delenv("CI", raising=False)
    state["auto_update"] = True
    S._sync_auto_update_with_plan("cloud_free"); assert state["auto_update"] is True


def test_entitled_plan_respects_stored_optout(monkeypatch):
    """Regression for #5955: a human's explicit POST opt-out
    (``auto_update_user_set``, set by ``api_update_check_config_post``) must
    survive the entitled-plan heartbeat, the same guard
    ``_heal_stale_auto_update_flag`` already applies to its own re-enable.
    Before the fix, ``_sync_auto_update_with_plan`` checked only
    ``cfg.get("auto_update")`` and re-flipped it to True on every heartbeat
    for ANY entitled tier -- so a stored opt-out was overwritten within one
    cloud heartbeat of being set, with no env kill switch in play."""
    import clawmetry.sync as S
    import routes.update_check as uc
    state = {"auto_update": False, "auto_update_user_set": True}
    monkeypatch.setattr(uc, "_get_update_check_config", lambda: dict(state))
    monkeypatch.setattr(uc, "_set_update_check_config", lambda upd: state.update(upd))
    monkeypatch.delenv("CLAWMETRY_AUTO_UPDATE", raising=False)
    # These tests simulate a USER machine; GitHub Actions exports CI=true,
    # which now implicitly disables auto-update (ephemeral runners must
    # never swap themselves for a newer wheel mid-job).
    monkeypatch.delenv("CI", raising=False)
    S._sync_auto_update_with_plan("pro", allow_provision=False)
    assert state["auto_update"] is False, \
        "a stored user opt-out must survive the entitled-plan heartbeat"
    S._sync_auto_update_with_plan("cloud_pro", allow_provision=False)
    assert state["auto_update"] is False, \
        "the opt-out must survive repeated heartbeats, not just the first"


def test_update_respawn_relaunch_env_forces_utf8(monkeypatch, tmp_path):
    """The relaunched process writes stdout to the log FILE, so without
    PYTHONIOENCODING the Windows locale codec (cp1252) kills the startup
    banner with UnicodeEncodeError right after a perfect install (live-hit
    on the 0.12.579 unattended run)."""
    from clawmetry import update_respawn as ur

    monkeypatch.setattr(ur, "_wait_for_pid_exit", lambda pid, timeout_secs=90.0: True)

    class _Proc:
        returncode = 0

    captured = {}
    monkeypatch.setattr(ur.subprocess, "run", lambda cmd, **k: _Proc())
    monkeypatch.setattr(ur.subprocess, "Popen",
                        lambda cmd, **k: captured.update(k))
    rc = ur.main(["1234", "0.12.99", str(tmp_path / "r.log"), "clawmetry.exe"])
    assert rc == 0
    env = captured.get("env") or {}
    assert env.get("PYTHONIOENCODING") == "utf-8"
    assert env.get("PYTHONUTF8") == "1"


def test_windows_handoff_keeps_update_lock(monkeypatch, tmp_path):
    """The lock must ride THROUGH the handoff: releasing it before the helper
    runs let sibling helpers pip concurrently and brick site-packages
    metadata (live-hit on the 0.12.580 run)."""
    uc = _uc()
    monkeypatch.delenv("CLAWMETRY_AUTO_UPDATE", raising=False)
    # These tests simulate a USER machine; GitHub Actions exports CI=true,
    # which now implicitly disables auto-update (ephemeral runners must
    # never swap themselves for a newer wheel mid-job).
    monkeypatch.delenv("CI", raising=False)
    uc._process_role = "daemon"
    monkeypatch.setattr(uc, "_daemon_supervised", lambda: True)
    monkeypatch.setattr(uc, "_restart_plan", lambda r, p, s: "respawn")
    monkeypatch.setattr(uc, "_schedule_windows_respawn", lambda *a, **k: None)
    monkeypatch.setattr(uc, "_get_update_check_config", lambda: {"auto_update": True})
    monkeypatch.setattr(uc, "_record_update_attempt", lambda *a, **k: None)
    monkeypatch.setattr(uc, "_UPDATE_LOCK_PATH", str(tmp_path / "u.lock"))
    released = []
    monkeypatch.setattr(uc, "_release_update_lock", lambda: released.append(1))
    calls = []
    _mock_self_update(monkeypatch, calls)
    uc._maybe_auto_update("0.12.1", "0.12.2")
    assert released == [], "handoff must NOT release the lock; the helper does"
    import os as _os
    assert _os.path.exists(str(tmp_path / "u.lock")), "lock file must persist through handoff"


def test_update_respawn_helper_releases_lock(monkeypatch, tmp_path):
    """The helper deletes the inherited cross-process lock when pip finishes,
    success or failure."""
    from clawmetry import update_respawn as ur

    lockdir = tmp_path / ".clawmetry"
    lockdir.mkdir()
    lock = lockdir / "update-in-progress.lock"
    lock.write_text("held")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(ur, "_wait_for_pid_exit", lambda pid, timeout_secs=90.0: True)
    monkeypatch.setattr(ur.time, "sleep", lambda s: None)

    class _Fail:
        returncode = 1

    monkeypatch.setattr(ur.subprocess, "run", lambda cmd, **k: _Fail())
    monkeypatch.setattr(ur.subprocess, "Popen", lambda cmd, **k: None)
    ur.main(["1234", "0.12.99", str(tmp_path / "r.log"), "x.exe"])
    assert not lock.exists(), "helper must release the lock even on pip failure"


def test_update_respawn_wait_windows_declares_prototypes_and_handles_errors(monkeypatch):
    """Win64 _wait_for_pid_exit must declare 64-bit HANDLE prototypes on
    WinDLL(..., use_last_error=True), treat ERROR_ACCESS_DENIED as still alive,
    clamp negative/non-finite timeouts, and never fall back to os.kill(pid, 0)."""
    import ctypes
    from ctypes import wintypes
    from clawmetry import update_respawn as ur

    BIG_HANDLE = 0x00000001_00000042
    state = {"handle": BIG_HANDLE, "last_error": 0, "wait_rc": 0, "raise_open": False}
    seen = {"timeouts": [], "closed": [], "dlls": [], "kills": []}

    class _Fn:
        def __init__(self, impl):
            self._impl = impl
            self.argtypes = None
            self.restype = None

        def __call__(self, *args):
            return self._impl(*args)

    class _FakeKernel32:
        def __init__(self, name, use_last_error=False):
            seen["dlls"].append((name, use_last_error))
            self.OpenProcess = _Fn(self._open)
            self.WaitForSingleObject = _Fn(self._wait)
            self.CloseHandle = _Fn(self._close)

        def _open(self, access, inherit, pid):
            assert access == 0x00100000
            assert inherit is False
            if state["raise_open"]:
                raise OSError("kernel32 failure")
            return state["handle"]

        def _wait(self, handle, timeout_ms):
            assert handle == BIG_HANDLE
            seen["timeouts"].append(timeout_ms)
            return state["wait_rc"]

        def _close(self, handle):
            seen["closed"].append(handle)
            return 1

    created = []

    def _make_dll(name, use_last_error=False):
        dll = _FakeKernel32(name, use_last_error=use_last_error)
        created.append(dll)
        return dll

    monkeypatch.setattr(ur, "_IS_WINDOWS", True, raising=False)
    monkeypatch.setattr(ctypes, "WinDLL", _make_dll, raising=False)
    monkeypatch.setattr(
        ctypes, "get_last_error", lambda: state["last_error"], raising=False
    )
    monkeypatch.setattr(
        ur.os, "kill", lambda pid, sig: seen["kills"].append((pid, sig))
    )

    # Normal wait: 64-bit handle preserved, prototypes declared, WAIT_OBJECT_0 -> True.
    assert ur._wait_for_pid_exit(4242, timeout_secs=5.0) is True
    assert seen["dlls"][-1] == ("kernel32", True)
    assert created[-1].OpenProcess.restype is wintypes.HANDLE
    assert created[-1].WaitForSingleObject.argtypes == [
        wintypes.HANDLE,
        wintypes.DWORD,
    ]
    assert created[-1].CloseHandle.argtypes == [wintypes.HANDLE]
    assert seen["timeouts"][-1] == 5000
    assert seen["closed"][-1] == BIG_HANDLE

    # Negative and non-finite timeouts clamp to 0 ms (never underflow to INFINITE).
    assert ur._wait_for_pid_exit(4242, timeout_secs=-10.0) is True
    assert seen["timeouts"][-1] == 0
    assert ur._wait_for_pid_exit(4242, timeout_secs=float("inf")) is True
    assert seen["timeouts"][-1] == 0
    assert ur._wait_for_pid_exit(4242, timeout_secs=float("nan")) is True
    assert seen["timeouts"][-1] == 0

    # OpenProcess returning 0 with ERROR_ACCESS_DENIED (5) means still alive -> False.
    state["handle"] = 0
    state["last_error"] = 5
    assert ur._wait_for_pid_exit(4242, timeout_secs=1.0) is False

    # OpenProcess returning 0 with ERROR_INVALID_PARAMETER (87) means gone -> True.
    state["last_error"] = 87
    assert ur._wait_for_pid_exit(4242, timeout_secs=1.0) is True

    # Unexpected Win32 error must return False without falling back to os.kill(pid, 0).
    state["raise_open"] = True
    assert ur._wait_for_pid_exit(4242, timeout_secs=0.0) is False
    assert seen["kills"] == []


def test_update_respawn_wait_posix_permission_error_and_invalid_pids(monkeypatch, tmp_path):
    """POSIX PermissionError (EPERM) means the process is still alive (False on
    timeout), while ProcessLookupError (ESRCH) means gone (True). Non-positive
    and bool PIDs are rejected."""
    from clawmetry import update_respawn as ur

    monkeypatch.setattr(ur, "_IS_WINDOWS", False, raising=False)
    monkeypatch.setattr(ur.time, "sleep", lambda s: None)

    def _eperm(pid, sig):
        raise PermissionError("owned by another user")

    monkeypatch.setattr(ur.os, "kill", _eperm)
    assert ur._wait_for_pid_exit(4242, timeout_secs=0.01) is False
    assert ur._wait_for_pid_exit(4242, timeout_secs=0.0) is False

    def _esrch(pid, sig):
        raise ProcessLookupError("gone")

    monkeypatch.setattr(ur.os, "kill", _esrch)
    assert ur._wait_for_pid_exit(4242, timeout_secs=0.0) is True

    assert ur._wait_for_pid_exit(0, timeout_secs=0.0) is False
    assert ur._wait_for_pid_exit(-1, timeout_secs=0.0) is False
    assert ur._wait_for_pid_exit(True, timeout_secs=0.0) is False
    assert ur.main(["0", "0.12.99", str(tmp_path / "r.log"), "x.exe"]) == 2
    assert ur.main(["-5", "0.12.99", str(tmp_path / "r.log"), "x.exe"]) == 2


# ── CI runners never self-update ─────────────────────────────────────────────
# The visual-diff harness death (2026-07-29, #4181/#4182): whenever a
# [RELEASE] had just published, the PR-branch dashboard saw the newer wheel
# ~60s after boot, pip-updated, and exec-restarted mid-screenshot-sweep.
# An ephemeral CI runner must render the code it was started with.


def test_ci_env_implicitly_disables_auto_update(monkeypatch):
    uc = _uc()
    monkeypatch.delenv("CLAWMETRY_AUTO_UPDATE", raising=False)
    monkeypatch.setenv("CI", "true")
    assert uc._env_auto_update_disabled() is True


def test_explicit_opt_in_beats_ci_env(monkeypatch):
    uc = _uc()
    monkeypatch.setenv("CI", "true")
    monkeypatch.setenv("CLAWMETRY_AUTO_UPDATE", "1")
    assert uc._env_auto_update_disabled() is False


def test_user_machine_stays_enabled_without_ci(monkeypatch):
    uc = _uc()
    monkeypatch.delenv("CLAWMETRY_AUTO_UPDATE", raising=False)
    monkeypatch.delenv("CI", raising=False)
    assert uc._env_auto_update_disabled() is False


def test_kill_switch_still_wins_everywhere(monkeypatch):
    uc = _uc()
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setenv("CLAWMETRY_AUTO_UPDATE", "0")
    assert uc._env_auto_update_disabled() is True
