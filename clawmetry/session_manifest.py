"""Pin a frozen digital session directory and compare it with a trusted receipt."""
import hashlib
import hmac
import json
import os
import re
import stat
import unicodedata
from contextlib import contextmanager, ExitStack
from datetime import datetime, timezone
from pathlib import Path

FORMAT = "clawmetry-session-manifest/v1"
_DIGEST = re.compile("[0-9a-f]{64}")
_UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?Z")


class UnsafeEvidence(ValueError):
    """An inventory cannot safely represent this entry."""


class ReceiptError(ValueError):
    """The supplied receipt does not identify the pin."""


class InvalidPin(ValueError):
    """The receipt matched but the digital manifest is invalid."""


def _safe_path(path):
    if (not isinstance(path, str) or "\\" in path
            or any(unicodedata.category(c) in ("Cc", "Cs") for c in path)
            or any(p in ("", ".", "..") or re.match("[A-Za-z]:", p) for p in path.split("/"))):
        raise UnsafeEvidence(f"Unsafe session path {path!r}.")


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _check_type(info, directory, name):
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise UnsafeEvidence(f"Symbolic link or junction at {name!r}.")
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise NotADirectoryError(str(name))
    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise UnsafeEvidence(f"Special file or hard link at {name!r}.")


@contextmanager
def _directory(parent, name, expected=None):
    before = os.stat(name, dir_fd=parent, follow_symlinks=False)
    _check_type(before, True, name)
    if expected and _identity(expected) != _identity(before):
        raise OSError("The directory changed before inspection.")
    if os.open not in os.supports_dir_fd:
        # Platforms without directory descriptors require a trusted isolated copy.
        yield None
    else:
        fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            if not os.path.samestat(before, os.fstat(fd)):
                raise OSError("The directory changed before inspection.")
            yield fd
        finally:
            os.close(fd)
    if not os.path.samestat(before, os.stat(name, dir_fd=parent, follow_symlinks=False)):
        raise OSError("The directory changed during inspection.")


@contextmanager
def _root(path):
    # The operator-supplied root is trusted; walk from its canonical form.
    # Entries below it remain no-follow and identity-checked.
    path = Path(path).resolve()
    with ExitStack() as stack:
        base = Path(path.anchor or ".")
        fd = stack.enter_context(_directory(None, base))
        for part in path.parts[1 if path.anchor else 0:]:
            base /= part
            fd = stack.enter_context(_directory(fd, part if fd is not None else base))
        yield fd


def _read(parent, name, info, *, pin=False):
    _check_type(info, False, name)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(name, flags | getattr(os, "O_BINARY", 0), dir_fd=parent)
    with os.fdopen(fd, "rb") as stream:
        expected = _identity(info)
        if expected != _identity(os.fstat(fd)):
            raise OSError("The file changed before inspection.")
        digest = hashlib.sha256()
        data = bytearray()
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
            if pin:
                data.extend(chunk)
        if (stream.tell() != info.st_size or expected != _identity(os.fstat(fd))
                or expected != _identity(os.stat(name, dir_fd=parent, follow_symlinks=False))):
            raise OSError("The file changed during inspection.")
    return digest.hexdigest(), data


def _walk(parent, base, prefix):
    def snapshot():
        return _identity(os.fstat(parent) if parent is not None else base.lstat())

    before = snapshot()
    for part in sorted(os.listdir(parent if parent is not None else base)):
        path = prefix + part
        _safe_path(path)
        name = part if parent is not None else base / part
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if stat.S_ISDIR(info.st_mode):
            with _directory(parent, name, info) as child:
                yield from _walk(child, base / part, path + "/")
            continue
        try:
            sha, _ = _read(parent, name, info)
            state, size = "verified", info.st_size
        except OSError as exc:
            state = "missing" if isinstance(exc, FileNotFoundError) else "unchecked"
            sha = size = None
        yield dict(path=path, role="session_file", state=state, sha256=sha, size_bytes=size,
                   declared_sha256=None, declared_size_bytes=None)
    if snapshot() != before:
        raise OSError("The session directory changed during inspection.")


def inspect_directory(session_dir):
    """Return every file, including entries whose bytes could not be checked."""
    if not os.fspath(session_dir):
        raise ValueError("Supply a session directory.")
    with _root(session_dir) as fd:
        return sorted(_walk(fd, Path(session_dir), ""), key=lambda item: item["path"])


def _require(ok):
    if not ok:
        raise ValueError("Invalid digital session manifest.")


def _timestamp(value):
    _require(isinstance(value, str) and _UTC.fullmatch(value))
    datetime.fromisoformat(value[:19])


def _identifier(value):
    _require(isinstance(value, str) and value.strip())
    value.encode("utf-8")


