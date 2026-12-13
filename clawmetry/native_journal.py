"""Bounded native-journal checkpoints and timestamp normalization."""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone

ANCHOR_BYTES = 4096
MAX_RECORD_BYTES = 1024 * 1024
MAX_PAGE_BYTES = 4 * 1024 * 1024


def instant(value):
    """Native seconds, milliseconds, and ISO timestamps as a UTC instant."""
    try:
        if isinstance(value, bool) or value is None:
            return None
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value / (1000.0 if abs(value) >= 10**11 else 1.0), timezone.utc)
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return (parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed).astimezone(timezone.utc)
    except (ValueError, TypeError, OSError, OverflowError):
        return None


def _checkpoint_stream(stream, offset):
    import os
    position = stream.tell()
    stat = os.fstat(stream.fileno())
    if offset < 0 or offset > stat.st_size:
        raise ValueError("Native journal boundary is outside the source")
    width = min(offset, ANCHOR_BYTES)
    stream.seek(0)
    prefix = stream.read(width)
    stream.seek(offset - width)
    boundary = stream.read(width)
    stream.seek(position)
    return {"device": stat.st_dev, "inode": stat.st_ino, "offset": offset,
            "prefix": hashlib.sha256(prefix).hexdigest(),
            "boundary": hashlib.sha256(boundary).hexdigest()}


def checkpoint(path, offset):
    """Bind a committed boundary to bounded prefix and boundary content."""
    with open(path, "rb") as stream:
        return _checkpoint_stream(stream, offset)


def matches(path, saved, offset):
    if not saved:
        return offset == 0
    try:
        return checkpoint(path, offset) == {key: saved.get(key) for key in (
            "device", "inode", "offset", "prefix", "boundary")}
    except (OSError, ValueError):
        return False


def read_page(path, saved, *, records, byte_limit=MAX_PAGE_BYTES):
    """Read bounded complete records; retain explicit oversized coverage.

    Oversized bodies stay in their native source. A bounded scan can pass
    their boundary without inventing an event or pretending its payload was
    ingested. Its versioned locator/content evidence remains retryable.
    """
    import json
    import struct
    state = dict(saved or {})
    offset = int(state.get("offset", 0))
    generation = int(state.get("generation", 0))
    scan = dict(state.get("scan") or {})
    valid = matches(path, state.get("anchor"), offset)
    if scan:
        valid = valid and matches(path, scan.get("anchor"), int(scan["position"]))
    abandoned = None
    if not valid and scan:
        abandoned = {"version": 1, "generation": generation, "start": scan["start"],
            "end": scan["position"], "digest": scan["digest"],
            "digest_algorithm": "sha256-chunk-chain-v1", "status": "withheld",
            "reason": "native_source_changed_before_record_completed",
            "identity_verified": False, "payload_complete": False}
    if not valid:
        offset, scan = 0, {}
        generation += 1
    result, coverage, positions = [], ([abandoned] if abandoned else []), []
    record_no = int(state.get("record_no", 0)) if valid else 0
    used = completed = 0
    chunk_bytes = 64 * 1024
    with open(path, "rb") as stream:
        import os
        size_before = os.fstat(stream.fileno()).st_size
        origin = _checkpoint_stream(stream, size_before)
        changed_fd = valid and state.get("anchor") and _checkpoint_stream(stream, offset) != state["anchor"]
        if valid and scan:
            changed_fd = changed_fd or _checkpoint_stream(stream, int(scan["position"])) != scan.get("anchor")
        if changed_fd:
            offset, scan = 0, {}
            generation += 1
            record_no = 0
        stream.seek(int(scan.get("position", offset)))
        while completed < records and used < byte_limit:
            if scan:
                if byte_limit - used < chunk_bytes:
                    break
                position = stream.tell()
                raw = stream.readline(chunk_bytes)
                if not raw or (len(raw) < chunk_bytes and not raw.endswith(b"\n")):
                    break  # keep a torn final fragment outside the checkpoint
                used += len(raw)
                previous = bytes.fromhex(scan["digest"])
                scan["digest"] = hashlib.sha256(previous + struct.pack(">QQ", position, len(raw)) + hashlib.sha256(raw).digest()).hexdigest()
                scan["position"] = stream.tell()
                scan["anchor"] = _checkpoint_stream(stream, stream.tell())
                if not raw.endswith(b"\n"):
                    continue
                offset = stream.tell()
                coverage.append({"version": 1, "generation": generation,
                    "start": scan["start"], "end": offset,
                    "digest": scan["digest"], "digest_algorithm": "sha256-chunk-chain-v1",
                    "first_chunk_bytes": scan["first_chunk_bytes"], "chunk_bytes": chunk_bytes,
                    "status": "withheld", "reason": "native_record_exceeds_decode_budget",
                    "identity_verified": False, "payload_complete": False})
                scan = {}
                completed += 1
                continue
            if byte_limit - used < MAX_RECORD_BYTES + 1:
                break
            start = stream.tell()
            raw = stream.readline(MAX_RECORD_BYTES + 1)
            if not raw:
                break
            used += len(raw)
            if not raw.endswith(b"\n"):
                if len(raw) <= MAX_RECORD_BYTES:
                    break  # a normal torn record is retried in full
                scan = {"start": start, "position": stream.tell(),
                        "digest": hashlib.sha256(bytes(32) + struct.pack(">QQ", start, len(raw)) + hashlib.sha256(raw).digest()).hexdigest(),
                        "first_chunk_bytes": len(raw), "anchor": _checkpoint_stream(stream, stream.tell())}
                continue
            completed += 1
            offset = stream.tell()
            try:
                obj = json.loads(raw)
            except (ValueError, UnicodeError, RecursionError):
                obj = None
            if isinstance(obj, dict) and obj.get("type") == "clawmetry.source.withheld":
                original = obj.get("clawmetry.source_coverage") or {}
                coverage.append({"version": 1, "generation": generation, "start": start, "end": offset,
                    "status": "withheld", "reason": "legacy_cache_payload_withheld",
                    "original_locator": original, "identity_verified": False, "payload_complete": False})
            elif isinstance(obj, dict):
                result.append(obj)
                positions.append({"start": start, "end": offset, "record_no": record_no + completed})
            elif raw.strip():
                coverage.append({"version": 1, "generation": generation,
                    "start": start, "end": offset, "status": "malformed",
                    "digest": hashlib.sha256(raw).hexdigest(), "digest_algorithm": "sha256",
                    "identity_verified": False, "payload_complete": False})
        if _checkpoint_stream(stream, size_before) != origin:
            raise RuntimeError("Native journal changed during bounded read")
        final_anchor = _checkpoint_stream(stream, offset)
    state.update(offset=offset, generation=generation, record_no=record_no + completed,
                 anchor=final_anchor)
    if scan:
        state["scan"] = scan
    else:
        state.pop("scan", None)
    return {"records": result, "positions": positions, "coverage": coverage, "cursor": state,
            "bytes_read": used, "records_read": completed}
