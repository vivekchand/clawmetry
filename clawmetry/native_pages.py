"""Bounded, restartable reads of append-only native JSONL sources.

The caller acknowledges a returned cursor only after its writes are durable.
A torn or oversized record stays before the cursor and cannot disappear behind
an apparent successful checkpoint. Source replacement is an explicit rescan.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os

log = logging.getLogger(__name__)
_SCHEMA = 1
_ANCHOR_BYTES = 64


def _digest(value):
    return hashlib.sha256(value).hexdigest()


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
    is kept in the cursor. A replacement has to be deduplicated using native
    identities by the consumer; positional formats cannot prove that alone.
    """
    previous = (
        cursor if isinstance(cursor, dict) and cursor.get("schema") == _SCHEMA else {}
    )
    result = {
        "schema": _SCHEMA,
        "records": [],
        "cursor": dict(previous),
        "caught_up": False,
        "coverage": "partial",
        "reset": False,
        "bytes_read": 0,
    }
    try:
        limit = max(1, min(int(limit), 20000))
        max_bytes = max(1, int(max_bytes))
        max_record_bytes = max(1, int(max_record_bytes))
        with open(path, "rb") as stream:
            stat = os.fstat(stream.fileno())
            identity = [stat.st_dev, stat.st_ino]
            offset = max(0, int(previous.get("offset", 0)))
            stream.seek(max(0, offset - _ANCHOR_BYTES))
            anchor = _digest(stream.read(min(offset, _ANCHOR_BYTES)))
            # A growing short head is not a changed prefix: compare exactly
            # the number of bytes originally captured, up to 64 bytes.
            head_length = min(
                int(previous.get("head_length", stat.st_size)), _ANCHOR_BYTES
            )
            stream.seek(0)
            head = _digest(stream.read(head_length))
            reset = bool(previous) and (
                previous.get("identity") != identity
                or offset > stat.st_size
                or previous.get("anchor") != anchor
                or previous.get("head") != head
            )
            generation = int(previous.get("generation", 0)) + int(reset)
            source_errors = int(previous.get("source_errors", 0))
            if reset:
                offset = 0
                previous = {}
                head_length = min(stat.st_size, _ANCHOR_BYTES)
                stream.seek(0)
                head = _digest(stream.read(head_length))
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
            )
            result["reset"] = reset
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
                not result.get("error") and current["offset"] == stat.st_size
            )
            stream.seek(max(0, current["offset"] - _ANCHOR_BYTES))
            current["anchor"] = _digest(
                stream.read(min(current["offset"], _ANCHOR_BYTES))
            )
            result["cursor"] = current
            result["source_revision"] = _digest(str([identity, generation]).encode())[
                :16
            ]
            if result["caught_up"] and not current["source_errors"]:
                result["coverage"] = "complete"
            elif current["source_errors"] and not result.get("error"):
                result["error"] = "malformed_records"
    except (OSError, ValueError, TypeError, OverflowError) as exc:
        log.warning("native JSONL page unavailable: %s", type(exc).__name__)
        result["error"] = "source_unavailable"
    return result


def read_jsonl_preview(path, limit=500):
    """Bounded discovery facts only; never a lifetime usage measurement."""
    page = read_jsonl_page(path, limit=limit)
    records = list(page["records"])
    if page["caught_up"]:
        return records
    try:
        with open(path, "rb") as stream:
            size = os.fstat(stream.fileno()).st_size
            at = max(page["cursor"].get("offset", 0), size - 65536)
            stream.seek(at)
            if at:
                stream.readline(65537)
            remaining = 65536
            for _ in range(limit):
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
