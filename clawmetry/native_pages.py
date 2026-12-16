"""Bounded, restartable reads of append-only native JSONL sources.

The caller acknowledges a returned cursor only after its writes are durable.
A torn or oversized record stays before the cursor and cannot disappear behind
an apparent successful checkpoint. Source replacement is an explicit rescan.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re

log = logging.getLogger(__name__)
_SCHEMA = 1
_ANCHOR_BYTES = 64


def _digest(value):
    return hashlib.sha256(value).hexdigest()


def _parse_positive_int(value, *, max_value=None):
    if isinstance(value, bool):
        raise TypeError("boolean is not a valid integer bound")
    parsed = int(value)
    if parsed < 1:
        parsed = 1
    if max_value is not None and parsed > max_value:
        parsed = max_value
    return parsed


def _validated_cursor(cursor):
    """Keep only fixed-size native progress, before issuing any source read."""
    if cursor is None:
        return {}, False
    if type(cursor) is not dict:
        return {}, True
    if not cursor:
        return {}, False
    if type(cursor.get("schema")) is not int or cursor["schema"] != _SCHEMA:
        return {}, True
    required = ("offset", "head_length", "record_index", "generation", "source_errors")
    counts = {}
    for key in required + ("cursor_errors",):
        value = cursor.get(key, 0) if key == "cursor_errors" else cursor.get(key)
        maximum = _ANCHOR_BYTES if key == "head_length" else 2**63 - 1
        if type(value) is not int or not 0 <= value <= maximum:
            return {}, True
        counts[key] = value
    identity = cursor.get("identity")
    if (
        not isinstance(identity, list)
        or len(identity) != 2
        or any(type(value) is not int or not 0 <= value < 2**128 for value in identity)
    ):
        return {}, True
    base_ts = cursor.get("base_ts")
    if (
        isinstance(base_ts, bool)
        or not isinstance(base_ts, (int, float))
        or abs(base_ts) > 2**63 - 1
        or not math.isfinite(base_ts)
    ):
        return {}, True
    for key in ("head", "anchor"):
        value = cursor.get(key)
        if not isinstance(value, str) or re.fullmatch(r"[a-f0-9]{64}", value) is None:
            return {}, True
    return dict(
        counts,
        schema=_SCHEMA,
        identity=list(identity),
        head=cursor["head"],
        anchor=cursor["anchor"],
        base_ts=base_ts,
    ), False


def read_jsonl_page(
    path,
    cursor=None,
    limit=500,
    *,
    max_bytes=1024 * 1024,
    max_record_bytes=4 * 1024 * 1024,
):
    """Return complete dict records with a byte/record-bounded source cursor.

    At most one indivisible native record may exceed the page byte budget,
    subject to the separate record memory ceiling. `bytes_read` measures the
    transcript records, excluding two fixed-size identity checks. No content
    is kept in the cursor. Invalid native cursor fields trigger a bounded
    rescan with a persistent coverage gap. Unknown fields are not retained.
    A replacement has to be deduplicated using native
    identities by the consumer; positional formats cannot prove that alone.
    """
    previous, invalid_cursor = _validated_cursor(cursor)
    if invalid_cursor:
        log.warning(
            "native JSONL: invalid saved cursor; bounded rescan keeps coverage incomplete"
        )
    result = {
        "schema": _SCHEMA,
        "records": [],
        "cursor": dict(previous),
        "caught_up": False,
        "coverage": "partial",
        "reset": invalid_cursor,
        "bytes_read": 0,
    }
    try:
        limit = _parse_positive_int(limit, max_value=20000)
        max_bytes = _parse_positive_int(max_bytes)
        max_record_bytes = _parse_positive_int(max_record_bytes)
        with open(path, "rb") as stream:
            stat = os.fstat(stream.fileno())
            identity = [stat.st_dev, stat.st_ino]
            offset = max(0, int(previous.get("offset", 0)))
            stream.seek(max(0, offset - _ANCHOR_BYTES))
            anchor = _digest(stream.read(min(offset, _ANCHOR_BYTES)))
            # A growing short head is not a changed prefix: compare against
            # the originally captured prefix length, then upgrade the saved
            # head digest up to 64 bytes as the file grows.
            stream.seek(0)
            raw_head = stream.read(min(stat.st_size, _ANCHOR_BYTES))
            prev_head_length = min(
                int(previous.get("head_length", len(raw_head))), _ANCHOR_BYTES
            )
            head_check = _digest(raw_head[:prev_head_length])
            head_length = len(raw_head)
            head = _digest(raw_head)
            reset = bool(previous) and (
                previous.get("identity") != identity
                or offset > stat.st_size
                or previous.get("anchor") != anchor
                or len(raw_head) < prev_head_length
                or previous.get("head") != head_check
            )
            generation = previous.get("generation", 0) + int(reset or invalid_cursor)
            source_errors = 0 if reset else previous.get("source_errors", 0)
            cursor_errors = previous.get("cursor_errors", 0) + int(invalid_cursor)
            if reset:
                offset = 0
                previous = {}
            current = dict(
                previous,
                schema=_SCHEMA,
                identity=identity,
                offset=offset,
                head=head,
                head_length=head_length,
                base_ts=previous.get("base_ts", stat.st_mtime),
                record_index=int(previous.get("record_index", 0)),
                generation=generation,
                source_errors=source_errors,
                cursor_errors=cursor_errors,
            )
            result["reset"] = reset or invalid_cursor
            if invalid_cursor:
                result["error"] = "invalid_cursor"
            stream.seek(offset)
            scanned = 0
            while scanned < limit and result["bytes_read"] < max_bytes:
                start = stream.tell()
                raw = stream.readline(max_record_bytes + 1)
                result["bytes_read"] += len(raw)
                if not raw:
                    result["caught_up"] = True
                    break
                if len(raw) > max_record_bytes:
                    result["error"] = "record_too_large"
                    break
                if not raw.endswith(b"\n"):
                    result["error"] = "record_incomplete"
                    break
                scanned += 1
                current["offset"] = stream.tell()
                try:
                    obj = json.loads(raw)
                except (ValueError, UnicodeDecodeError, RecursionError):
                    log.warning(
                        "native JSONL: malformed complete record at byte %s", start
                    )
                    current["source_errors"] += 1
                    continue
                if isinstance(obj, dict):
                    result["records"].append(obj)
                    current["record_index"] += 1
            # EOF without another read remains caught up. An incomplete line
            # never advances the cursor, even when its bytes were observed.
            result["caught_up"] = result["caught_up"] or (
                result.get("error") in (None, "invalid_cursor")
                and current["offset"] == stat.st_size
            )
            stream.seek(max(0, current["offset"] - _ANCHOR_BYTES))
            current["anchor"] = _digest(
                stream.read(min(current["offset"], _ANCHOR_BYTES))
            )
            result["cursor"] = current
            result["source_revision"] = _digest(str([identity, generation]).encode())[
                :16
            ]
            if (
                result["caught_up"]
                and not current["source_errors"]
                and not current["cursor_errors"]
            ):
                result["coverage"] = "complete"
            elif not result.get("error"):
                if current["cursor_errors"]:
                    result["error"] = "cursor_coverage_incomplete"
                elif current["source_errors"]:
                    result["error"] = "malformed_records"
    except (OSError, ValueError, TypeError, OverflowError) as exc:
        log.warning("native JSONL page unavailable: %s", type(exc).__name__)
        result["error"] = "source_unavailable"
    return result


def read_jsonl_preview(path, limit=500):
    """Bounded discovery facts only; never a lifetime usage measurement."""
    try:
        bound_limit = _parse_positive_int(limit, max_value=20000)
    except (ValueError, TypeError, OverflowError):
        return []
    page = read_jsonl_page(path, limit=bound_limit)
    records = list(page["records"])
    if page["caught_up"] or page.get("error") == "source_unavailable":
        return records
    try:
        with open(path, "rb") as stream:
            size = os.fstat(stream.fileno()).st_size
            head_offset = page["cursor"].get("offset", 0)
            at = max(head_offset, size - 65536)
            if at > head_offset:
                stream.seek(at - 1)
                if stream.read(1) != b"\n":
                    skipped = stream.readline(65537)
                    if not skipped.endswith(b"\n"):
                        return records
            else:
                stream.seek(at)
            remaining = 65536
            for _ in range(bound_limit):
                raw = stream.readline(min(remaining + 1, 65537))
                remaining -= len(raw)
                if not raw or remaining < 0 or not raw.endswith(b"\n"):
                    break
                try:
                    record = json.loads(raw)
                except (ValueError, UnicodeDecodeError, RecursionError):
                    continue
                if isinstance(record, dict):
                    records.append(record)
    except OSError:
        pass
    return records
