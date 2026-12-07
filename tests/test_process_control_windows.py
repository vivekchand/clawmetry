"""Windows control path — dispatch, ordering and honesty.

The Win32 calls themselves can only be exercised on Windows, but everything
around them (which branch runs, in what order, what the result says) is
platform-independent and is what actually regressed before: the actuators
returned ``unsupported_platform`` on every Windows node, so every Guard button
was inert there.

These tests fake the platform flags rather than skipping off-Windows, so the
Windows path is covered by the macOS and Linux CI legs too — a suite that only
runs on the Windows leg is how the no-op survived in the first place.
"""
import clawmetry.process_control as pc
import pytest


@pytest.fixture
def win(monkeypatch):
    """Pretend we are on Windows, with every Win32 primitive stubbed."""
    monkeypatch.setattr(pc, "_IS_WINDOWS", True)
    monkeypatch.setattr(pc, "_IS_MACOS", False)
    monkeypatch.setattr(pc, "_IS_LINUX", False)
    monkeypatch.setattr(pc, "_POSIX", False)
    monkeypatch.setattr(pc, "_CONTROLLABLE_PLATFORM", True)

    calls = []
    monkeypatch.setattr(pc, "is_alive", lambda p: True)
    # A three-deep tree: process_set is children-first, parent last.
    monkeypatch.setattr(pc, "process_set", lambda p: [300, 200, int(p)])
    monkeypatch.setattr(pc, "_win_suspend",
                        lambda p: calls.append(("suspend", p)) or True)
    monkeypatch.setattr(pc, "_win_resume",
                        lambda p: calls.append(("resume", p)) or True)
    monkeypatch.setattr(pc, "_win_terminate",
                        lambda p: calls.append(("terminate", p)) or True)
    monkeypatch.setattr(pc, "_win_taskkill",
                        lambda p, force=False, timeout=10.0:
                        calls.append(("taskkill", p, force)) or True)
    monkeypatch.setattr(pc, "_win_ctrl_c",
                        lambda p, timeout=10.0:
                        (calls.append(("ctrl_c", p)), (True, "ctrl_c_sent_to_console"))[1])
    return calls


# ── the gap itself: these four used to be unconditional no-ops ────────────
@pytest.mark.parametrize("fn,action", [
    (lambda: pc.pause(100), "pause"),
    (lambda: pc.resume(100), "resume"),
    (lambda: pc.stop_turn(100), "stop_turn"),
    (lambda: pc.graceful_kill(100, grace_secs=0), "graceful_kill"),
])
def test_actuators_are_not_unsupported_on_windows(win, fn, action):
    res = fn()
    assert res["detail"] != "unsupported_platform"
    assert res["ok"] is True, res


def test_pause_suspends_children_before_parent(win):
    res = pc.pause(100, "claude_code")
    assert res["ok"] and res["detail"] == "paused"
    assert win == [("suspend", 300), ("suspend", 200), ("suspend", 100)]
    assert res["mechanism"] == "win32_nt_suspend_process"


def test_resume_wakes_parent_before_children(win):
    pc.resume(100, "claude_code")
    assert win == [("resume", 100), ("resume", 200), ("resume", 300)]


def test_partial_pause_is_reported_not_hidden(win, monkeypatch):
    """A child we could not freeze keeps spending. Say so."""
    monkeypatch.setattr(pc, "_win_suspend", lambda p: p != 300)
    res = pc.pause(100)
    assert res["ok"] is True
    assert res["failed"] == [300]
    assert "could not be suspended" in res["detail"]


def test_stop_turn_declares_its_console_blast_radius(win):
    res = pc.stop_turn(100, "codex")
    assert res["ok"] and res["scope"] == "console"
    assert res["mechanism"] == "win32_console_ctrl_c"


def test_stop_turn_reports_ctrl_c_failure_honestly(win, monkeypatch):
    monkeypatch.setattr(pc, "_win_ctrl_c",
                        lambda p, timeout=10.0: (False, "attach_console_failed"))
    res = pc.stop_turn(100)
    assert res["ok"] is False and res["detail"] == "attach_console_failed"


def test_graceful_kill_resumes_before_the_graceful_pass(win):
    """A suspended process cannot handle taskkill's close, so 'pause then
    kill' (an escalation ladder) would otherwise always burn the full grace
    window. Resume must come first."""
    pc.graceful_kill(100, grace_secs=0)
    kinds = [c[0] for c in win]
    assert kinds.index("resume") < kinds.index("taskkill")


