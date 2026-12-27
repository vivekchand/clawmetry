"""clawmetry/daemon_registration.py — the shared "make the sync daemon
survive a reboot/logoff/crash" helper, and the two call sites that regressed
without it: cli.py's Windows branch of _start_daemon, and
routes/update_check.py's _daemon_supervised probe.

Windows previously had NO persistent-service equivalent of launchd
KeepAlive / systemd Restart=always -- _start_daemon fell through to a bare
detached subprocess with zero reboot/crash/logoff recovery, so a Windows
node silently stopped auto-updating (and ingesting) after any restart until
a human manually relaunched `clawmetry`. These tests pin the Task Scheduler
registration this fix adds, and its wiring into supervision detection.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import clawmetry.daemon_registration as dreg


class _Res:
    def __init__(self, rc=0, stdout=""):
        self.returncode = rc
        self.stdout = stdout


def test_register_windows_task_invokes_schtasks_with_restart_on_failure(monkeypatch):
    calls = []

    def _run(cmd, *a, **k):
        calls.append(cmd)
        return _Res(0)

    monkeypatch.setattr("subprocess.run", _run)
    written = {}

    def _fake_tempfile(mode, suffix, delete, encoding):
        import io

        class _FH:
            name = "/tmp/fake-task.xml"

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def write(self, content):
                written["xml"] = content

        return _FH()

    monkeypatch.setattr("tempfile.NamedTemporaryFile", _fake_tempfile)
    monkeypatch.setattr(os, "remove", lambda p: None)

    ok = dreg.register_windows_task({})
    assert ok is True

    create_calls = [c for c in calls if "/create" in c]
    assert len(create_calls) == 1
    create_cmd = create_calls[0]
    assert "schtasks" in create_cmd[0]
    assert dreg.WINDOWS_TASK_NAME in create_cmd
    assert "/f" in create_cmd  # overwrite an existing registration idempotently

    # The task definition itself must restart on failure and run at logon,
    # matching launchd KeepAlive / systemd Restart=always semantics.
    assert "<RestartOnFailure>" in written["xml"]
    assert "<LogonTrigger>" in written["xml"]
    assert "-m clawmetry.sync" in written["xml"]

    # A successful /create must also /run the task immediately so THIS
    # session gets the daemon too, not just the next logon.
    run_calls = [c for c in calls if "/run" in c]
    assert len(run_calls) == 1


def test_register_windows_task_returns_false_on_schtasks_failure(monkeypatch):
    # tempfile creation raising is the simplest way to force the "something
    # went wrong" branch -> the function must fail closed (return False),
    # never raise, so callers can fall back safely.
    def _boom(**k):
        raise OSError("no temp dir")
    monkeypatch.setattr("tempfile.NamedTemporaryFile", _boom)
    assert dreg.register_windows_task({}) is False


def test_windows_task_registered_reflects_schtasks_query(monkeypatch):
    monkeypatch.setattr("subprocess.run", lambda cmd, *a, **k: _Res(0))
    assert dreg.windows_task_registered() is True

    monkeypatch.setattr("subprocess.run", lambda cmd, *a, **k: _Res(1))
    assert dreg.windows_task_registered() is False

    def _boom(*a, **k):
        raise FileNotFoundError("schtasks not on PATH")
    monkeypatch.setattr("subprocess.run", _boom)
    assert dreg.windows_task_registered() is False


def test_register_systemd_bounds_every_subprocess_call(monkeypatch, tmp_path):
    """2026-08-06 CI regression: these calls had no timeout, and this whole
    function runs synchronously inside the onboarding-complete HTTP handler.
    A runner with no user systemd/dbus session can make `systemctl --user
    enable --now` hang instead of failing fast -- visible live as the
    dashboard stuck forever on "Initializing ClawMetry" for mobile E2E
    screenshots. Every systemctl call here must be bounded."""
    monkeypatch.setattr(dreg, "_is_root", lambda: False)
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/systemctl")
    calls = []

    def _run(cmd, *a, **k):
        calls.append((cmd, k))
        return _Res(0, "active")

    monkeypatch.setattr("subprocess.run", _run)
    monkeypatch.setattr("time.sleep", lambda s: None)

    assert dreg.register_systemd({}) is True
    assert len(calls) == 3, "daemon-reload, enable --now, is-active"
    for cmd, kwargs in calls:
        assert kwargs.get("timeout") is not None, f"no timeout on {cmd}"


def test_register_systemd_root_unit_pins_invoking_home(monkeypatch, tmp_path):
    """Same regression as cli._register_systemd (found live 2026-12-27):
    the root SYSTEM unit ran as User=root with no HOME pin, so the daemon
    used /root/.clawmetry and never saw the account config written under
    the invoking home. The unit must pin HOME to the registering home."""
    written = {}
    monkeypatch.setattr(dreg, "_is_root", lambda: True)
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/systemctl")
    monkeypatch.setattr(
        "pathlib.Path.write_text",
        lambda self, text, *a, **k: written.__setitem__("unit", text))
    monkeypatch.setattr("subprocess.run", lambda cmd, *a, **k: _Res(0, "active"))
    monkeypatch.setattr("time.sleep", lambda s: None)

    assert dreg.register_systemd({}) is True
    assert "User=root" in written["unit"]
    assert f"Environment=HOME={tmp_path}" in written["unit"]


def test_register_launchd_bounds_every_subprocess_call(monkeypatch, tmp_path):
    monkeypatch.setattr("platform.system", lambda: "Darwin")
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    calls = []

    def _run(cmd, *a, **k):
        calls.append((cmd, k))
        return _Res(1)  # force the fallback `launchctl load` branch too

    monkeypatch.setattr("subprocess.run", _run)
    monkeypatch.setattr(os, "getuid", lambda: 501, raising=False)
    monkeypatch.setattr(dreg, "_is_sync_running", lambda: False)

    assert dreg.register_launchd({}) is False

    assert len(calls) == 2, "bootstrap + the load -w fallback"
    for cmd, kwargs in calls:
        assert kwargs.get("timeout") is not None, f"no timeout on {cmd}"


def test_ensure_persistent_daemon_dispatches_by_platform(monkeypatch):
    monkeypatch.setattr("clawmetry.sync.ensure_local_config", lambda: None, raising=False)

    monkeypatch.setattr("platform.system", lambda: "Darwin")
    calls = []
    monkeypatch.setattr(dreg, "register_launchd", lambda cfg: calls.append("launchd") or True)
    assert dreg.ensure_persistent_daemon({}) is True
    assert calls == ["launchd"]

    calls.clear()
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr(dreg, "register_systemd", lambda cfg: calls.append("systemd") or True)
    assert dreg.ensure_persistent_daemon({}) is True
    assert calls == ["systemd"]

    calls.clear()
    monkeypatch.setattr("platform.system", lambda: "Windows")
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(dreg, "register_windows_task", lambda cfg: calls.append("winreg") or True)
    assert dreg.ensure_persistent_daemon({}) is True
    assert calls == ["winreg"]


def test_ensure_persistent_daemon_falls_back_to_background_subprocess(monkeypatch):
    monkeypatch.setattr("clawmetry.sync.ensure_local_config", lambda: None, raising=False)
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr(dreg, "register_systemd", lambda cfg: False)
    calls = []
    monkeypatch.setattr(dreg, "start_background_subprocess", lambda: calls.append(1) or True)
    assert dreg.ensure_persistent_daemon({}) is True
    assert calls == [1]


def test_ensure_persistent_daemon_never_raises_on_bad_config(monkeypatch):
    monkeypatch.setattr("clawmetry.sync.ensure_local_config",
                         lambda: (_ for _ in ()).throw(RuntimeError("boom")),
                         raising=False)
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr(dreg, "register_systemd", lambda cfg: True)
    assert dreg.ensure_persistent_daemon(None) is True


# ── Wiring: cli.py _start_daemon's Windows branch ──────────────────────────

def test_start_daemon_windows_branch_uses_task_scheduler(monkeypatch):
    import clawmetry.cli as cli

    monkeypatch.setattr("platform.system", lambda: "Windows")
    monkeypatch.setattr(cli.os, "name", "nt")
    calls = []
    monkeypatch.setattr("clawmetry.daemon_registration.register_windows_task",
                         lambda cfg: calls.append(cfg) or True)
    fallback_calls = []
    monkeypatch.setattr(cli, "_start_subprocess", lambda: fallback_calls.append(1))

    args = type("Args", (), {"foreground": False})()
    cli._start_daemon({"node_id": "n1"}, args)

    assert calls == [{"node_id": "n1"}]
    assert fallback_calls == [], "Task Scheduler succeeded, must not fall back"


def test_start_daemon_windows_branch_falls_back_when_schtasks_unavailable(monkeypatch):
    import clawmetry.cli as cli

    monkeypatch.setattr("platform.system", lambda: "Windows")
    monkeypatch.setattr(cli.os, "name", "nt")
    monkeypatch.setattr("clawmetry.daemon_registration.register_windows_task",
                         lambda cfg: False)
    fallback_calls = []
    monkeypatch.setattr(cli, "_start_subprocess", lambda: fallback_calls.append(1))

    args = type("Args", (), {"foreground": False})()
    cli._start_daemon({"node_id": "n1"}, args)

    assert fallback_calls == [1], "schtasks failed, must fall back to unsupervised subprocess"


# ── Wiring: routes/update_check.py's _daemon_supervised Windows detection ──

def test_daemon_supervised_detects_windows_task(monkeypatch):
    import routes.update_check as uc

    monkeypatch.setattr(uc.sys, "platform", "win32")
    monkeypatch.setattr(uc.os, "name", "nt")
    monkeypatch.setattr("clawmetry.daemon_registration.windows_task_registered",
                         lambda: True)
    assert uc._daemon_supervised() is True

    monkeypatch.setattr("clawmetry.daemon_registration.windows_task_registered",
                         lambda: False)
    assert uc._daemon_supervised() is False


def test_register_windows_task_emits_valid_schema_principals_and_escapes_command(
    monkeypatch,
):
    """Windows Task Scheduler 1.2 rejects a bare <Principal> directly under <Task>
    with 'The task XML is malformed. (1,2):Task:Principal'. It must be wrapped
    in <Principals><Principal id="Author"> linked via <Actions Context="Author">,
    and <Command> must XML-escape interpreter paths containing '&'."""
    import xml.etree.ElementTree as ET

    ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    python_path = r"C:\Users\R&D Team\venv\Scripts\python.exe"
    written = {}

    class _FH:
        name = "/tmp/fake-task-schema.xml"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def write(self, content):
            written["xml"] = content

    monkeypatch.setattr(dreg.sys, "executable", python_path)
    monkeypatch.setattr("tempfile.NamedTemporaryFile", lambda **k: _FH())
    monkeypatch.setattr("subprocess.run", lambda cmd, *a, **k: _Res(0))
    monkeypatch.setattr(os, "remove", lambda p: None)

    assert dreg.register_windows_task({}) is True
    raw_xml = written["xml"]
    assert "R&amp;D Team" in raw_xml

    root = ET.fromstring(raw_xml.split("?>", 1)[1])
    assert root.find("t:Principal", ns) is None, "bare <Principal> is invalid Task 1.2 XML"
    principal = root.find("t:Principals/t:Principal", ns)
    assert principal is not None
    assert principal.attrib.get("id") == "Author"
    assert principal.findtext("t:LogonType", namespaces=ns) == "InteractiveToken"
    assert principal.findtext("t:RunLevel", namespaces=ns) == "LeastPrivilege"

    actions = root.find("t:Actions", ns)
    assert actions is not None
    assert actions.attrib.get("Context") == "Author"
    assert actions.findtext("t:Exec/t:Command", namespaces=ns) == python_path
    assert actions.findtext("t:Exec/t:Arguments", namespaces=ns) == "-m clawmetry.sync"


def test_register_launchd_escapes_xml_paths_and_reports_launchctl_failure(
    monkeypatch, tmp_path
):
    """register_launchd must XML-escape interpreter/log paths into valid plist
    XML and return False when both launchctl bootstrap and load fail and no
    daemon is running."""
    import plistlib

    py_path = "/Users/R&D/venv/bin/python"
    log_path = "/Users/R&D/.clawmetry/sync.log"
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    monkeypatch.setattr(dreg.sys, "executable", py_path)
    monkeypatch.setattr(dreg, "_log_file_path", lambda: log_path)
    monkeypatch.setattr(os, "getuid", lambda: 501, raising=False)
    monkeypatch.setattr(dreg, "_is_sync_running", lambda: False)
    monkeypatch.setattr("subprocess.run", lambda cmd, *a, **k: _Res(1))

    assert dreg.register_launchd({}) is False

    plist_file = tmp_path / "Library" / "LaunchAgents" / "com.clawmetry.sync.plist"
    parsed = plistlib.loads(plist_file.read_bytes())
    assert parsed["ProgramArguments"] == [py_path, "-m", "clawmetry.sync"]
    assert parsed["StandardOutPath"] == log_path
    assert parsed["StandardErrorPath"] == log_path

    # Succeeds when launchctl bootstrap succeeds or fallback load succeeds.
    monkeypatch.setattr("subprocess.run", lambda cmd, *a, **k: _Res(0))
    assert dreg.register_launchd({}) is True

    monkeypatch.setattr(
        "subprocess.run",
        lambda cmd, *a, **k: _Res(0 if "load" in cmd else 1),
    )
    assert dreg.register_launchd({}) is True


def test_register_systemd_quotes_python_path_with_spaces(monkeypatch, tmp_path):
    """systemd splits unquoted ExecStart on whitespace; paths with spaces must
    be quoted while ordinary paths stay unquoted."""
    monkeypatch.setattr(dreg, "_is_root", lambda: False)
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/systemctl")
    monkeypatch.setattr("subprocess.run", lambda cmd, *a, **k: _Res(0, "active"))
    monkeypatch.setattr("time.sleep", lambda s: None)

    spaced = "/home/alice/my dir/.venv/bin/python"
    monkeypatch.setattr(dreg.sys, "executable", spaced)
    assert dreg.register_systemd({}) is True
    unit_file = tmp_path / ".config" / "systemd" / "user" / "clawmetry-sync.service"
    assert f'ExecStart="{spaced}" -m clawmetry.sync' in unit_file.read_text()

    plain = "/usr/bin/python3"
    monkeypatch.setattr(dreg.sys, "executable", plain)
    assert dreg.register_systemd({}) is True
    assert f"ExecStart={plain} -m clawmetry.sync" in unit_file.read_text()


def test_start_background_subprocess_skips_setsid_on_windows(monkeypatch, tmp_path):
    """Windows hosts with Git Bash / MSYS2 setsid.exe on PATH must not wrap
    the detached sync daemon in POSIX setsid."""
    import subprocess as _sp

    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    monkeypatch.setattr(dreg, "os", type("_WinOS", (), {"name": "nt"})())
    monkeypatch.setattr("shutil.which", lambda name: r"C:\Git\usr\bin\setsid.exe")
    monkeypatch.setattr(_sp, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(_sp, "CREATE_NEW_PROCESS_GROUP", 0x00000200, raising=False)

    launched = {}

    def _fake_popen(cmd, **kwargs):
        launched["cmd"] = cmd
        launched["kwargs"] = kwargs
        return object()

    monkeypatch.setattr("subprocess.Popen", _fake_popen)
    assert dreg.start_background_subprocess() is True
    assert launched["cmd"][0] == dreg.sys.executable
    assert "setsid" not in launched["cmd"][0].lower()
    assert launched["kwargs"]["creationflags"] == (0x08000000 | 0x00000200)


def test_is_sync_running_corrupt_pid_file_does_not_fall_back_to_pgrep(monkeypatch, tmp_path):
    """A present but empty or corrupt sync.pid must return False directly
    rather than falling through to `pgrep -f` (which false-positives on shells
    or CI commands mentioning both words)."""
    pid_file = tmp_path / "sync.pid"
    monkeypatch.setattr("clawmetry.sync._pid_file", lambda: pid_file)
    pgrep_calls = []

    def _fake_run(cmd, *a, **k):
        pgrep_calls.append(cmd)
        return _Res(0)

    monkeypatch.setattr("subprocess.run", _fake_run)
    for bad in ("", "   \n", "not-a-pid"):
        pid_file.write_text(bad, encoding="utf-8")
        assert dreg._is_sync_running() is False
    assert pgrep_calls == [], "corrupt sync.pid must not fall back to pgrep"

    # Even if PID-file probing itself fails on Windows, never invoke POSIX pgrep.
    monkeypatch.setattr(dreg.os, "name", "nt")
    monkeypatch.setattr("clawmetry.sync._pid_file", lambda: (_ for _ in ()).throw(OSError("io")))
    assert dreg._is_sync_running() is False
    assert pgrep_calls == []


def test_register_windows_task_preserves_success_when_immediate_run_times_out(monkeypatch):
    """If `schtasks /create` succeeds and only the follow-up `/run` times out,
    the Scheduled Task is registered and register_windows_task must still
    return True instead of spawning a duplicate unsupervised subprocess."""
    import subprocess as _sp

    class _FH:
        name = "/tmp/fake-task-run-timeout.xml"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def write(self, content):
            pass

    def _run(cmd, *a, **k):
        if "/run" in cmd:
            raise _sp.TimeoutExpired(cmd, 8)
        return _Res(0)

    monkeypatch.setattr("tempfile.NamedTemporaryFile", lambda **k: _FH())
    monkeypatch.setattr(os, "remove", lambda p: None)
    monkeypatch.setattr("subprocess.run", _run)
    assert dreg.register_windows_task({}) is True


def test_register_systemd_quotes_apostrophe_and_escapes_percent_specifier(monkeypatch, tmp_path):
    """systemd treats single quotes as ExecStart quoting and `%` as unit
    specifiers; paths containing `'` or `%` must be safely quoted/escaped."""
    monkeypatch.setattr(dreg, "_is_root", lambda: False)
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/systemctl")
    monkeypatch.setattr("subprocess.run", lambda cmd, *a, **k: _Res(0, "active"))
    monkeypatch.setattr("time.sleep", lambda s: None)

    tricky = "/home/O'Brien/100%env/bin/python"
    monkeypatch.setattr(dreg.sys, "executable", tricky)
    assert dreg.register_systemd({}) is True
    unit_text = (tmp_path / ".config" / "systemd" / "user" / "clawmetry-sync.service").read_text(encoding="utf-8")
    assert 'ExecStart="/home/O\'Brien/100%%env/bin/python" -m clawmetry.sync' in unit_text


def test_register_launchd_falls_back_to_load_when_bootstrap_times_out(monkeypatch, tmp_path):
    """A timeout on `launchctl bootstrap` must still try the `launchctl load -w`
    fallback before giving up."""
    import subprocess as _sp

    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    monkeypatch.setattr(os, "getuid", lambda: 501, raising=False)
    monkeypatch.setattr(dreg, "_is_sync_running", lambda: False)
    calls = []

    def _run(cmd, *a, **k):
        calls.append(cmd)
        if "bootstrap" in cmd:
            raise _sp.TimeoutExpired(cmd, 8)
        return _Res(0)

    monkeypatch.setattr("subprocess.run", _run)
    assert dreg.register_launchd({}) is True
    assert len(calls) == 2 and "bootstrap" in calls[0] and "load" in calls[1]
