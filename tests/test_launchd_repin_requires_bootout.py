"""A rewritten LaunchAgent plist only takes effect after bootout → bootstrap.

``launchctl bootstrap`` fails when the label is already registered, and the
legacy ``load -w`` fallback fails too *while still exiting 0*. So the old
registration path wrote a corrected plist to disk, failed to load it, and
printed "Running in the background. Your data is syncing to the cloud."
over a daemon launchd was still crash-looping from the stale definition.

That is not hypothetical: on 2026-10-14 a node's pinned interpreter lost the
``clawmetry`` package, the daemon died, and `clawmetry sync --restart` could
not repair it — the dashboard sat on "Step: starting" for ~5h.

``kickstart -k`` is NOT a fix: it restarts the job definition launchd already
holds in memory, so a changed ``ProgramArguments`` is still never re-read.
"""
from __future__ import annotations

import pathlib
import re
import subprocess

import pytest

from clawmetry.cli import _launchd_reload, _register_launchd


class _Recorder:
    """Stands in for subprocess.run, recording the launchctl verbs used."""

    def __init__(self, rc_for):
        self.rc_for = rc_for
        self.verbs: list[str] = []

    def __call__(self, cmd, *a, **kw):
        self.verbs.append(cmd[1])
        return subprocess.CompletedProcess(cmd, self.rc_for(cmd[1]))


def _patch(monkeypatch, rc_for):
    rec = _Recorder(rc_for)
    monkeypatch.setattr("subprocess.run", rec)
    monkeypatch.setattr("time.sleep", lambda *_: None)
    return rec


def test_bootout_runs_before_bootstrap(monkeypatch, tmp_path):
    """The whole point: without the bootout, launchd keeps the old plist."""
    rec = _patch(monkeypatch, lambda verb: 0)
    plist = tmp_path / "com.clawmetry.sync.plist"
    plist.write_text("<plist/>")

    assert _launchd_reload(plist, "com.clawmetry.sync") is True
    assert "bootout" in rec.verbs, rec.verbs
    assert rec.verbs.index("bootout") < rec.verbs.index("bootstrap"), rec.verbs


def test_kickstart_is_not_used_as_the_fallback(monkeypatch, tmp_path):
    """kickstart -k restarts the STALE definition — it can never re-pin."""
    rec = _patch(monkeypatch, lambda verb: 0 if verb == "bootout" else 1)
    plist = tmp_path / "p.plist"
    plist.write_text("<plist/>")

    _launchd_reload(plist, "com.clawmetry.sync")
    assert "kickstart" not in rec.verbs, rec.verbs


def test_load_exiting_zero_is_not_trusted(monkeypatch, tmp_path):
    """`launchctl load -w` prints "Load failed" and still exits 0, so the
    result must be confirmed with a real lookup, not a returncode."""

    def rc_for(verb):
        if verb == "load":
            return 0  # the lie
        if verb == "print":
            return 1  # the truth: not registered
        return 1

    _patch(monkeypatch, rc_for)
    plist = tmp_path / "p.plist"
    plist.write_text("<plist/>")

    assert _launchd_reload(plist, "com.clawmetry.sync") is False


def test_registered_when_lookup_confirms_it(monkeypatch, tmp_path):
    _patch(monkeypatch, lambda verb: 0 if verb in ("load", "print") else 1)
    plist = tmp_path / "p.plist"
    plist.write_text("<plist/>")

    assert _launchd_reload(plist, "com.clawmetry.sync") is True


def test_register_launchd_never_claims_success_when_launchd_refused(
    monkeypatch, tmp_path, capsys
):
    """No "Running in the background" over a daemon that never came up."""
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    monkeypatch.setattr("clawmetry.cli._launchd_reload", lambda *a, **k: False)

    assert _register_launchd({"node_id": "n1"}) is False
    out = capsys.readouterr().out
    assert "Running in the background" not in out, out
    assert "syncing to the cloud" not in out, out
    assert "clawmetry sync --restart" in out, out
    # The reload unloaded the old job before failing to load the new one,
    # so nothing is registered at this moment. The old code could not make
    # things worse because it never unloaded; this one can, so say it.
    assert "registered right now" in out, out


