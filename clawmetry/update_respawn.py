"""clawmetry/update_respawn.py — Windows out-of-process updater.

Why this exists: on Windows, pip cannot replace ``Scripts/clawmetry.exe``
while any process is running it, and — measured on a real Windows 10 box,
2026-07-28 — even RENAMING the running launcher fails with WinError 32, so
the pre-rename trick in ``perform_self_update`` silently does nothing there
and every in-process auto-update dies with
``WinError 32 ... clawmetry.exe``. The only reliable order on Windows is:

  1. this helper is spawned DETACHED by the process that wants to update,
  2. the parent exits (its locks vanish with it),
  3. the helper waits for the parent pid to terminate,
  4. the helper runs ``pip install --upgrade clawmetry==<target>``,
  5. the helper relaunches the parent's exact command line, detached,
  6. output goes to ``~/.clawmetry/restart.log``.

The helper deliberately runs the OLD wheel's copy of this module (it is
spawned before pip runs) and therefore keeps zero non-stdlib imports and no
imports from the rest of clawmetry.

Usage (spawned by routes/update_check.py, not humans):

    python -m clawmetry.update_respawn <parent_pid> <target_version> \
        <log_path> <relaunch_cmd...>
"""

from __future__ import annotations

import math
import os
import shutil
import subprocess
import sys
import time

_IS_WINDOWS = os.name == "nt"

_DETACHED = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
# This helper runs DETACHED (no console). Any console-subsystem child it
# spawns WITHOUT this flag gets a brand-new VISIBLE console window — pip
# runs for seconds-to-minutes, so users watch a mystery cmd window sit on
# their screen (live-hit during an enterprise demo, 2026-08-08).
_NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW


