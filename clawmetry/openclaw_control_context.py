"""Bind existing native control commands to the observed OpenClaw state."""
from __future__ import annotations

import os
from pathlib import Path


class UnqualifiedControlContext(ValueError):
    """The native command's profile cannot be bound to the observed data."""


def native_control_context(observed_root, environ=None):
    """Return a fixed root and copied environment, or refuse before dispatch.

    Explicit native path variables override profile defaults in OpenClaw.
    Conflicting paths and endpoint overrides cannot establish that the
    observed session belongs to the gateway receiving the command.
    """
    env = dict(os.environ if environ is None else environ)
    try:
        root = Path(observed_root).expanduser().resolve(strict=True)
        config = (root / "openclaw.json").resolve(strict=True)
        if not root.is_dir() or not config.is_file() or config.parent != root:
            raise ValueError("unqualified state")
        for key, expected in (("OPENCLAW_STATE_DIR", root),
                              ("OPENCLAW_CONFIG_PATH", config)):
            if (env.get(key, "").strip()
                    and Path(env[key]).expanduser().resolve(strict=True) != expected):
                raise ValueError("conflicting native path")
        if any(env.get(key, "").strip() for key in (
                "OPENCLAW_GATEWAY_URL", "OPENCLAW_GATEWAY_PORT")):
            raise ValueError("unqualified gateway override")
    except (OSError, RuntimeError, TypeError, ValueError):
        # Never include paths, configuration, tokens or exception details.
        raise UnqualifiedControlContext(
            "ClawMetry cannot confirm that this command targets the observed "
            "OpenClaw profile. No command was sent. Check the native state, "
            "configuration and gateway settings on this machine."
        ) from None
    env["OPENCLAW_STATE_DIR"] = str(root)
    env["OPENCLAW_CONFIG_PATH"] = str(config)
    return str(root), env
