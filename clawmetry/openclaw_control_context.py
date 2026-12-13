"""Bind existing native control commands to the observed OpenClaw state."""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

REFUSAL_MESSAGE = (
    "ClawMetry cannot confirm that this command targets the observed "
    "OpenClaw profile. No command was sent. Check the native state, "
    "configuration and gateway settings on this machine."
)
_last_result_warning = None


def _unavailable_result():
    global _last_result_warning
    now = time.monotonic()
    if _last_result_warning is None or now - _last_result_warning >= 60:
        _last_result_warning = now
        logging.getLogger(__name__).warning("Native command result content was unavailable")
    return None, True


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
        raise UnqualifiedControlContext(REFUSAL_MESSAGE) from None
    env["OPENCLAW_STATE_DIR"] = str(root)
    env["OPENCLAW_CONFIG_PATH"] = str(config)
    return str(root), env


def public_cli_result(stdout):
    """Keep command status separate from a bounded, privacy-safe JSON result.

    Raw stdout/stderr is never a response field. A scanner failure withholds
    result content without inventing a failed native command.
    """
    try:
        from clawmetry.replay_store import (
            MARKER,
            ROW_BYTES,
            _json_structure_allowed,
            _sanitize_cell,
        )
        if not isinstance(stdout, str) or len(stdout) > ROW_BYTES:
            return _unavailable_result()
        candidate = stdout.strip()
        if not candidate:
            return None, False
        if not _json_structure_allowed(candidate):
            return _unavailable_result()
        try:
            parsed = json.loads(candidate)
        except ValueError:
            # Some official CLI versions put human lines around their JSON.
            import re
            match = re.search(r"(\{.*\}|\[.*\])", candidate, re.DOTALL)
            if not match:
                return _unavailable_result()
            candidate = match.group(1)
            if not _json_structure_allowed(candidate):
                return _unavailable_result()
            parsed = json.loads(candidate)
        safe = _sanitize_cell({"result": parsed})
        return safe.get("result"), MARKER in safe
    except Exception:  # noqa: BLE001 - scanning/parsing failure must withhold, never leak
        return _unavailable_result()