def _wait_for_pid_exit(pid: int, timeout_secs: float = 60.0) -> bool:
    """Block until ``pid`` is gone (True) or the timeout passes (False)."""
    if pid is None or isinstance(pid, bool):
        return False
    try:
        pid_int = int(pid)
    except (TypeError, ValueError, OverflowError):
        return False
    if pid_int <= 0:
        return False
    try:
        timeout_val = float(timeout_secs)
    except (TypeError, ValueError):
        timeout_val = 0.0
    if not math.isfinite(timeout_val) or timeout_val < 0:
        timeout_val = 0.0
    if _IS_WINDOWS:
        if pid_int > 0xFFFFFFFF:
            return False
        try:
            import ctypes
            from ctypes import wintypes

            SYNCHRONIZE = 0x00100000
            ERROR_ACCESS_DENIED = 5
            WAIT_OBJECT_0 = 0
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            k.OpenProcess.argtypes = [
                wintypes.DWORD,
                wintypes.BOOL,
                wintypes.DWORD,
            ]
            k.OpenProcess.restype = wintypes.HANDLE
            k.WaitForSingleObject.argtypes = [
                wintypes.HANDLE,
                wintypes.DWORD,
            ]
            k.WaitForSingleObject.restype = wintypes.DWORD
            k.CloseHandle.argtypes = [wintypes.HANDLE]
            k.CloseHandle.restype = wintypes.BOOL
            h = k.OpenProcess(SYNCHRONIZE, False, pid_int)
            if not h:
                get_last_error = getattr(ctypes, "get_last_error", None)
                if (
                    callable(get_last_error)
                    and get_last_error() == ERROR_ACCESS_DENIED
                ):
                    return False
                return True  # already gone
            try:
                timeout_ms = min(0xFFFFFFFE, int(timeout_val * 1000))
                rc = k.WaitForSingleObject(h, timeout_ms)
                return rc == WAIT_OBJECT_0
            finally:
                k.CloseHandle(h)
        except Exception:
            return False
    # POSIX: poll for existence.
    deadline = time.time() + timeout_val
    while True:
        try:
            os.kill(int(pid_int), 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            pass
        except OSError:
            return True
        if time.time() >= deadline:
            return False
        time.sleep(min(0.5, max(0.0, deadline - time.time())))


def _prune_stale_dist_info(target: str, say) -> None:
    """After a successful pip run, delete ``clawmetry-*.dist-info`` dirs
    OLDER than ``target`` plus ``~lawmetry*`` pip-uninstall corpses.

    pip's uninstall of the previous version half-fails whenever a sibling
    clawmetry process still holds ``.pyd``/``.exe`` files open — the new
    wheel lands but the old dist-info stays, and importlib.metadata (and
    pip itself) then resolve the OLDEST dist-info present (alphabetical
    listdir order; five stale dist-infos observed live 2026-08-10).
    Duplicate of clawmetry.distinfo_cleanup by design: this module runs the
    OLD wheel's copy and keeps zero imports from the rest of clawmetry.
    Dist-info entries are plain metadata files, never held open, so removal
    succeeds even while code files stay locked. Never raises."""
    try:
        keep = tuple(int(x) for x in target.split("."))
    except (TypeError, ValueError):
        return  # target "latest" / unparseable: the relaunched daemon's
                # boot-time cleanup (routes/update_check.py) handles it
    try:
        import sysconfig
        sp = sysconfig.get_paths()["purelib"]
        for name in os.listdir(sp):
            stale = name.startswith("~lawmetry")
            if not stale and (name.startswith("clawmetry-")
                              and name.endswith(".dist-info")):
                ver = name[len("clawmetry-"):-len(".dist-info")]
                try:
                    stale = tuple(int(x) for x in ver.split(".")) < keep
                except ValueError:
                    stale = False
            if not stale:
                continue
            path = os.path.join(sp, name)
            try:
                shutil.rmtree(path) if os.path.isdir(path) else os.remove(path)
                say(f"[update-respawn] pruned stale metadata {name}")
            except OSError as exc:
                say(f"[update-respawn] could not prune {name}: {exc}")
    except Exception as exc:
        say(f"[update-respawn] stale-metadata prune skipped: {exc}")


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) < 4:
        print("usage: update_respawn <parent_pid> <target> <log> <cmd...>")
        return 2
    parent_pid, target, log_path = argv[0], argv[1], argv[2]
    relaunch_cmd = argv[3:]
    try:
        parent_pid_int = int(parent_pid)
        if parent_pid_int <= 0:
            raise ValueError("parent_pid must be positive")
    except (TypeError, ValueError):
        print(f"update_respawn: invalid parent pid {parent_pid!r}")
        return 2

    try:
        log_dir = os.path.dirname(log_path)
        if log_dir:
            os.makedirs(log_dir, exist_ok=True)
    except Exception:
        pass
    with open(log_path, "ab", buffering=0) as log:
        def _say(msg: str) -> None:
            try:
                log.write((time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n").encode())
            except Exception:
                pass

        _say(f"[update-respawn] waiting for parent pid {parent_pid_int} to exit")
        if not _wait_for_pid_exit(parent_pid_int, timeout_secs=90.0):
            _say("[update-respawn] parent did not exit in 90s; aborting (no relaunch, "
                 "the still-running parent keeps serving)")
            # Release the cross-process update lock the parent handed off to us:
            # no pip ran, and without this the still-running parent's next check
            # cycles all skip ("another process is updating") until the 900s
            # staleness window breaks the lock — a silent 15-minute update stall.
            try:
                os.remove(os.path.expanduser("~/.clawmetry/update-in-progress.lock"))
            except OSError:
                pass
            return 1

        spec = f"clawmetry=={target}" if target and target != "latest" else "clawmetry"
        _say(f"[update-respawn] parent gone; pip install --upgrade {spec}")
        ok = False
        try:
            # Retry ladder sized for the two real failure modes seen live
            # (2026-07-28): the PyPI simple-index propagation lag (the JSON API
            # advertises a release 1-3 minutes before pip can install it) and a
            # sibling process briefly holding the launcher exe. 10s+10s was too
            # short for either. Final attempt carries wait=0 so we relaunch
            # immediately instead of sleeping after giving up.
            for attempt, wait in ((1, 20), (2, 60), (3, 0)):
                pip_kwargs = {"stdout": log, "stderr": log, "timeout": 300}
                if os.name == "nt":
                    pip_kwargs["creationflags"] = _NO_WINDOW
                argv = [sys.executable, "-m", "pip", "install", "--upgrade",
                        "--no-cache-dir", spec]
                if os.name == "nt":
                    # No compiler on end-user Windows: a dependency without a
                    # wheel must fail as "no matching distribution", never as
                    # an MSVC source-build demand (field failure 2026-08-29,
                    # cffi<2 on Python 3.14).
                    argv.insert(5, "--only-binary=:all:")
                try:
                    proc = subprocess.run(argv, **pip_kwargs)
                except subprocess.TimeoutExpired:
                    suffix = f"; retrying in {wait}s" if wait else "; giving up"
                    _say(f"[update-respawn] pip attempt {attempt} timed out{suffix}")
                except OSError as exc:
                    suffix = f"; retrying in {wait}s" if wait else "; giving up"
                    _say(f"[update-respawn] pip attempt {attempt} errored ({exc}){suffix}")
                else:
                    if proc.returncode == 0:
                        ok = True
                        _prune_stale_dist_info(target, _say)
                        break
                    suffix = f"; retrying in {wait}s" if wait else "; giving up"
                    _say(f"[update-respawn] pip attempt {attempt} failed "
                         f"(exit {proc.returncode}){suffix}")
                if wait:
                    time.sleep(wait)
        finally:
            # Release the cross-process update lock the PARENT was holding when
            # it handed off (see routes/update_check.py): the lock now rides
            # through the handoff so a sibling process cannot start a concurrent
            # pip while this helper works — the exact race that bricked
            # site-packages metadata on the 0.12.580 run.
            try:
                os.remove(os.path.expanduser("~/.clawmetry/update-in-progress.lock"))
            except OSError:
                pass

        _say(f"[update-respawn] install {'succeeded' if ok else 'FAILED'}; "
             f"relaunching: {relaunch_cmd}")
        # Relaunch EITHER WAY: a failed install must still bring the service back
        # on the old version rather than leaving the machine with nothing running.
        #
        # PYTHONIOENCODING / PYTHONUTF8 are load-bearing: the relaunched process
        # writes stdout to THIS LOG FILE (not a console), so Python picks the
        # locale codec — cp1252 on Windows — and the startup banner's arrows and
        # emoji die with UnicodeEncodeError, killing the freshly updated
        # dashboard right after a perfect install (live-hit on the 0.12.579
        # unattended run, 2026-07-28; same encoding class as the #3791 CLI bug).
        env = dict(os.environ)
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env.setdefault("PYTHONUTF8", "1")
        kwargs = {"stdin": subprocess.DEVNULL, "stdout": log, "stderr": log,
                  "close_fds": True, "env": env}
        if os.name == "nt":
            # NO_WINDOW (hidden console), NOT _DETACHED (no console): the
            # relaunched daemon is a console-subsystem exe whose pip-launcher
            # re-execs python.exe workers — with a DETACHED parent each worker
            # allocated a fresh VISIBLE console that sat on screen for the
            # daemon's lifetime (founder report 2026-08-09, persistent Windows
            # Terminal tab titled with the venv exe path). A hidden console is
            # inherited by every descendant; new process group unchanged.
            kwargs["creationflags"] = _NO_WINDOW | 0x00000200
        else:
            kwargs["start_new_session"] = True
        subprocess.Popen(relaunch_cmd, **kwargs)
        return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
