"""The sync daemon's singleton lock must never be able to lock the daemon out
forever.

Field failure (2026-09-08, a Pro node): ``~/.clawmetry/sync.pid`` named a pid
that ``is_alive()`` reported as alive but that belonged to some *other*
process — the OS had recycled the number after the daemon died without running
its atexit hook. ``_acquire_pid_lock`` only asked "is that pid alive?", so every
launchd respawn (KeepAlive, ThrottleInterval 30) printed "Another instance is
already running. Exiting." and quit. Sync stopped for 12 hours while
``clawmetry status`` still printed a green "Daemon: Running".

The lock must therefore identify the *holder*, not just probe the number:
a live pid that is not our daemon is a stale lock, and stale locks get reclaimed.
"""
import json
import os
import subprocess
import sys
import time

import pytest

from clawmetry import sync


@pytest.fixture()
def home(tmp_path, monkeypatch):
    """Point the lock at an isolated ~/.clawmetry (never the real one)."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    (tmp_path / ".clawmetry").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(sync, "_pid_file",
                        lambda: tmp_path / ".clawmetry" / "sync.pid")
    monkeypatch.setattr(sync, "_lock_heartbeat_file",
                        lambda: tmp_path / ".clawmetry" / "sync.heartbeat",
                        raising=False)
    monkeypatch.setattr(sync, "_lock_identity_file",
                        lambda: tmp_path / ".clawmetry" / "sync.lock.json",
                        raising=False)
    # STATE_FILE is a module-level Path constant computed from Path.home() at
    # import time; redirect it so tests never read/write the real sync state.
    monkeypatch.setattr(sync, "STATE_FILE",
                        tmp_path / ".clawmetry" / "sync-state.json")
    yield tmp_path
    sync._release_pid_lock()


@pytest.fixture()
def foreign_process():
    """A live process that is emphatically NOT a clawmetry daemon."""
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        yield p
    finally:
        p.kill()
        p.wait(timeout=10)


@pytest.fixture()
def lookalike_daemon():
    """A live process whose argv looks like the real sync daemon."""
    p = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)",
         "clawmetry.sync", "--daemon"]
    )
    try:
        yield p
    finally:
        p.kill()
        p.wait(timeout=10)


def _write_lock(home, payload):
    """Plant a lock file. A dict also plants the identity sidecar, which is
    where the start-time token lives."""
    path = home / ".clawmetry" / "sync.pid"
    if isinstance(payload, dict):
        path.write_text(str(payload["pid"]))
        (home / ".clawmetry" / "sync.lock.json").write_text(json.dumps(payload))
    else:
        path.write_text(payload)
    return path


# ── The field failure ────────────────────────────────────────────────────────
def test_reclaims_a_lock_held_by_a_recycled_pid(home, foreign_process):
    """A live pid that is not our daemon is a recycled number, not a rival."""
    _write_lock(home, str(foreign_process.pid))
    assert sync._acquire_pid_lock() is True, (
        "the daemon refused to start because an unrelated live process "
        "happened to own the pid recorded in sync.pid"
    )


def test_reclaims_when_the_recorded_start_time_does_not_match(home, foreign_process):
    """Identity is (pid, start-time). Same number + different start = recycled."""
    _write_lock(home, {"pid": foreign_process.pid,
                       "start": "epoch:1",  # 1970; certainly not this process
                       "owner": "clawmetry-sync"})
    assert sync._acquire_pid_lock() is True


def test_reclaims_an_unreadable_lock_file(home):
    _write_lock(home, "not a pid at all")
    assert sync._acquire_pid_lock() is True


def test_reclaims_a_lock_naming_our_own_pid(home):
    """Defence in depth: a caller that pre-writes the child's pid must not
    lock that child out of its own lock."""
    _write_lock(home, str(os.getpid()))
    assert sync._acquire_pid_lock() is True


# ── The lock must still be a lock ────────────────────────────────────────────
def test_refuses_when_a_real_daemon_holds_it(home, lookalike_daemon):
    """A live process that identifies as the sync daemon still wins."""
    _write_lock(home, {"pid": lookalike_daemon.pid,
                       "start": sync._proc_start_token_safe(lookalike_daemon.pid),
                       "owner": "clawmetry-sync"})
    assert sync._acquire_pid_lock() is False


def test_refuses_a_legacy_lock_when_the_holder_looks_like_the_daemon(
        home, lookalike_daemon):
    """Back-compat: a bare-int pid file written by an older release is honoured
    when the process it names really is a sync daemon."""
    _write_lock(home, str(lookalike_daemon.pid))
    assert sync._acquire_pid_lock() is False


# ── What the new lock records ────────────────────────────────────────────────
def test_acquired_lock_records_verifiable_identity(home):
    assert sync._acquire_pid_lock() is True
    # sync.pid stays a bare int: daemon_registration, the dashboard spawn and
    # install.sh all read it that way.
    assert (home / ".clawmetry" / "sync.pid").read_text().strip() == str(os.getpid())
    rec = json.loads((home / ".clawmetry" / "sync.lock.json").read_text())
    assert rec["pid"] == os.getpid()
    assert rec["owner"] == "clawmetry-sync"
    assert rec["start"], "no start-time token recorded: pid reuse stays undetectable"


def test_a_sidecar_from_an_earlier_holder_is_ignored(home, foreign_process):
    """A stale identity record naming a different pid must not be used to
    vouch for whoever holds the lock now."""
    (home / ".clawmetry" / "sync.pid").write_text(str(foreign_process.pid))
    (home / ".clawmetry" / "sync.lock.json").write_text(json.dumps(
        {"pid": foreign_process.pid + 100000, "start": "epoch:1",
         "owner": "clawmetry-sync"}))
    assert sync._acquire_pid_lock() is True


# ── A frozen holder ──────────────────────────────────────────────────────────
def test_reclaims_a_holder_that_stopped_heartbeating(home, lookalike_daemon,
                                                     monkeypatch):
    """A daemon that is alive but has stopped ticking its heartbeat is wedged;
    the next respawn takes the lock rather than exiting forever."""
    monkeypatch.setenv("CLAWMETRY_LOCK_STALE_SECS", "60")
    _write_lock(home, {"pid": lookalike_daemon.pid,
                       "start": sync._proc_start_token_safe(lookalike_daemon.pid),
                       "owner": "clawmetry-sync"})
    hb = home / ".clawmetry" / "sync.heartbeat"
    hb.write_text("1")
    old = time.time() - 3600
    os.utime(hb, (old, old))
    assert sync._acquire_pid_lock() is True
    assert lookalike_daemon.poll() is not None, "wedged holder was not stopped"


def test_a_holder_without_a_heartbeat_is_left_alone(home, lookalike_daemon,
                                                    monkeypatch):
    """An older daemon predates the heartbeat file. Absence is not evidence of
    a wedge, so an upgrade must not shoot a healthy running daemon."""
    monkeypatch.setenv("CLAWMETRY_LOCK_STALE_SECS", "60")
    _write_lock(home, {"pid": lookalike_daemon.pid,
                       "start": sync._proc_start_token_safe(lookalike_daemon.pid),
                       "owner": "clawmetry-sync"})
    assert sync._acquire_pid_lock() is False
    assert lookalike_daemon.poll() is None


def test_a_fresh_heartbeat_protects_the_holder(home, lookalike_daemon, monkeypatch):
    monkeypatch.setenv("CLAWMETRY_LOCK_STALE_SECS", "60")
    _write_lock(home, {"pid": lookalike_daemon.pid,
                       "start": sync._proc_start_token_safe(lookalike_daemon.pid),
                       "owner": "clawmetry-sync"})
    (home / ".clawmetry" / "sync.heartbeat").write_text("1")
    assert sync._acquire_pid_lock() is False
    assert lookalike_daemon.poll() is None


# ── identity without a command line (the Windows-without-psutil path) ────────
def test_a_holder_that_started_after_the_lock_is_a_recycled_pid(
        home, lookalike_daemon, monkeypatch):
    """Proof of reuse that needs neither a recorded token nor a command line:
    a process cannot have written a file that predates it.

    This is the only identity check available on a Windows host without psutil,
    where the command line reads back empty. The start epoch is injected
    because it is unavailable on a Mac without psutil too (``_proc_start_epoch``
    returns None there and this layer simply does not fire); what is pinned
    here is the DECISION, not the platform primitive.
    """
    path = _write_lock(home, str(lookalike_daemon.pid))
    old_time = time.time() - 3600
    os.utime(path, (old_time, old_time))
    monkeypatch.setattr("clawmetry.process_control._proc_start_epoch",
                        lambda pid: time.time())
    # Even a process whose command line says "clawmetry.sync" is not the writer
    # if it started an hour after the file was written.
    assert sync._acquire_pid_lock() is True


def test_a_holder_older_than_its_lock_file_is_left_alone(
        home, lookalike_daemon, monkeypatch):
    """The mirror case: a daemon that started before it wrote its lock is
    exactly what a healthy holder looks like."""
    path = _write_lock(home, str(lookalike_daemon.pid))
    os.utime(path, None)
    monkeypatch.setattr("clawmetry.process_control._proc_start_epoch",
                        lambda pid: time.time() - 3600)
    assert sync._acquire_pid_lock() is False


def test_an_unreadable_command_line_does_not_condemn_the_holder(home,
                                                                lookalike_daemon,
                                                                monkeypatch):
    """"I could not look" must not be read as "not ours": on a Windows host
    without psutil the command line is unreadable for every process, and
    treating that as foreign would let an upgrade reclaim a live daemon's lock.
    """
    monkeypatch.setattr(sync, "_holder_cmdline_verdict", lambda pid: "unknown")
    path = _write_lock(home, str(lookalike_daemon.pid))
    # Lock file written now, so the started-after-lock proof does not apply.
    os.utime(path, None)
    assert sync._acquire_pid_lock() is False


def test_reclaims_recycled_pid_matching_start_token_but_foreign_cmdline(
        home, foreign_process, monkeypatch):
    """Field-failure #6553: daemon_lock_refused on Linux py3.12.

    A recycled PID whose start time falls within verify_pid's 3-second
    tolerance window must still be reclaimed when its command line is
    positively not ours.  Without the secondary cmdline check, a busy
    system recycling PIDs within 3s could lock the daemon out permanently.
    """
    _write_lock(home, {"pid": foreign_process.pid,
                       "start": "epoch:1.0",
                       "owner": "clawmetry-sync"})
    # Simulate the tolerance race: start tokens appear to match even though
    # foreign_process is not the daemon.
    monkeypatch.setattr(
        "clawmetry.process_control.verify_pid",
        lambda pid, start: (True, "verified_epoch"),
    )
    assert sync._acquire_pid_lock() is True, (
        "daemon was permanently locked out by a recycled pid whose start "
        "token matched by chance but whose cmdline was foreign (#6553)"
    )


# ── Stalled-ingest recovery (#6565) ─────────────────────────────────────────
def test_reclaims_a_holder_with_active_heartbeat_but_stalled_ingest(
        home, lookalike_daemon, monkeypatch):
    """Field-failure #6565 / #6553: daemon_lock_refused / daemon_ingest_stalled.

    A daemon whose heartbeat thread keeps ticking (so the lock appears held and
    healthy) but whose ingest loop has been stuck for the full stall window must
    be treated as wedged.  Without this, supervisor restarts loop forever: the
    heartbeat is fresh, _lock_holder_verdict returns "held", and the stall never
    self-heals until the 15-minute heartbeat timeout fires — but the heartbeat
    thread is STILL running, so the timeout never fires either.
    """
    import datetime
    import json as _json

    monkeypatch.setattr(sync, "_STALLED_INGEST_SECS", 60.0)
    _write_lock(home, {"pid": lookalike_daemon.pid,
                       "start": sync._proc_start_token_safe(lookalike_daemon.pid),
                       "owner": "clawmetry-sync"})
    # Fresh heartbeat — daemon is alive and scheduling.
    hb = home / ".clawmetry" / "sync.heartbeat"
    hb.write_text("1")

    # Lock file appears old (> stall window) so the age guard doesn't mask it.
    pid_path = home / ".clawmetry" / "sync.pid"
    old = time.time() - 7200
    os.utime(pid_path, (old, old))

    # State file has a last_sync from 2 hours ago — ingest is stalled.
    stale_ts = (datetime.datetime.now(datetime.timezone.utc)
                - datetime.timedelta(hours=2)).isoformat()
    state_path = home / ".clawmetry" / "sync-state.json"
    state_path.write_text(_json.dumps({"last_sync": stale_ts}))

    assert sync._acquire_pid_lock() is True, (
        "daemon was permanently locked out by a running-but-stuck holder (#6565)"
    )
    assert lookalike_daemon.poll() is not None, (
        "stall-wedged holder was not stopped before the lock was reclaimed"
    )


def test_reclaims_holder_with_slightly_delayed_heartbeat_and_stalled_ingest(
        home, lookalike_daemon, monkeypatch):
    """Field-failure #7063: daemon_lock_refused on Linux py3.12.

    On Python 3.12 DuckDB C-thread GIL pressure can delay the heartbeat
    thread just past the 60 s threshold that previously gated the stall
    check.  When hb_age is 60–900 s but ingest has been stuck for over an
    hour, the old code skipped the stall-wedge check and returned "held",
    so the supervisor restart loop never recovered.

    The fix removes the hb_age < 60 guard: any non-stale heartbeat paired
    with a genuinely stalled ingest (lock_age and sync_age both > 1 h)
    should be treated as wedged and reclaimed.
    """
    import datetime
    import json as _json

    monkeypatch.setattr(sync, "_STALLED_INGEST_SECS", 60.0)
    _write_lock(home, {"pid": lookalike_daemon.pid,
                       "start": sync._proc_start_token_safe(lookalike_daemon.pid),
                       "owner": "clawmetry-sync"})

    # Heartbeat is 70 s old — just past the old 60 s guard, still far from
    # the 900 s stale threshold, so the outer "stale heartbeat" check does
    # not fire.
    hb = home / ".clawmetry" / "sync.heartbeat"
    hb.write_text("1")
    hb_old = time.time() - 70
    os.utime(hb, (hb_old, hb_old))

    # Lock file is old enough that lock_age > _STALLED_INGEST_SECS (60 s).
    pid_path = home / ".clawmetry" / "sync.pid"
    lock_old = time.time() - 7200
    os.utime(pid_path, (lock_old, lock_old))

    # Ingest is stalled: last_sync was 2 hours ago.
    stale_ts = (datetime.datetime.now(datetime.timezone.utc)
                - datetime.timedelta(hours=2)).isoformat()
    state_path = home / ".clawmetry" / "sync-state.json"
    state_path.write_text(_json.dumps({"last_sync": stale_ts}))

    assert sync._acquire_pid_lock() is True, (
        "daemon was permanently locked out by a running-but-stuck holder "
        "whose heartbeat was 70 s old (#7063)"
    )
    assert lookalike_daemon.poll() is not None, (
        "stall-wedged holder (hb_age=70 s) was not stopped before the lock "
        "was reclaimed"
    )


def test_a_fresh_daemon_with_stale_last_sync_is_not_wedged(
        home, lookalike_daemon, monkeypatch):
    """A daemon that just started (lock age < stall window) must not be killed
    even when last_sync is old: it has not had time to stall yet."""
    import datetime
    import json as _json

    monkeypatch.setattr(sync, "_STALLED_INGEST_SECS", 60.0)
    _write_lock(home, {"pid": lookalike_daemon.pid,
                       "start": sync._proc_start_token_safe(lookalike_daemon.pid),
                       "owner": "clawmetry-sync"})
    hb = home / ".clawmetry" / "sync.heartbeat"
    hb.write_text("1")
    # Lock file is FRESH (just claimed) — daemon just started.
    # pid_path mtime is already "now" because _write_lock just wrote it.

    stale_ts = (datetime.datetime.now(datetime.timezone.utc)
                - datetime.timedelta(hours=2)).isoformat()
    state_path = home / ".clawmetry" / "sync-state.json"
    state_path.write_text(_json.dumps({"last_sync": stale_ts}))

    assert sync._acquire_pid_lock() is False, (
        "a freshly started daemon was wrongly killed because its last_sync was old"
    )
    assert lookalike_daemon.poll() is None


# ── Linux zombie regression (#6271) ─────────────────────────────────────────
@pytest.mark.skipif(not sys.platform.startswith("linux"),
                    reason="Linux-specific: empty /proc/<pid>/cmdline == zombie")
def test_linux_zombie_pid_does_not_block_lock(home, foreign_process, monkeypatch):
    """Field-failure #6271: daemon_lock_refused on Linux / py3.12.

    When a process exits without being reaped by its parent (zombie), Linux
    keeps its entry in the process table so ``is_alive()`` still returns True,
    but ``/proc/<pid>/cmdline`` becomes empty.  The daemon was treating that as
    "unreadable command line" (``"unknown"``) and refusing to reclaim the lock,
    leaving a supervisor restart loop with no way out.

    On Linux an empty cmdline is positive evidence of exit, not ambiguity — the
    fix returns ``"foreign"`` there so the stale lock is reclaimed.
    """
    _write_lock(home, str(foreign_process.pid))
    # Make _proc_start_epoch say the process started long ago so the
    # started-after-lock proof does not fire and we reach the cmdline check.
    monkeypatch.setattr("clawmetry.process_control._proc_start_epoch",
                        lambda pid: 1.0)
    # Simulate the zombie: /proc/<pid>/cmdline exists but is empty.
    monkeypatch.setattr("clawmetry.process_control._proc_cmdline",
                        lambda pid: [])
    assert sync._acquire_pid_lock() is True, (
        "daemon was permanently locked out by a zombie holding its PID (#6271)"
    )


# ── Darwin start-unverifiable regression (#6548) ────────────────────────────
def test_unverifiable_start_falls_back_to_cmdline_not_stale(
        home, lookalike_daemon, monkeypatch):
    """Field-failure #6548: daemon_lock_refused on Darwin (py3.13).

    When verify_pid cannot read the live process's start time (ps -o lstart=
    fails under resource pressure), it returns start_unverifiable.  The lock
    must NOT be declared stale: unlinking a live daemon's lock causes a
    reclaim loop that ends with daemon_lock_refused after 8 retries.

    Instead, fall through to the cmdline defence-in-depth check.  Here the
    lookalike daemon's argv contains "clawmetry" + "sync", so the check
    returns "ours" and the lock stays held.
    """
    _write_lock(home, {"pid": lookalike_daemon.pid,
                       "start": "epoch:1",
                       "owner": "clawmetry-sync"})
    monkeypatch.setattr(
        "clawmetry.process_control.verify_pid",
        lambda pid, start: (False, "start_unverifiable"),
    )
    assert sync._acquire_pid_lock() is False, (
        "daemon incorrectly reclaimed a live daemon's lock when start token "
        "was unreadable (#6548)"
    )
    assert lookalike_daemon.poll() is None


def test_unverifiable_start_with_foreign_cmdline_is_still_stale(
        home, foreign_process, monkeypatch):
    """Companion to #6548: when start is unverifiable but the cmdline is
    positively not ours, the lock is a recycled pid and should be reclaimed.
    The fall-through to cmdline check must not protect foreign processes."""
    _write_lock(home, {"pid": foreign_process.pid,
                       "start": "epoch:1",
                       "owner": "clawmetry-sync"})
    monkeypatch.setattr(
        "clawmetry.process_control.verify_pid",
        lambda pid, start: (False, "start_unverifiable"),
    )
    assert sync._acquire_pid_lock() is True, (
        "daemon kept a stale foreign-process lock held when start was "
        "unverifiable and cmdline was clearly not ours (#6548)"
    )


# ── Cross-platform POSIX zombie + ps-error regressions (#6595) ──────────────
@pytest.mark.skipif(os.name == "nt", reason="POSIX zombie state check")
def test_posix_zombie_pid_with_matching_start_and_fresh_heartbeat_is_reclaimed(
        home, monkeypatch):
    """Field-failure #6595: daemon_lock_refused on Darwin (and Linux).

    On POSIX, ``os.kill(pid, 0)`` succeeds for a zombie (exited process awaiting
    parent reap). When the holder exits into a zombie state with a fresh
    heartbeat and matching start token — and ``_proc_cmdline`` returns ``[]``
    (e.g. psutil on Darwin) — ``_lock_holder_verdict`` previously fell through
    to ``("held", "daemon_running")`` and refused the lock.
    """
    zombie = subprocess.Popen([sys.executable, "-c", "pass"])
    try:
        # Wait briefly for the child to exit without reaping it so it becomes a real OS zombie.
        deadline = time.time() + 5.0
        while time.time() < deadline:
            state = subprocess.run(
                ["ps", "-o", "state=", "-p", str(zombie.pid)],
                capture_output=True, text=True, timeout=5,
            ).stdout.strip()
            if state.startswith("Z"):
                break
            time.sleep(0.02)
        assert state.startswith("Z"), f"expected zombie child, got state={state!r}"

        _write_lock(home, {"pid": zombie.pid,
                           "start": "epoch:1",
                           "owner": "clawmetry-sync"})
        (home / ".clawmetry" / "sync.heartbeat").write_text("1")
        # Simulate Darwin where start matches (same exited process) and cmdline is empty.
        monkeypatch.setattr(
            "clawmetry.process_control.verify_pid",
            lambda pid, start: (True, "verified"),
        )
        monkeypatch.setattr(
            "clawmetry.process_control._proc_cmdline",
            lambda pid: [],
        )
        assert sync._acquire_pid_lock() is True, (
            "daemon was locked out by an unreaped zombie holder (#6595)"
        )
    finally:
        zombie.wait(timeout=10)


@pytest.mark.skipif(os.name == "nt", reason="POSIX ps fallback check")
def test_ps_failure_under_pressure_does_not_mark_live_daemon_zombie_or_gone(
        home, lookalike_daemon, monkeypatch):
    """When ``ps`` exits non-zero under resource pressure while the holder is
    still alive, neither ``_is_zombie_process`` nor ``_process_is_gone`` may
    treat the empty stdout as proof that the daemon exited."""
    import builtins
    import types

    real_import = builtins.__import__

    def no_psutil(name, *args, **kwargs):
        if name == "psutil":
            raise ImportError("psutil unavailable")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_psutil)
    monkeypatch.setattr(sync.sys, "platform", "darwin")
    monkeypatch.setattr(
        sync.subprocess,
        "run",
        lambda *a, **k: types.SimpleNamespace(returncode=1, stdout="", stderr=""),
    )

    assert sync._is_zombie_process(lookalike_daemon.pid) is False
    assert sync._process_is_gone(lookalike_daemon.pid) is False


def test_process_is_gone_does_not_treat_psutil_access_denied_as_gone(
        lookalike_daemon, monkeypatch):
    """``psutil.AccessDenied`` means the process exists under another owner,
    not that it exited."""
    import types

    class _AccessDenied(Exception):
        pass

    class _NoSuchProcess(Exception):
        pass

    class _ZombieProcess(Exception):
        pass

    class _Proc:
        def __init__(self, pid):
            self.pid = pid

        def status(self):
            raise _AccessDenied("denied")

    fake_psutil = types.SimpleNamespace(
        STATUS_ZOMBIE="zombie",
        AccessDenied=_AccessDenied,
        NoSuchProcess=_NoSuchProcess,
        ZombieProcess=_ZombieProcess,
        Process=_Proc,
    )
    monkeypatch.setitem(sys.modules, "psutil", fake_psutil)
    assert sync._is_zombie_process(lookalike_daemon.pid) is False
    assert sync._process_is_gone(lookalike_daemon.pid) is False


def test_is_zombie_process_parses_linux_proc_stat_with_parens_in_comm(
        tmp_path, monkeypatch):
    """Linux ``/proc/<pid>/stat`` parser handles spaces and ``)`` in comm."""
    import builtins
    from pathlib import Path as _RealPath

    real_import = builtins.__import__

    def no_psutil(name, *args, **kwargs):
        if name == "psutil":
            raise ImportError("psutil unavailable")
        return real_import(name, *args, **kwargs)

    proc_stat = tmp_path / "stat"
    proc_stat.write_text("12345 (python (sync) worker) Z 1 1 1 0 -1\n")

    class _FakePath(_RealPath):
        def __new__(cls, *args, **kwargs):
            if args and str(args[0]) == "/proc/12345/stat":
                return _RealPath(proc_stat)
            return _RealPath(*args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_psutil)
    monkeypatch.setattr(sync.os, "name", "posix")
    monkeypatch.setattr(sync.sys, "platform", "linux")
    monkeypatch.setattr(sync, "Path", _FakePath)

    assert sync._is_zombie_process(12345) is True
    proc_stat.write_text("12345 (python (sync) worker) S 1 1 1 0 -1\n")
    assert sync._is_zombie_process(12345) is False


def test_read_lock_record_handles_non_object_sidecar_and_bool_pid(home):
    """A corrupt non-dict sync.lock.json or bool pid in JSON sync.pid must
    never crash _read_lock_record / _acquire_pid_lock with AttributeError or
    treat True as PID 1."""
    pid_path = home / ".clawmetry" / "sync.pid"
    ident_path = home / ".clawmetry" / "sync.lock.json"
    pid_path.parent.mkdir(parents=True, exist_ok=True)

    # Non-dict sidecar must not raise AttributeError; fall back to start=None.
    pid_path.write_text("99999991")
    for bad_sidecar in ("[]", "null", '"corrupt"', '{"pid": true, "start": "epoch:1"}'):
        ident_path.write_text(bad_sidecar)
        assert sync._read_lock_record(pid_path) == {"pid": 99999991, "start": None}

    # Bool pid or non-dict JSON in sync.pid must be treated as unreadable/stale.
    for bad_pid in ('{"pid": true}', "[]", "null"):
        pid_path.write_text(bad_pid)
        assert sync._read_lock_record(pid_path) is None
        assert sync._acquire_pid_lock() is True
        pid_path.unlink(missing_ok=True)


def test_stop_wedged_holder_rejects_unsafe_pids(monkeypatch):
    """_stop_wedged_holder must refuse bool, non-int, <=1, and self PIDs."""
    called = []
    monkeypatch.setattr(sync.time, "sleep", lambda _s: None)
    monkeypatch.setattr(sync.os, "kill", lambda pid, sig: called.append((pid, sig)))
    monkeypatch.setattr(
        "clawmetry.process_control._win_terminate",
        lambda pid: called.append(("win", pid)) or True,
    )
    for bad in (0, -1, 1, True, False, os.getpid(), "bad-pid"):
        assert sync._stop_wedged_holder(bad) is False
    assert called == []


def test_stop_wedged_holder_treats_process_lookup_error_as_gone(monkeypatch):
    """If the wedged holder exits before SIGTERM or SIGKILL, ESRCH means it is gone."""
    import signal as _signal

    monkeypatch.setattr(sync.time, "sleep", lambda _s: None)

    # Case 1: exits right before SIGTERM.
    def _esrch_term(pid, sig):
        raise ProcessLookupError("No such process")

    monkeypatch.setattr(sync.os, "kill", _esrch_term)
    assert sync._stop_wedged_holder(999991) is True

    # Case 2: survives SIGTERM poll window, then exits right before SIGKILL.
    signals_sent = []

    def _esrch_on_kill(pid, sig):
        signals_sent.append((pid, sig))
        if sig == getattr(_signal, "SIGKILL", None):
            raise ProcessLookupError("No such process")

    if os.name != "nt":
        monkeypatch.setattr(sync.os, "kill", _esrch_on_kill)
        monkeypatch.setattr(sync, "_process_is_gone", lambda _pid: False)
        assert sync._stop_wedged_holder(999992) is True
        assert signals_sent == [(999992, _signal.SIGTERM), (999992, _signal.SIGKILL)]


def test_release_pid_lock_preserves_replacement_daemon_lock_and_sidecars(home):
    """A superseded daemon exiting must not unlink a newer holder's lock files."""
    pid_path = home / ".clawmetry" / "sync.pid"
    hb_path = home / ".clawmetry" / "sync.heartbeat"
    ident_path = home / ".clawmetry" / "sync.lock.json"

    other_pid = os.getpid() + 100000
    pid_path.write_text(str(other_pid))
    hb_path.write_text("1")
    ident_path.write_text(json.dumps({"pid": other_pid, "start": "epoch:2", "owner": "clawmetry-sync"}))

    sync._release_pid_lock()

    assert pid_path.exists() and pid_path.read_text().strip() == str(other_pid)
    assert hb_path.exists()
    assert ident_path.exists()

    # Owned by current process: release cleans all three files.
    pid_path.write_text(str(os.getpid()))
    ident_path.write_text(json.dumps({"pid": os.getpid(), "start": "epoch:3", "owner": "clawmetry-sync"}))
    sync._release_pid_lock()

    assert not pid_path.exists()
    assert not hb_path.exists()
    assert not ident_path.exists()