def test_register_launchd_reports_success_when_it_took(
    monkeypatch, tmp_path, capsys
):
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    monkeypatch.setattr("clawmetry.cli._launchd_reload", lambda *a, **k: True)

    assert _register_launchd({"node_id": "n1"}) is True
    assert "Running in the background" in capsys.readouterr().out


def test_plist_is_written_with_the_running_interpreter(monkeypatch, tmp_path):
    """The re-pin itself: the plist must carry sys.executable, which by
    definition can import clawmetry (it is running it)."""
    import sys

    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    monkeypatch.setattr("clawmetry.cli._launchd_reload", lambda *a, **k: True)
    _register_launchd({"node_id": "n1"})

    plist = (tmp_path / "Library" / "LaunchAgents"
             / "com.clawmetry.sync.plist").read_text()
    assert f"<string>{sys.executable}</string>" in plist


def test_cmd_sync_exits_nonzero_when_the_daemon_did_not_start():
    """A failed restart must not exit 0 — scripts and the installer branch
    on it, and `clawmetry status` is the only other signal the user gets."""
    src = pathlib.Path(__file__).resolve().parents[1].joinpath(
        "clawmetry", "cli.py").read_text()
    m = re.search(r"ok = _start_daemon\(config, args\)\s*\n\s*if not ok:\s*\n\s*sys\.exit\(1\)", src)
    assert m, "_cmd_sync must propagate _start_daemon failure"


def test_sandbox_registrar_keeps_its_bootout():
    """The NemoClaw sandbox registrar already did this correctly; make sure
    a future refactor does not drop it there either."""
    src = pathlib.Path(__file__).resolve().parents[1].joinpath(
        "clawmetry", "cli.py").read_text()
    assert src.count('"bootout"') >= 2, "a launchd registrar lost its bootout"


def test_register_launchd_escapes_xml_special_chars_in_paths(
    monkeypatch, tmp_path
):
    """_register_launchd must XML-escape sys.executable and LOG_FILE so paths
    containing '&', '<', or '>' produce valid plist XML."""
    import plistlib

    import clawmetry.cli as cli
    import clawmetry.sync as sync

    py_path = "/Users/R&D/venv/bin/python"
    log_file = tmp_path / "R&D" / "sync.log"
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    monkeypatch.setattr(cli.sys, "executable", py_path)
    monkeypatch.setattr(sync, "LOG_FILE", log_file)
    monkeypatch.setattr(cli, "_launchd_reload", lambda *a, **k: True)

    assert _register_launchd({"node_id": "n1"}) is True
    plist_file = tmp_path / "Library" / "LaunchAgents" / "com.clawmetry.sync.plist"
    parsed = plistlib.loads(plist_file.read_bytes())
    assert parsed["ProgramArguments"] == [py_path, "-m", "clawmetry.sync"]
    assert parsed["StandardOutPath"] == str(log_file)
    assert parsed["StandardErrorPath"] == str(log_file)