def _manifest(session_id, metadata, pinned_at, files):
    _identifier(session_id)
    _timestamp(pinned_at)
    _require(isinstance(metadata, dict))
    for key, value in metadata.items():
        _require(key in ("agent_id", "task_id", "started_at", "ended_at"))
        (_identifier if key.endswith("_id") else _timestamp)(value)
    _require(isinstance(files, list))
    previous = ""
    for entry in files:
        _require(isinstance(entry, dict) and entry.keys() == {
            "path", "role", "state", "sha256", "size_bytes", "declared_sha256", "declared_size_bytes"})
        _safe_path(entry["path"])
        _require(previous < entry["path"] and entry["role"] == "session_file")
        previous = entry["path"]
        _require(entry["declared_sha256"] is None and entry["declared_size_bytes"] is None)
        _require(entry["state"] == "verified" and isinstance(entry["sha256"], str)
                 and _DIGEST.fullmatch(entry["sha256"]))
        _require(type(entry["size_bytes"]) is int and 0 <= entry["size_bytes"] < 2**53)
    return dict(format=FORMAT, source="directory", pinned_at=pinned_at,
                session=dict(kind="digital", session_id=session_id, site_ids=[], robot_ids=[],
                             metadata=metadata.copy()),
                checks=dict(chain="na", signature="na", files="pass"), files=files, records=[],
                chain_head=None, journal_sha256=None, bundle_manifest_sha256=None,
                bundle_signature_sha256=None)


def build_pin(session_dir, session_id, metadata=None, pinned_at=None):
    if pinned_at is None:
        pinned_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    files = inspect_directory(session_dir)
    for entry in files:
        if entry["state"] != "verified":
            raise OSError(f"Cannot read session file {entry['path']!r}.")
    return _manifest(session_id, {} if metadata is None else metadata, pinned_at, files)


def _pin_bytes(pin):
    try:
        session = pin["session"]
        expected = _manifest(session["session_id"], session["metadata"], pin["pinned_at"], pin["files"])
    except (TypeError, KeyError) as exc:
        raise ValueError("Invalid digital session manifest.") from exc
    _require(pin == expected)
    return json.dumps(pin, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode() + b"\n"


def write_pin(pin, out_path):
    """Create a new pin outside the session directory and return its receipt."""
    data = _pin_bytes(pin)
    path = Path(out_path)
    with _root(path.parent) as parent:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        fd = os.open(path.name if parent is not None else path, flags, 0o600, dir_fd=parent)
        with os.fdopen(fd, "wb") as stream:
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(fd)
    return hashlib.sha256(data).hexdigest()


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate key in session manifest.")
    return result


def load_pin(path, expected_receipt):
    if not isinstance(expected_receipt, str) or not _DIGEST.fullmatch(expected_receipt):
        raise ReceiptError("Invalid SHA-256 receipt.")
    path = Path(path)
    with _root(path.parent) as parent:
        name = path.name if parent is not None else path
        digest, data = _read(parent, name, os.stat(name, dir_fd=parent, follow_symlinks=False), pin=True)
    if not hmac.compare_digest(digest, expected_receipt):
        raise ReceiptError("The receipt does not match the pin.")
    try:
        pin = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
        _require(_pin_bytes(pin) == data)
    except (ValueError, RecursionError) as exc:
        raise InvalidPin("Invalid digital session manifest.") from exc
    return pin


def diff_pins(pin, current):
    """Compare a validated pin with an inventory or another digital manifest."""
    session = pin["session"]
    old = session["metadata"]
    metadata = None
    if isinstance(current, dict):
        other = current["session"]
        if any(session[k] != other[k] for k in ("kind", "session_id")):
            raise ValueError("Incompatible sessions.")
        new = other["metadata"]
        metadata = [dict(field="session.metadata." + k, before=old.get(k), after=new.get(k))
                    for k in sorted(old.keys() | new.keys()) if old.get(k) != new.get(k)]
        current = current["files"]
    before = {f["path"]: f for f in pin["files"]}
    after = {f["path"]: f for f in current}
    _require(len(after) == len(current))
    files = dict(added=[], removed=[], changed=[], missing=[], unchecked=[])
    for path in sorted(before.keys() | after.keys()):
        left, right = before.get(path), after.get(path)
        pair = dict(path=path, before=left, after=right)
        if right is None:
            files["removed"].append(pair)
            continue
        if right["state"] != "verified":
            files["missing" if right["state"] == "missing" else "unchecked"].append(pair)
        if left is None:
            files["added"].append(pair)
        elif right["state"] == "verified" and left != right:
            files["changed"].append(pair)
    changed = any(files[k] for k in ("added", "removed", "changed"))
    incomplete = bool(files["missing"] or files["unchecked"])
    verdict = "changed" if changed or metadata else "incomplete" if incomplete else "intact"
    first = "files" if changed or files["missing"] else "metadata" if metadata else None
    return dict(files=files, metadata=metadata, verdict=verdict,
                first_difference=location(first) if first else None)


def location(code):
    return dict(code=code, position=None, line=None, seq=None, before_id=None, after_id=None)
