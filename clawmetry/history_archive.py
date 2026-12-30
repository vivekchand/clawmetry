"""Preserve local session files independently of ingestion and cloud sync."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import stat
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger(__name__)
_next_check = 0.0


def _root(data_dir):
    if data_dir is None:
        from clawmetry.local_store import DB_PATH
        data_dir = DB_PATH.parent
    return Path(data_dir).absolute() / "history-archive"


def _claude():
    yield Path(os.getenv("CLAUDE_CONFIG_DIR") or "~/.claude").expanduser() / "projects", Path()


def _codex():
    yield Path(os.getenv("CODEX_HOME") or "~/.codex").expanduser() / "sessions", Path()


def _openclaw():
    from clawmetry.openclaw_sqlite import mirror_sessions_dir

    home = Path(os.getenv("CLAWMETRY_OPENCLAW_DIR") or "~/.openclaw").expanduser()
    yield home / "agents", Path("agents")
    # Read any existing SQLite transcript mirror without refreshing it.
    yield mirror_sessions_dir().parents[1], Path("mirror/agents")


_SOURCES = {"claude_code": _claude, "codex": _codex, "openclaw": _openclaw}


def _discover(runtime, base, archive, skip):
    def inaccessible(error):
        if not isinstance(error, FileNotFoundError) or Path(error.filename) != base:
            skip(type(error).__name__)

    for directory, dirs, names in os.walk(base, onerror=inaccessible):
        folder = Path(directory)
        parts = folder.relative_to(base).parts
        if runtime == "openclaw" and len(parts) == 1:
            dirs[:] = [d for d in dirs if d == "sessions"]
        for name in dirs[:]:
            child = folder / name
            if child == archive or child.is_symlink():
                dirs.remove(name)
                if child != archive:
                    skip("directory_symlink")
        if runtime == "openclaw" and len(parts) < 2:
            continue
        for name in names:
            if name.endswith(".jsonl"):
                yield folder / name


@contextmanager
def _atomic(path):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            yield stream
            stream.close()
            tmp.replace(path)
        finally:
            stream.close()
            tmp.unlink(missing_ok=True)


def _digest(stream, output=None):
    digest = hashlib.sha256()
    while chunk := stream.read(1024 * 1024):
        digest.update(chunk)
        if output is not None:
            output.write(chunk)
    return digest.hexdigest()


def _save(source, base, target, root, records, now):
    resolved = source.resolve(strict=True)
    if base.resolve() not in resolved.parents:
        raise ValueError("outside_root")
    if not stat.S_ISREG(resolved.stat().st_mode):
        raise ValueError("non_regular")
    key = str(target.relative_to(root))
    previous = records.get(key, {})
    parent = root
    for part in target.relative_to(root).parts[:-1]:
        parent /= part
        if parent.is_symlink():
            raise ValueError("archive_symlink")
        parent.mkdir(mode=0o700, exist_ok=True)
    if target.is_symlink():
        raise ValueError("archive_symlink")

    with resolved.open("rb") as stream:
        info = os.fstat(stream.fileno())
        current = (previous.get("size") == info.st_size and target.is_file()
                   and target.stat().st_size == info.st_size
                   and _digest(stream) == previous.get("sha256"))
        if current:
            digest = previous["sha256"]
            outcome = "already_current"
        else:
            stream.seek(0)
            with _atomic(target) as output:
                digest = _digest(stream, output)
                after = source.stat()
                if (not os.path.samestat(info, after) or output.tell() != after.st_size
                        or info.st_mtime_ns != after.st_mtime_ns):
                    raise ValueError("source_changed")
            outcome = "updated" if previous else "copied"
    records[key] = dict(source_path=str(source), archive_path=str(target),
                        size=info.st_size, sha256=digest, source_mtime=info.st_mtime,
                        first_archived_at=previous.get("first_archived_at", now),
                        last_seen_at=now)
    return outcome


def _read(root):
    path = root / "manifest.json"
    if root.is_symlink() or path.is_symlink():
        raise ValueError("archive_symlink")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def archive_history(data_dir=None) -> dict:
    """Copy new and changed sessions. Keep records for pruned originals."""
    root = _root(data_dir)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Keep the lock on a separate inode because we replace the manifest.
    # Closing the handle releases the lock, including after a process exit.
    lock = root / ".archive.lock"
    if root.is_symlink() or lock.is_symlink():
        raise ValueError("archive_symlink")
    with lock.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _archive(root)


def _archive(root):
    records = _read(root)
    now = datetime.now(timezone.utc).isoformat()
    summary = dict(discovered=0, copied=0, updated=0, already_current=0,
                   skipped=0, skip_reasons={})

    def skip(reason):
        summary["skipped"] += 1
        reasons = summary["skip_reasons"]
        reasons[reason] = reasons.get(reason, 0) + 1

    for runtime, locations in _SOURCES.items():
        try:
            for base, prefix in locations():
                base = base.absolute()
                for source in _discover(runtime, base, root, skip):
                    summary["discovered"] += 1
                    target = root / runtime / prefix / source.relative_to(base)
                    try:
                        summary[_save(source, base, target, root, records, now)] += 1
                    except ValueError as error:
                        skip(str(error))
                    except (OSError, RuntimeError) as error:
                        skip(type(error).__name__)
        except (OSError, RuntimeError) as error:
            skip(type(error).__name__)
    with _atomic(root / "manifest.json") as output:
        output.write(json.dumps(records, sort_keys=True).encode())
    return summary


def archive_status(data_dir=None) -> dict:
    """Report coverage by runtime, with source times in Unix seconds."""
    root = _root(data_dir)
    result = {name: dict(files=0, bytes=0, oldest_mtime=None, newest_mtime=None)
              for name in _SOURCES}
    for key, entry in _read(root).items():
        path = Path(key)
        if path.parts[0] not in result or not (root / path).is_file():
            continue
        row = result[path.parts[0]]
        stamp = entry["source_mtime"]
        row["oldest_mtime"] = min(row["oldest_mtime"], stamp) if row["files"] else stamp
        row["newest_mtime"] = max(row["newest_mtime"], stamp) if row["files"] else stamp
        row["files"] += 1
        row["bytes"] += entry["size"]
    return result


def archive_if_due():
    """Run synchronously at startup and at most once per hour thereafter."""
    global _next_check
    try:
        now = time.monotonic()
        if now >= _next_check:
            _next_check = now + 3600
            summary = archive_history()
            log.log(logging.WARNING if summary["skipped"] else logging.INFO,
                    "History archive %s", summary)
    except Exception as error:
        log.warning("Cannot archive session history. %s", error)