def test_graceful_kill_escalates_to_terminate_when_still_alive(win):
    res = pc.graceful_kill(100, grace_secs=0)
    assert ("taskkill", 100, False) in win          # graceful pass first
    assert ("terminate", 300) in win                # then the tree, leaves first
    assert res["mechanism"] == "win32_terminate_process"


def test_graceful_kill_forces_taskkill_when_terminate_is_refused(win, monkeypatch):
    """TerminateProcess can be refused for an elevated target; /F is the last
    honest attempt rather than reporting a kill that did not happen."""
    monkeypatch.setattr(pc, "_win_terminate", lambda p: False)
    pc.graceful_kill(100, grace_secs=0)
    assert ("taskkill", 100, True) in win


def test_guarded_no_longer_refuses_the_platform(win, monkeypatch):
    monkeypatch.setattr(pc, "resolve_session",
                        lambda rt, sid="", cwd="": {"ok": True, "pid": 100,
                                                    "runtime": rt, "cwd": cwd,
                                                    "recorded_start": None})
    monkeypatch.setattr(pc, "verify_pid", lambda pid, rec=None: (True, "verified"))
    res = pc.pause_session("claude_code", "sess-1")
    assert res["detail"] != "unsupported_platform"
    assert res["ok"] is True


def test_dead_pid_still_refused_on_windows(win, monkeypatch):
    monkeypatch.setattr(pc, "is_alive", lambda p: False)
    assert pc.pause(100)["detail"] == "pid_not_alive"
    assert pc.stop_turn(100)["detail"] == "pid_not_alive"


# ── honesty for platforms we genuinely do not support ─────────────────────
def test_unknown_platform_still_refuses(monkeypatch):
    monkeypatch.setattr(pc, "_IS_WINDOWS", False)
    monkeypatch.setattr(pc, "_POSIX", False)
    monkeypatch.setattr(pc, "_CONTROLLABLE_PLATFORM", False)
    for res in (pc.pause(1), pc.resume(1), pc.stop_turn(1), pc.graceful_kill(1)):
        assert res["ok"] is False
        assert res["detail"] == "unsupported_platform"


def test_platform_support_states_the_mechanism(monkeypatch):
    monkeypatch.setattr(pc, "_POSIX", False)
    monkeypatch.setattr(pc, "_IS_WINDOWS", True)
    sup = pc.platform_support()
    assert sup["controllable"] is True
    assert sup["mechanism"] == "win32_native"
    assert set(sup["actions"]) == {"pause", "resume", "stop", "kill"}
    # The Ctrl+C caveat is a real behavioural difference; it must be surfaced.
    assert "Ctrl+C" in sup["note"]


def test_platform_support_is_honest_about_an_unsupported_os(monkeypatch):
    monkeypatch.setattr(pc, "_POSIX", False)
    monkeypatch.setattr(pc, "_IS_WINDOWS", False)
    sup = pc.platform_support()
    assert sup["controllable"] is False and sup["actions"] == []
    assert sup["reason"]


# ── the primitives are inert, never raising, off Windows ──────────────────
def test_win_primitives_are_inert_off_windows():
    assert pc._win_kernel32() is None
    assert pc._win_all_procs() == []
    assert pc._win_proc_start_epoch(1) is None
    assert pc._win_ctrl_c(1) == (False, "not_windows")
    assert pc._win_ntdll_call("NtSuspendProcess", 1) is False


def test_win_kernel32_declares_get_exit_code_process_prototype(monkeypatch):
    """_win_kernel32 must declare 64-bit HANDLE prototypes including
    GetExitCodeProcess so Win64 is_alive never truncates handles to c_int."""
    import ctypes
    from ctypes import wintypes

    class _Fn:
        argtypes = None
        restype = None

    class _FakeDLL:
        def __init__(self, name, use_last_error=False):
            self.name = name
            self.use_last_error = use_last_error
            self.OpenProcess = _Fn()
            self.CloseHandle = _Fn()
            self.TerminateProcess = _Fn()
            self.GetExitCodeProcess = _Fn()
            self.GetProcessTimes = _Fn()
            self.CreateToolhelp32Snapshot = _Fn()
            self.Process32FirstW = _Fn()
            self.Process32NextW = _Fn()

    monkeypatch.setattr(pc, "_IS_WINDOWS", True)
    monkeypatch.setattr(pc, "_WIN_K32", None)
    monkeypatch.setattr(pc, "_WIN_K32_TRIED", False)
    monkeypatch.setattr(ctypes, "WinDLL", _FakeDLL, raising=False)

    k = pc._win_kernel32()
    assert k is not None
    assert k.use_last_error is True
    assert k.OpenProcess.restype is wintypes.HANDLE
    assert k.GetExitCodeProcess.argtypes == [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.DWORD),
    ]
    assert k.GetExitCodeProcess.restype is wintypes.BOOL
    assert k.CloseHandle.argtypes == [wintypes.HANDLE]


