"""Startup-pinned core compatibility, independent of newer disk metadata.

This is a compatibility receipt, not a license, runtime installation proof,
process-control qualification or cryptographic source authentication.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

CONTRACTS = ("core-startup/1",)
SOURCE_BYTES = 8 * 1024 * 1024
_VERSION = re.compile(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,9}(?:\.[0-9]{1,6})?\Z")


def _signature(path):
    stat = path.stat()
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


def _valid(receipt):
    return (isinstance(receipt, tuple) and len(receipt) == 5
            and type(receipt[0]) is int and receipt[0] == 1
            and isinstance(receipt[1], str) and _VERSION.fullmatch(receipt[1]) is not None
            and isinstance(receipt[2], tuple) and receipt[2] == CONTRACTS
            and receipt[3] == "ready" and isinstance(receipt[4], tuple)
            and len(receipt[4]) == 3 and all(type(value) is int for value in receipt[4]))


def _unknown():
    return (1, "", (), "restart_required", None)


def _active_source_matches(module, path):
    """Only a complete currently executing canonical core initializer qualifies.

    Compile compares code objects without executing any compiled source. The
    caller checks the canonical origin first; this never reads arbitrary app
    files or request content. Frames are never retained in the receipt.
    """
    frame = sys._getframe()
    try:
        for _ in range(128):
            if frame is None:
                return False
            if frame.f_globals is vars(module) and frame.f_code.co_name == "<module>":
                before = _signature(path)
                if before[2] > SOURCE_BYTES:
                    return False
                with path.open("rb") as source:
                    raw = source.read(SOURCE_BYTES + 1)
                if len(raw) > SOURCE_BYTES or len(raw) != before[2] or _signature(path) != before:
                    return False
                expected = compile(raw, frame.f_code.co_filename, "exec",
                                   dont_inherit=True, optimize=sys.flags.optimize)
                return frame.f_code == expected
            frame = frame.f_back
        return False
    except Exception:  # noqa: BLE001 - incompatible source must not break free core startup
        return False
    finally:
        del frame


def _canonical_module(module, path):
    origin = getattr(module, "__file__", None)
    return isinstance(origin, str) and len(origin) <= 4096 and Path(origin).resolve() == path


def _capture_startup(version, *, existing, initial_import, preloaded):
    """Called exclusively by the core package's initial code path.

    Late helper imports never call this or upgrade an old cached package.
    A valid prior receipt remains unchanged even when reload sees new files.
    """
    if existing is not None:
        return existing if _valid(existing) else _unknown()
    if (not initial_import or preloaded or not isinstance(version, str)
            or _VERSION.fullmatch(version) is None):
        return _unknown()
    try:
        package = sys.modules["clawmetry"]
        directory = Path(package.__file__).resolve().parent
        dashboard_path = directory.parent / "dashboard.py"
        before = _signature(dashboard_path)
        if before[2] > SOURCE_BYTES:
            return _unknown()
        for name, path in (("dashboard", dashboard_path),
                           ("clawmetry.sync", directory / "sync.py"),
                           ("__main__", dashboard_path),
                           ("__main__", directory / "sync.py")):
            module = sys.modules.get(name)
            if (module is not None and _canonical_module(module, path)
                    and not _active_source_matches(module, path)):
                return _unknown()
        if _signature(dashboard_path) != before:
            return _unknown()
        return (1, version, CONTRACTS, "ready", before)
    except Exception:  # noqa: BLE001 - unknown startup is explicitly unavailable
        return _unknown()


def loaded_core_identity():
    """Read the original receipt; never stamp from late imports or metadata.

    A changed version-source file requires restart, including during a core
    upgrade. Stat checks cannot grant newer capability or version claims.
    """
    unavailable = {"ready": False, "version": None, "contracts": (),
                   "reason": "core_update_and_restart_required"}
    try:
        package = sys.modules.get("clawmetry")
        receipt = vars(package).get("_CORE_STARTUP_IDENTITY")
        if not _valid(receipt):
            return unavailable
        dashboard_path = Path(package.__file__).resolve().parent.parent / "dashboard.py"
        if _signature(dashboard_path) != receipt[4]:
            return unavailable
        module = sys.modules.get("dashboard")
        if (module is not None and _canonical_module(module, dashboard_path)
                and getattr(module, "__version__", receipt[1]) != receipt[1]):
            return unavailable
        return {"ready": True, "version": receipt[1], "contracts": receipt[2], "reason": None}
    except Exception:  # noqa: BLE001 - callers must preserve observation on compatibility failure
        return unavailable