def test_ensure_local_dashboard_escapes_xml_special_chars_in_plist(
    monkeypatch, tmp_path
):
    """_ensure_local_dashboard must XML-escape interpreter, HOME, and log paths
    in the generated dashboard LaunchAgent plist."""
    import plistlib

    import clawmetry.cli as cli

    home = tmp_path / "R&D"
    py_path = str(home / "venv" / "bin" / "python")
    calls = {"n": 0}

    def _fake_urlopen(url, timeout=2):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("not listening yet")
        return object()

    monkeypatch.setattr("platform.system", lambda: "Darwin")
    monkeypatch.setattr("pathlib.Path.home", lambda: home)
    monkeypatch.setattr(
        cli.os.path,
        "expanduser",
        lambda p: p.replace("~", str(home), 1) if p.startswith("~") else p,
    )
    monkeypatch.setattr(cli.sys, "executable", py_path)
    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)
    monkeypatch.setattr(cli, "_launchd_reload", lambda *a, **k: True)

    assert cli._ensure_local_dashboard(port=8900, wait_secs=0.5) is True
    plist_file = home / "Library" / "LaunchAgents" / "com.clawmetry.dashboard.plist"
    parsed = plistlib.loads(plist_file.read_bytes())
    assert parsed["ProgramArguments"][0] == py_path
    assert parsed["WorkingDirectory"] == str(home)
    assert parsed["EnvironmentVariables"]["HOME"] == str(home)
    assert parsed["StandardOutPath"] == str(home / ".clawmetry" / "dashboard.log")
    assert parsed["StandardErrorPath"] == str(home / ".clawmetry" / "dashboard.log")


def test_register_nemoclaw_sandbox_daemons_escapes_docker_and_cluster_xml(
    monkeypatch, tmp_path
):
    """_register_nemoclaw_sandbox_daemons already escaped pod names; it must
    also XML-escape docker_path and cluster name in ProgramArguments."""
    import plistlib

    import clawmetry.cli as cli

    docker_bin = "/Users/R&D/bin/docker"
    cluster_name = "openshell-cluster-a&b"

    def _fake_run(cmd, *a, **k):
        if cmd[:2] == ["docker", "ps"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{cluster_name}\n")
        if cmd[:2] == ["docker", "exec"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="sandbox-1\n")
        return subprocess.CompletedProcess(cmd, 0, stdout="")

    monkeypatch.setattr("platform.system", lambda: "Darwin")
    monkeypatch.setattr("shutil.which", lambda name: docker_bin)
    monkeypatch.setattr("subprocess.run", _fake_run)
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    monkeypatch.setattr(cli.os, "getuid", lambda: 501, raising=False)

    cli._register_nemoclaw_sandbox_daemons()
    plist_file = (
        tmp_path / "Library" / "LaunchAgents" / "com.clawmetry.sandbox.sandbox-1.plist"
    )
    parsed = plistlib.loads(plist_file.read_bytes())
    assert parsed["ProgramArguments"][0] == docker_bin
    assert parsed["ProgramArguments"][2] == cluster_name


def test_watchdog_render_plist_escapes_xml_log_and_shell_quotes_paths(tmp_path):
    """watchdog._render_plist must XML-escape StandardOutPath/StandardErrorPath
    and shell-quote APP/CLI/MARKER paths safely without expanding $ or breaking
    on quotes."""
    import plistlib

    from clawmetry.watchdog import _render_plist

    app_path = pathlib.Path('/Applications/Claw&Metry "$HOME".app')
    runtime = tmp_path / 'R&D "$USER"'
    venv_cli = runtime / "venv" / "bin" / "clawmetry"

    xml = _render_plist(
        app_path=app_path,
        runtime_dir=runtime,
        venv_clawmetry=venv_cli,
    )
    parsed = plistlib.loads(xml.encode("utf-8"))
    expected_log = str(runtime / "watchdog.log")
    assert parsed["StandardOutPath"] == expected_log
    assert parsed["StandardErrorPath"] == expected_log

    cmd = parsed["ProgramArguments"][2]
    syntax = subprocess.run(["sh", "-n", "-c", cmd], capture_output=True, text=True)
    assert syntax.returncode == 0, syntax.stderr

    # Verify assignments preserve literal $, &, and double quotes without expansion.
    prefix = cmd.split("if [ ! -e", 1)[0]
    probe = subprocess.run(
        ["sh", "-c", f'{prefix} printf "%s\\n%s\\n%s\\n" "$APP" "$CLI" "$MARKER"'],
        capture_output=True,
        text=True,
        check=True,
    )
    assert probe.stdout.splitlines() == [str(app_path), str(venv_cli), str(runtime)]


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
