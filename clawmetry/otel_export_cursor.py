"""Durable position of the periodic OTLP exporter.

One entry per activation scope and endpoint, so a new collector starts from
the oldest retained event while an existing one continues where it stopped.
The position is the ``(created_at, id)`` of the last event a collector
accepted; :func:`save` is called only after a successful POST, which makes
delivery at-least-once across a crash or restart.

A missing or unreadable file means the destination has no position; the
exporter then starts from its bounded backfill window. Span ids are
deterministic, so re-sending carries the same ids.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from datetime import datetime, timezone
from typing import Optional, Tuple

_lock = threading.Lock()
START: Tuple[int, str] = (0, "")


def path() -> str:
    home = os.environ.get("CLAWMETRY_HOME") or os.path.join(
        os.path.expanduser("~"), ".clawmetry")
    return os.path.join(home, "otel_export_cursor.json")


def key(scope: str, endpoint: str, store: str = "") -> str:
    """Identify one destination of one store without storing its URL (it can
    hold a token). A changed URL, scope or store path is a new destination."""
    return hashlib.sha256(f"{scope}\n{endpoint}\n{store}".encode()).hexdigest()[:16]


def _read() -> dict:
    try:
        with open(path(), "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def load(cursor_key: str) -> Optional[Tuple[int, str]]:
    """The saved position, or None when this destination has none yet."""
    entry = _read().get(cursor_key)
    if not isinstance(entry, dict):
        return None
    created_at, event_id = entry.get("created_at"), entry.get("id")
    if isinstance(created_at, bool) or not isinstance(created_at, int) or created_at < 0:
        return None
    if not isinstance(event_id, str):
        return None
    return (created_at, event_id)


def save(cursor_key: str, position: Tuple[int, str]) -> bool:
    """Atomically record ``position``. False when it could not be written."""
    with _lock:
        try:
            data = _read()
            data[cursor_key] = {
                "created_at": int(position[0]), "id": str(position[1]),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            target = path()
            os.makedirs(os.path.dirname(target), exist_ok=True)
            scratch = f"{target}.{os.getpid()}.tmp"
            with open(scratch, "w", encoding="utf-8") as handle:
                json.dump(data, handle, separators=(",", ":"))
            os.replace(scratch, target)
            return True
        except (OSError, TypeError, ValueError):
            return False
