"""ClawMetry — OpenClaw Observability Dashboard."""

import re as _re
import os as _os
import sys as _sys

_preloaded_core_modules = tuple(name for name in _sys.modules if name.startswith("clawmetry."))


# Read version directly from dashboard.py without importing it (avoids circular import)
def _read_version():
    try:
        db = _os.path.join(_os.path.dirname(_os.path.dirname(__file__)), "dashboard.py")
        with open(db, "r", encoding="utf-8") as f:
            for line in f:
                m = _re.match(r'^__version__\s*=\s*["\'](.+?)["\']', line)
                if m:
                    return m.group(1)
    except Exception:
        pass
    return "unknown"


__version__ = _read_version()

try:
    from clawmetry.core_identity import _capture_startup
    _CORE_STARTUP_IDENTITY = _capture_startup(
        __version__, existing=globals().get("_CORE_STARTUP_IDENTITY"),
        initial_import=bool(getattr(__spec__, "_initializing", False)),
        preloaded=_preloaded_core_modules,
    )
except Exception:
    # Free observation remains usable if an interrupted update omitted a file.
    _CORE_STARTUP_IDENTITY = (1, "", (), "restart_required", None)
    import logging as _logging
    _logging.getLogger(__name__).warning(
        "Core compatibility is unavailable. Update ClawMetry and restart it."
    )
del _preloaded_core_modules


def _track_requested(environ=_os.environ) -> bool:
    """``CLAWMETRY_TRACK=1`` asks for the HTTP interceptor on package import."""
    truthy = ("1", "true", "yes")
    if str(environ.get("CLAWMETRY_NO_INTERCEPT", "")).strip().lower() in truthy:
        return False
    return str(environ.get("CLAWMETRY_TRACK", "")).strip().lower() in truthy


if _track_requested():
    try:
        from clawmetry import interceptor as _interceptor  # noqa: F401  (patches on import)
    except Exception:
        pass  # never break ``import clawmetry``


def main():
    """CLI entry point — delegates to dashboard.main()."""
    import sys
    import os

    _root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if _root not in sys.path:
        sys.path.insert(0, _root)
    from dashboard import main as _main

    _main()


__all__ = ["__version__", "main"]
