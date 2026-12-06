"""Tests for helpers/system.py — portable uptime replacement for `uptime -p`.

Covers the GNU/macOS portability fix from issue #1127.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

# Ensure the repo root (where helpers/ lives) is importable when pytest is
# invoked from anywhere.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from helpers import system as sys_helpers  # noqa: E402


def test_format_uptime_none():
    assert sys_helpers.format_uptime(None) == "unknown"


def test_format_uptime_less_than_minute():
    assert sys_helpers.format_uptime(0) == "up less than a minute"
    assert sys_helpers.format_uptime(45) == "up less than a minute"


def test_format_uptime_singular_plural():
    # Plural form must match GNU `uptime -p` so the dashboard JS keeps
    # working (it strips the leading "up ").
    assert sys_helpers.format_uptime(60) == "up 1 minute"
    assert sys_helpers.format_uptime(120) == "up 2 minutes"
    assert sys_helpers.format_uptime(3600) == "up 1 hour"
    assert sys_helpers.format_uptime(7200) == "up 2 hours"
    assert sys_helpers.format_uptime(86400) == "up 1 day"
    assert sys_helpers.format_uptime(2 * 86400) == "up 2 days"


def test_format_uptime_compound():
    # 1 day + 1 hour + 1 minute
    assert sys_helpers.format_uptime(86400 + 3600 + 60) == "up 1 day, 1 hour, 1 minute"
    # 3 days + 4 hours + 12 minutes
    secs = 3 * 86400 + 4 * 3600 + 12 * 60
    assert sys_helpers.format_uptime(secs) == "up 3 days, 4 hours, 12 minutes"


def test_format_uptime_starts_with_up():
    # Dashboard JS does .replace("up ", "") — every non-unknown response
    # must start with "up " for that to work.
    for s in [60, 120, 3700, 90061, 86400]:
        out = sys_helpers.format_uptime(s)
        assert out.startswith("up "), f"format_uptime({s}) = {out!r}"


def test_boot_time_is_plausible_on_this_host():
    """boot_time() should return a sane POSIX timestamp on the test host."""
    import time

    bt = sys_helpers.boot_time()
    # Test runner has to be running on some OS we support — if it returns
    # None we've regressed portability.
    assert bt is not None, "boot_time() returned None on this host"
    # Boot must be in the past and within the last decade.
    assert bt < time.time()
    assert bt > time.time() - (10 * 365 * 86400)


def test_uptime_seconds_matches_boot_time():
    import time

    bt = sys_helpers.boot_time()
    if bt is None:
        pytest.skip("boot_time unavailable on this host")
    expected = int(time.time() - bt)
    actual = sys_helpers.uptime_seconds()
    # Allow up to 2s drift between the two clock reads.
    assert abs(actual - expected) <= 2


def test_uptime_pretty_round_trip():
    """End-to-end: real host -> pretty string starting with 'up '."""
    out = sys_helpers.uptime_pretty()
    assert isinstance(out, str)
    # We don't expect "unknown" on a real test host (Linux/macOS/Win all
    # have a supported path), but if a future runner lacks all 4 backends
    # we should still degrade gracefully rather than crash.
    assert out == "unknown" or out.startswith("up ")


def _make_fake_kernel32(state):
    """Build a fake WinDLL('kernel32', use_last_error=True) capturing prototypes."""
    import ctypes

    class _Fn:
        def __init__(self, impl):
            self._impl = impl
            self.argtypes = None
            self.restype = None

        def __call__(self, *args):
            return self._impl(*args)

    class _FakeKernel32:
        def __init__(self, name, use_last_error=False):
            state["dlls"].append((name, use_last_error))
            self.GetTickCount64 = _Fn(self._tick64)
            self.GlobalMemoryStatusEx = _Fn(self._mem)
            self.GetSystemTimes = _Fn(self._times)

        def _tick64(self):
            val = state["tick_ms"]
            # Simulate ctypes default signed 32-bit c_int truncation when
            # restype was not explicitly declared as c_uint64.
            if self.GetTickCount64.restype is not ctypes.c_uint64:
                return ctypes.c_int32(val).value
            return val

        def _mem(self, ptr):
            if not state["mem_ok"]:
                return 0
            st = ptr._obj
            assert st.dwLength == ctypes.sizeof(sys_helpers._MEMORYSTATUSEX)
            st.ullTotalPhys = state["total_phys"]
            st.ullAvailPhys = state["avail_phys"]
            return 1

        def _times(self, idle_p, kern_p, user_p):
            if not state["times_ok"]:
                return 0
            idle_val, kern_val, user_val = state["times_queue"].pop(0)
            for ptr, val in ((idle_p, idle_val), (kern_p, kern_val), (user_p, user_val)):
                ft = ptr._obj
                ft.dwLowDateTime = val & 0xFFFFFFFF
                ft.dwHighDateTime = (val >> 32) & 0xFFFFFFFF
            return 1

    created = []

    def _factory(name, use_last_error=False):
        dll = _FakeKernel32(name, use_last_error=use_last_error)
        created.append(dll)
        return dll

    return _factory, created


def test_windows_kernel32_declares_prototypes_and_handles_64bit_uptime(monkeypatch):
    """Win64 GetTickCount64 must declare c_uint64 restype on a private WinDLL
    so uptimes past 24.85 days (> 2^31 ms) and 49.7 days (> 2^32 ms) never
    overflow signed 32-bit c_int."""
    import ctypes
    from ctypes import wintypes

    # 60 days in ms > 2^32 (overflows both signed and unsigned 32-bit).
    sixty_days_ms = 60 * 86400 * 1000
    state = {
        "dlls": [],
        "tick_ms": sixty_days_ms,
        "mem_ok": True,
        "total_phys": 16 * (1024 ** 3),
        "avail_phys": 4 * (1024 ** 3),
        "times_ok": True,
        "times_queue": [],
    }
    factory, created = _make_fake_kernel32(state)

    monkeypatch.setitem(sys.modules, "psutil", None)
    monkeypatch.setattr(sys_helpers.sys, "platform", "win32")
    monkeypatch.setattr(sys_helpers, "_is_windows", lambda: True)
    monkeypatch.setattr(sys_helpers, "_WIN_K32", None)
    monkeypatch.setattr(sys_helpers, "_WIN_K32_TRIED", False)
    monkeypatch.setattr(ctypes, "WinDLL", factory, raising=False)
    monkeypatch.setattr(sys_helpers.time, "time", lambda: 1_800_000_000.0)

    bt = sys_helpers.boot_time()
    assert bt == pytest.approx(1_800_000_000.0 - 60 * 86400)
    assert sys_helpers.uptime_seconds() == 60 * 86400
    assert sys_helpers.uptime_pretty() == "up 60 days"

    assert state["dlls"] == [("kernel32", True)]
    assert len(created) == 1
    k = created[0]
    assert k.GetTickCount64.argtypes == []
    assert k.GetTickCount64.restype is ctypes.c_uint64
    assert k.GlobalMemoryStatusEx.argtypes == [
        ctypes.POINTER(sys_helpers._MEMORYSTATUSEX)
    ]
    assert k.GlobalMemoryStatusEx.restype is wintypes.BOOL
    assert k.GetSystemTimes.argtypes == [
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
    ]
    assert k.GetSystemTimes.restype is wintypes.BOOL


def test_windows_memory_usage_and_cpu_percent_use_prototyped_kernel32(monkeypatch):
    """Windows memory_usage() guards zero/inverted totals and cpu_percent()
    reads 64-bit FILETIME high+low halves via prototyped GetSystemTimes."""
    import ctypes

    base = 1 << 35  # forces non-zero dwHighDateTime
    state = {
        "dlls": [],
        "tick_ms": 1000,
        "mem_ok": True,
        "total_phys": 8 * (1024 ** 3),
        "avail_phys": 2 * (1024 ** 3),
        "times_ok": True,
        "times_queue": [
            # Poll 1: idle=base+1000, kernel=base+1300 (incl idle), user=base+200 -> busy=base+500
            (base + 1000, base + 1300, base + 200),
            # Poll 2: d_idle=400, d_kernel=700, d_user=300 -> d_busy=600, total=1000 -> 60.0%
            (base + 1400, base + 2000, base + 500),
        ],
    }
    factory, _ = _make_fake_kernel32(state)

    monkeypatch.setitem(sys.modules, "psutil", None)
    monkeypatch.setattr(sys_helpers.sys, "platform", "win32")
    monkeypatch.setattr(sys_helpers, "_is_windows", lambda: True)
    monkeypatch.setattr(sys_helpers, "_WIN_K32", None)
    monkeypatch.setattr(sys_helpers, "_WIN_K32_TRIED", False)
    monkeypatch.setattr(sys_helpers, "_cpu_prev", None)
    monkeypatch.setattr(ctypes, "WinDLL", factory, raising=False)

    mem = sys_helpers.memory_usage()
    assert mem == {
        "total_mb": 8192,
        "used_mb": 6144,
        "available_mb": 2048,
        "pct": 75.0,
    }

    # Zero total returns None (consistent with Linux/macOS branches).
    state["total_phys"] = 0
    assert sys_helpers.memory_usage() is None

    # Avail > total clamps used to 0 instead of returning negative percentages.
    state["total_phys"] = 4 * (1024 ** 3)
    state["avail_phys"] = 5 * (1024 ** 3)
    clamped = sys_helpers.memory_usage()
    assert clamped["used_mb"] == 0
    assert clamped["pct"] == 0.0

    # CPU delta across 64-bit FILETIME counters.
    assert sys_helpers.cpu_percent() is None  # first call primes sample
    assert sys_helpers.cpu_percent() == 60.0

    # Failure returns None cleanly and reuses the single cached WinDLL handle.
    state["times_ok"] = False
    assert sys_helpers.cpu_percent() is None
    assert len(state["dlls"]) == 1


def test_sync_total_ram_gb_windows_uses_private_prototyped_windll(monkeypatch):
    """sync._total_ram_gb() on Windows must use a private prototyped WinDLL
    with explicit GlobalMemoryStatusEx argtypes/restype and check the BOOL
    return value (never touching ctypes.windll.kernel32)."""
    import ctypes
    from ctypes import wintypes

    import clawmetry.sync as sync

    state = {"ok": True, "total_phys": 16 * (1024 ** 3), "dlls": []}

    class _Fn:
        def __init__(self):
            self.argtypes = None
            self.restype = None

        def __call__(self, ptr):
            assert self.argtypes is not None and len(self.argtypes) == 1
            assert self.restype is wintypes.BOOL
            expected_struct = self.argtypes[0]._type_
            st = ptr._obj
            assert isinstance(st, expected_struct)
            assert st.dwLength == ctypes.sizeof(expected_struct) == 64
            if not state["ok"]:
                return 0
            st.ullTotalPhys = state["total_phys"]
            return 1

    class _FakeKernel32:
        def __init__(self, name, use_last_error=False):
            state["dlls"].append((name, use_last_error))
            self.GlobalMemoryStatusEx = _Fn()

    monkeypatch.setattr(sync.platform, "system", lambda: "Windows")
    monkeypatch.setattr(sync, "_WIN_RAM_K32", None)
    monkeypatch.setattr(ctypes, "WinDLL", _FakeKernel32, raising=False)
    monkeypatch.setattr(ctypes, "windll", None, raising=False)

    assert sync._total_ram_gb() == 16.0
    assert sync._total_ram_gb() == 16.0
    assert state["dlls"] == [("kernel32", True)]

    state["ok"] = False
    assert sync._total_ram_gb() == 0.0

    state["ok"] = True
    state["total_phys"] = 0
    assert sync._total_ram_gb() == 0.0