def test_is_alive_windows_uses_prototyped_kernel32_and_last_error(monkeypatch):
    """Windows is_alive must route through _win_kernel32 (preserving 64-bit
    handles) and ctypes.get_last_error() rather than raw ctypes.windll."""
    import ctypes

    BIG_HANDLE = 0x00000001_00000042
    closed = []
    state = {"handle": BIG_HANDLE, "last_error": 0, "exit_ok": True, "exit_code": 259}

    class _FakeKernel32:
        def OpenProcess(self, access, inherit, pid):
            assert access == pc._WIN_PROCESS_QUERY_LIMITED_INFORMATION
            assert inherit is False
            return state["handle"]

        def GetExitCodeProcess(self, handle, out_ptr):
            assert handle == BIG_HANDLE
            if not state["exit_ok"]:
                return 0
            out_ptr._obj.value = state["exit_code"]
            return 1

        def CloseHandle(self, handle):
            closed.append(handle)
            return 1

    monkeypatch.setattr(pc, "_IS_WINDOWS", True)
    monkeypatch.setattr(pc, "_WIN_K32", _FakeKernel32())
    monkeypatch.setattr(pc, "_WIN_K32_TRIED", True)
    monkeypatch.setattr(
        ctypes, "get_last_error", lambda: state["last_error"], raising=False
    )

    assert pc.is_alive(4242) is True
    assert closed == [BIG_HANDLE]

    # Exited process (exit_code != STILL_ACTIVE) returns False and closes handle.
    state["exit_code"] = 0
    assert pc.is_alive(4242) is False
    assert closed == [BIG_HANDLE, BIG_HANDLE]

    # OpenProcess failure: ERROR_ACCESS_DENIED (5) means alive; invalid param (87) means dead.
    state["handle"] = 0
    state["last_error"] = 5
    assert pc.is_alive(4242) is True
    state["last_error"] = 87
    assert pc.is_alive(4242) is False

    # Out-of-range DWORD pid must not wrap around modulo 2**32.
    state["handle"] = BIG_HANDLE
    state["exit_code"] = 259
    assert pc.is_alive(0x1_0000_0004) is False


def test_is_alive_never_raises_and_rejects_bool_and_malformed_pids():
    assert pc.is_alive(True) is False
    assert pc.is_alive(False) is False
    assert pc.is_alive("not-a-pid") is False
    assert pc.is_alive(float("nan")) is False
    assert pc.is_alive(float("inf")) is False
    assert pc.is_alive(12.5) is False


@pytest.mark.parametrize("bad_handle", [0, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF])
def test_win_all_procs_does_not_close_invalid_handle_value(
    monkeypatch, bad_handle
):
    """When CreateToolhelp32Snapshot fails and returns INVALID_HANDLE_VALUE,
    _win_all_procs must return [] without passing that sentinel to CloseHandle."""
    closed = []

    class _FakeKernel32:
        def CreateToolhelp32Snapshot(self, flags, pid):
            return bad_handle

        def CloseHandle(self, handle):
            closed.append(handle)
            return 1

    monkeypatch.setattr(pc, "_IS_WINDOWS", True)
    monkeypatch.setattr(pc, "_WIN_K32", _FakeKernel32())
    monkeypatch.setattr(pc, "_WIN_K32_TRIED", True)

    assert pc._win_all_procs() == []
    assert closed == []


def test_win_all_procs_closes_valid_snapshot_handle(monkeypatch):
    """A valid snapshot handle is still closed when Process32FirstW finishes."""
    closed = []
    valid_handle = 0x1_0000_1234

    class _FakeKernel32:
        def CreateToolhelp32Snapshot(self, flags, pid):
            return valid_handle

        def Process32FirstW(self, snap, entry_ptr):
            return 0

        def CloseHandle(self, handle):
            closed.append(handle)
            return 1

    monkeypatch.setattr(pc, "_IS_WINDOWS", True)
    monkeypatch.setattr(pc, "_WIN_K32", _FakeKernel32())
    monkeypatch.setattr(pc, "_WIN_K32_TRIED", True)

    assert pc._win_all_procs() == []
    assert closed == [valid_handle]
