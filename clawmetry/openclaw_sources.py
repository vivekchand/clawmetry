"""Native OpenClaw sources and reversible per-agent storage identities."""
from __future__ import annotations

import json
from pathlib import Path
from threading import RLock
from urllib.parse import quote, unquote

PREFIX = "openclaw-agent~"
_INDEX_CACHE = {}
_MIRROR_LOCK = RLock()


def session_id(agent: str, native_id: str) -> str:
    if not isinstance(agent, str) or not isinstance(native_id, str) or not native_id:
        return ""
    if agent == "main":
        return native_id
    return PREFIX + quote(agent, safe="").replace("~", "%7E") + "~" + quote(native_id, safe="").replace("~", "%7E")


def native_identity(value: str) -> tuple[str, str]:
    if not value.startswith(PREFIX):
        return "main", value
    rest = value[len(PREFIX):]
    agent, sep, native = rest.partition("~")
    if not sep or not agent or not native:
        raise ValueError("Invalid OpenClaw session identity")
    agent, native = unquote(agent), unquote(native)
    if any(v in ("", ".", "..") or "/" in v or "\\" in v or "\0" in v
           for v in (agent, native)):
        raise ValueError("Invalid OpenClaw session identity")
    return agent, native


def discover(root, legacy, state=None):
    """Return every legacy/mirrored source; only a daemon state permits writes."""
    from clawmetry import openclaw_sqlite as mirror
    root = Path(root)
    agents = {"main"}
    try:
        agents.update(p.name for p in (root / "agents").iterdir()
                      if p.is_dir() and not p.is_symlink() and not p.name.startswith("."))
    except OSError:
        pass
    agents = sorted(agents, key=lambda a: (a != "main", a))
    # Rotate mirror work so a busy agent cannot monopolize every bounded pass.
    turn = int((state or {}).get("openclaw_mirror_turn", 0)) % len(agents)
    ordered = agents[turn:] + agents[:turn]
    if state is not None:
        import time
        budget = {"rows": mirror.MAX_ROWS_PER_PASS, "bytes": mirror.MAX_BYTES_PER_PASS,
                  "deadline": time.monotonic() + mirror.MAX_SECONDS_PER_PASS,
                  "complete": True}
        from clawmetry.openclaw_mirror_privacy import migrate_legacy_caches
        with _MIRROR_LOCK:
            migrate_legacy_caches(mirror.mirror_root(), state, budget)
        for agent in ordered:
            if budget["rows"] <= 0 or time.monotonic() >= budget["deadline"]:
                break
            if mirror.has_transcript_store(root, agent):
                with _MIRROR_LOCK:
                    mirror.sync_mirror(root, state, agent, budget=budget)
        state["openclaw_mirror_turn"] = (turn + 1) % len(agents)
    out = []
    seen = set()
    for agent in agents:
        paths = [Path(legacy) if agent == "main" else root / "agents" / agent / "sessions",
                 mirror.mirror_sessions_dir(agent, root)]
        for directory in paths:
            key = str(directory.resolve())
            if key not in seen and directory.is_dir():
                seen.add(key)
                out.append({"directory": str(directory), "agent": agent, "key": key,
                            "kind": "legacy" if directory == paths[0] else "sqlite"})
    return out


def read_index(source):
    try:
        path = Path(source["directory"]) / "sessions.json"
        stat = path.stat()
        stamp = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
        key = str(path)
        cached = _INDEX_CACHE.get(key)
        if cached and cached[0] == stamp:
            source["index_partial"] = bool(cached[2])
            return cached[1]
        data = json.loads(path.read_text(encoding="utf-8"))
        data = data if isinstance(data, dict) else {}
        if "clawmetry.index_coverage" in data:
            source["index_partial"] = True
            data = {key: value for key, value in data.items() if key != "clawmetry.index_coverage"}
        if len(_INDEX_CACHE) >= 128:
            _INDEX_CACHE.pop(next(iter(_INDEX_CACHE)))
        _INDEX_CACHE[key] = (stamp, data, source.get("index_partial", False))
        return data
    except (OSError, ValueError):
        return {}
