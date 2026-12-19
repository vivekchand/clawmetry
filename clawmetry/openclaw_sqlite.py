"""OpenClaw 2026.9.x SQLite transcript store -> JSONL mirror.

OpenClaw 2026.9.x stopped writing live transcripts to
``~/.openclaw/agents/<agent>/sessions/<sid>.jsonl``. They now live in a
per-agent SQLite database::

    ~/.openclaw/agents/<agent>/agent/openclaw-agent.sqlite
        session_nodes              session_key -> entry_json (the old
                                   sessions.json entry, byte for byte)
        session_windows            one row per session id
        transcript_events          (session_id, seq) -> event_json, or
                                   event_zstd for large events (that column
                                   exists from 2026.9.6 / agent schema 23;
                                   earlier stores carry event_json only)
        trajectory_runtime_events  the old <sid>.trajectory.jsonl lines

The event JSON is the SAME shape the ``.jsonl`` lines had (``type`` /
``id`` / ``parentId`` / ``timestamp`` / ``message``), so rather than teach
every JSONL consumer in the daemon a second storage format, this module
materialises the SQLite store back into the directory layout they already
read: ``<sid>.jsonl``, ``<sid>.trajectory.jsonl`` and ``sessions.json`` under
``~/.clawmetry/openclaw-mirror/agents/<agent>/sessions/``. The daemon then
points its ``sessions_dir`` at the mirror and the whole existing pipeline
(events, session rows, sub-agent mapping, context capture) works unchanged.

Read-only on the OpenClaw side: the database is opened ``mode=ro`` and
nothing is ever written under ``~/.openclaw``.

Verified against a live OpenClaw 2026.9.7 install (schema_version 24) on
2026-10-02, and against a live 2026.9.2 install (schema_version 19) on the
same day - the version CI's ``setup-openclaw`` pins.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

from clawmetry import nonsecret_hash
from clawmetry.native_journal import MAX_RECORD_BYTES

log = logging.getLogger("clawmetry.openclaw_sqlite")

AGENT_DB_NAME = "openclaw-agent.sqlite"

# Bounds for one mirror pass so a first-run backfill of a large store can
# never starve the daemon heartbeat. The pass resumes where it stopped.
MAX_ROWS_PER_PASS = 20000
MAX_SECONDS_PER_PASS = 8.0
MAX_BYTES_PER_PASS = 4 * 1024 * 1024
MAX_SESSIONS_PER_PASS = 128
ROWS_PER_SESSION_TURN = 256

_STATE_KEY = "openclaw_sqlite_source_mirror"

# (inode, mtime_ns, size) for the DB and WAL, per source path at the end of
# the last COMPLETE pass. Unchanged fingerprint == nothing to do.
_fingerprints: dict[str, tuple] = {}
_zstd_warned = False


def _is_safe_id(value) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and value not in (".", "..")
        and "/" not in value
        and "\\" not in value
        and "\0" not in value
    )


def _safe_int(value, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _ensure_dict(parent: dict, key: str) -> dict:
    cur = parent.get(key)
    if not isinstance(cur, dict):
        cur = {}
        parent[key] = cur
    return cur


def _as_text(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).decode("utf-8", errors="replace")
    if value is None:
        return ""
    return str(value)


def agent_db_path(openclaw_dir, agent_id: str = "main") -> Path:
    return Path(openclaw_dir) / "agents" / agent_id / "agent" / AGENT_DB_NAME


def mirror_root() -> Path:
    return Path(os.path.expanduser("~/.clawmetry/openclaw-mirror"))


def mirror_sessions_dir(agent_id: str = "main", openclaw_dir=None) -> Path:
    root = Path(openclaw_dir or os.environ.get("CLAWMETRY_OPENCLAW_DIR") or "~/.openclaw").expanduser().resolve()
    base = mirror_root()
    # Preserve the standard install's cache location. Isolated/native profiles
    # must not share mirror files or progress with another source root.
    if root != Path("~/.openclaw").expanduser().resolve():
        identity = nonsecret_hash.sha1(str(root).encode()).hexdigest()[:20]
        base = base / "sources" / identity
    return base / "agents" / agent_id / "sessions"


def has_transcript_store(openclaw_dir, agent_id: str = "main") -> bool:
    """True when this OpenClaw install keeps transcripts in SQLite."""
    if not _is_safe_id(agent_id):
        return False
    try:
        return agent_db_path(openclaw_dir, agent_id).is_file()
    except OSError:
        return False


class _DecodedRecordTooLarge(ValueError):
    """The native source remains authoritative for a withheld large record."""


class _CorruptCompressedRecord(ValueError):
    """A compressed native record could not be decompressed."""


def _zstd_decompress(blob: bytes) -> bytes | None:
    """Decode at most one bounded record using maintained streaming APIs."""
    import io
    try:
        import zstandard
    except ImportError:
        zstandard = None
    if zstandard is not None:
        # Keep a native decoder limit as well as the Python output limit.
        # Supported python-zstandard uses bytes here (verified with a frame
        # whose required window is 8 MiB), despite older API prose saying KiB.
        decoder = zstandard.ZstdDecompressor(max_window_size=8 * 1024 * 1024)
        with decoder.stream_reader(io.BytesIO(blob), read_across_frames=True) as stream:
            raw = stream.read(MAX_RECORD_BYTES + 1)
    else:
        try:
            from compression import zstd  # Python 3.14+
            options = {zstd.DecompressionParameter.window_log_max: 23}
            stream = zstd.ZstdFile(io.BytesIO(blob), options=options)
        except ImportError:
            try:
                import pyzstd
            except ImportError:
                return None
            stream = pyzstd.ZstdFile(io.BytesIO(blob), option={pyzstd.DParameter.windowLogMax: 23})
        with stream:
            raw = stream.read(MAX_RECORD_BYTES + 1)
    if len(raw) > MAX_RECORD_BYTES:
        raise _DecodedRecordTooLarge("Native decoded record exceeds decode budget")
    return raw


def _event_text(event_json, event_zstd) -> str | None:
    """The event's JSON text, or None when it cannot be decoded yet."""
    global _zstd_warned
    if event_json is not None:
        return _as_text(event_json)
    if event_zstd is None:
        return ""
    try:
        raw = _zstd_decompress(bytes(event_zstd))
    except _DecodedRecordTooLarge:
        raise
    except Exception as exc:  # noqa: BLE001 - corrupt frames withhold instead of stalling
        raise _CorruptCompressedRecord(str(exc)) from exc
    if raw is None:
        if not _zstd_warned:
            _zstd_warned = True
            log.warning(
                "openclaw: a transcript event is zstd-compressed and this "
                "Python has no zstd decoder. Run `pip install zstandard` "
                "(or use Python 3.14+); the session resumes from this event "
                "once a decoder is available."
            )
        return None
    return raw.decode("utf-8", errors="replace")


def _loads(text):
    """``json.loads`` that answers None instead of raising."""
    try:
        return json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return None


def _one_line(text: str) -> str | None:
    """Re-serialise as a single pure-ASCII JSON line (the JSONL readers open
    files with the platform default encoding), or None if it isn't JSON."""
    obj = _loads(text)
    if not isinstance(obj, dict) or not isinstance(obj.get("type"), str) or not obj["type"]:
        return None
    from clawmetry.openclaw_mirror_privacy import scrub_record
    return json.dumps(scrub_record(obj), separators=(",", ":"))


def _line_key(line: str) -> str:
    """Identity of a mirrored line: the event's own id when it has one."""
    obj = _loads(line)
    if isinstance(obj, dict) and obj.get("id"):
        return str(obj["id"])
    return nonsecret_hash.sha1(line.encode("utf-8", "replace")).hexdigest()


def _fingerprint(db: Path) -> tuple:
    out = []
    for p in (db, Path(str(db) + "-wal")):
        try:
            st = p.stat()
            out += [st.st_ino, st.st_mtime_ns, st.st_size]
        except OSError:
            out += [0, 0, 0]
    return tuple(out)


def _connect(db: Path):
    import sqlite3
    conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    conn.execute("PRAGMA query_only=ON")
    return conn


def _table_exists(conn, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _column_exists(conn, table: str, column: str) -> bool:
    """True when ``table`` has ``column``.

    ``transcript_events.event_zstd`` is not in every store this module can
    be pointed at: measured across the releases, it arrives with OpenClaw
    2026.9.6 (agent schema 23) and is absent from 2026.9.2 - 2026.9.5
    (schema 19, 19, 19, 21). Naming it unconditionally raised ``no such
    column: event_zstd``, which ``sync_mirror`` caught and turned into a
    whole pass returning None - i.e. on those versions the mirror silently
    produced nothing rather than the transcript it had in hand.
    """
    try:
        return any(
            row[1] == column
            for row in conn.execute(f'PRAGMA table_info("{table}")')
        )
    except Exception:  # noqa: BLE001 - a probe must never break the pass
        return False


def _append_lines(path: Path, lines):
    if not lines:
        return
    with open(path, "a+b") as stream:
        original_size = stream.tell()
        try:
            for line in lines:
                stream.write(line.encode("ascii") + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        except Exception:
            stream.seek(original_size)
            stream.truncate()
            stream.flush()
            raise


def _coverage_line(sid, seq, cur, evidence):
    locator = dict(evidence, version=1, native_session_id=sid, native_seq=seq,
                   source_locator_hash=cur.get("source_locator_hash"),
                   source_generation=cur.get("source_generation", 0),
                   generation=cur.get("generation", 0),
                   identity_verified=False, payload_complete=False)
    return json.dumps({"type": "clawmetry.source.withheld", "clawmetry.source_coverage": locator}, separators=(",", ":"))


def _mirror_transcript(conn, sid: str, out_dir: Path, cur: dict, budget: dict) -> int:
    """Append this session's new transcript events to ``<sid>.jsonl``.

    ``cur`` is the session's persisted cursor ``{"seq", "n", "last"}``: the
    highest mirrored seq, how many rows existed at or below it, and the event
    id at it. If OpenClaw rewrote the transcript underneath us (compaction,
    rewind) that prefix no longer matches; retain the old mirror as an
    archive and rebuild the current source generation. The daemon deduplicates
    actual event identities across current and archived source files.
    """
    fpath = out_dir / f"{sid}.jsonl"
    seq = _safe_int(cur.get("seq"), -1)
    if seq >= 0 and not fpath.is_file():
        seq = -1  # mirror file was removed; rebuild it
    has_identities = _table_exists(conn, "transcript_event_identities")
    seen: set | None = None
    if seq >= 0:
        n, = conn.execute(
            "SELECT count(*) FROM transcript_events WHERE session_id=? AND seq<=?",
            (sid, seq),
        ).fetchone()
        row = conn.execute(
            "SELECT event_id FROM transcript_event_identities"
            " WHERE session_id=? AND seq=?", (sid, seq),
        ).fetchone() if (has_identities and cur.get("last")) else None
        last = row[0] if row else None
        if n != _safe_int(cur.get("n"), -1) or (has_identities and cur.get("last") and last != cur.get("last")):
            seq = -1
    if seq < 0 and fpath.is_file():
        import uuid
        fpath.replace(fpath.with_name(fpath.name + ".reset." + uuid.uuid4().hex))
        cur["generation"] = _safe_int(cur.get("generation"), 0) + 1

    # Two whole literals rather than one interpolated query: a store whose
    # schema predates event_zstd (see _column_exists) is read without that
    # column, and the NULL keeps the row shape below identical either way.
    if _column_exists(conn, "transcript_events", "event_zstd"):
        rows = conn.execute(
            "SELECT seq, CASE WHEN length(CAST(event_json AS BLOB)) <= ? THEN event_json END,"
            " CASE WHEN length(event_zstd) <= ? THEN event_zstd END,"
            " length(CAST(event_json AS BLOB)), length(event_zstd),"
            " CASE WHEN length(CAST(COALESCE(event_json,event_zstd) AS BLOB)) > 1048576"
            " THEN substr(CAST(COALESCE(event_json,event_zstd) AS BLOB),1,4096) END FROM transcript_events"
            " WHERE session_id=? AND seq>? ORDER BY seq", (MAX_RECORD_BYTES, MAX_RECORD_BYTES, sid, seq),
        )
    else:
        rows = conn.execute(
            "SELECT seq, CASE WHEN length(CAST(event_json AS BLOB)) <= ? THEN event_json END,"
            " NULL, length(CAST(event_json AS BLOB)), 0,"
            " CASE WHEN length(CAST(event_json AS BLOB)) > 1048576"
            " THEN substr(CAST(event_json AS BLOB),1,4096) END FROM transcript_events"
            " WHERE session_id=? AND seq>? ORDER BY seq", (MAX_RECORD_BYTES, sid, seq),
        )
    written = 0
    lines: list[str] = []
    last_seq = seq
    for r_seq, r_json, r_zstd, json_size, compressed_size, source_prefix in rows:
        if budget["rows"] <= 0 or budget["bytes"] <= 0 or time.monotonic() > budget["deadline"]:
            budget["complete"] = False
            break
        native_bytes = int(json_size or compressed_size or 0)
        if native_bytes > MAX_RECORD_BYTES:
            import hashlib
            evidence = {"reason": "native_record_exceeds_decode_budget", "bytes": native_bytes,
                "source_prefix_digest": hashlib.sha256(bytes(source_prefix or b"")).hexdigest(),
                "digest_algorithm": "sha256-prefix-4096", "source_kind": "native_sqlite_transcript",
                "payload_complete": False, "identity_verified": False}
            cur.setdefault("withheld", {})[str(r_seq)] = evidence
            lines.append(_coverage_line(sid, r_seq, cur, evidence))
            log.warning("OpenClaw SQLite record withheld: %d bytes exceeds decode budget; source coverage is partial", native_bytes)
            last_seq = r_seq
            budget["rows"] -= 1
            continue
        if native_bytes > budget["bytes"]:
            budget["complete"] = False
            break
        budget["bytes"] -= native_bytes
        try:
            text = _event_text(r_json, r_zstd)
        except _DecodedRecordTooLarge:
            import hashlib
            evidence = {"reason": "native_decoded_record_exceeds_decode_budget", "encoded_bytes": native_bytes,
                "source_digest": hashlib.sha256(bytes(r_zstd or b"")).hexdigest(),
                "digest_algorithm": "sha256", "source_kind": "native_sqlite_transcript",
                "payload_complete": False, "identity_verified": False}
            cur.setdefault("withheld", {})[str(r_seq)] = evidence
            lines.append(_coverage_line(sid, r_seq, cur, evidence))
            log.warning("OpenClaw decoded record withheld; source coverage is partial")
            last_seq = r_seq
            budget["rows"] -= 1
            continue
        except _CorruptCompressedRecord:
            import hashlib
            evidence = {"reason": "native_record_could_not_be_parsed", "bytes": native_bytes,
                "source_digest": hashlib.sha256(bytes(r_zstd or b"")).hexdigest(),
                "digest_algorithm": "sha256", "source_kind": "native_sqlite_transcript",
                "payload_complete": False, "identity_verified": False}
            cur.setdefault("withheld", {})[str(r_seq)] = evidence
            lines.append(_coverage_line(sid, r_seq, cur, evidence))
            log.warning("OpenClaw compressed native record could not be decoded; source coverage is partial")
            last_seq = r_seq
            budget["rows"] -= 1
            continue
        if text is None:
            # Undecodable for now: stop here so order is preserved and the
            # event is picked up once a zstd decoder is installed.
            budget["complete"] = False
            break
        last_seq = r_seq
        budget["rows"] -= 1
        line = _one_line(text) if text else None
        if line is None:
            import hashlib
            evidence = {"reason": "native_record_could_not_be_parsed", "bytes": native_bytes,
                "source_digest": hashlib.sha256(text.encode("utf-8", "replace")).hexdigest(),
                "digest_algorithm": "sha256", "source_kind": "native_sqlite_transcript",
                "payload_complete": False, "identity_verified": False}
            cur.setdefault("withheld", {})[str(r_seq)] = evidence
            lines.append(_coverage_line(sid, r_seq, cur, evidence))
            log.warning("OpenClaw native record could not be parsed; source coverage is partial")
            continue
        if seen is not None:
            key = _line_key(line)
            if key in seen:
                continue
            seen.add(key)
        lines.append(line)
    stamp = None
    if last_seq != seq or seq < 0:
        n, = conn.execute(
            "SELECT count(*) FROM transcript_events WHERE session_id=? AND seq<=?",
            (sid, last_seq),
        ).fetchone()
        row = conn.execute(
            "SELECT event_id FROM transcript_event_identities"
            " WHERE session_id=? AND seq=?", (sid, last_seq),
        ).fetchone() if has_identities else None
        stamp = {"seq": last_seq, "n": n, "last": row[0] if row else ""}
    if lines:
        _append_lines(fpath, lines)
        written = len(lines)
    if stamp is not None:
        cur.update(stamp)
    return written


def _mirror_trajectory(conn, sid: str, out_dir: Path, cur: dict, budget: dict) -> int:
    """Append new ``context.compiled`` trajectory events to
    ``<sid>.trajectory.jsonl`` — the only trajectory event type the daemon
    reads; the rest duplicate the transcript."""
    fpath = out_dir / f"{sid}.trajectory.jsonl"
    seq = _safe_int(cur.get("tseq"), -1)
    if seq >= 0 and not fpath.is_file():
        seq = -1
    rows = conn.execute(
        "SELECT seq, CASE WHEN length(CAST(event_json AS BLOB)) <= ? THEN event_json END,"
        " length(CAST(event_json AS BLOB)) FROM trajectory_runtime_events"
        " WHERE session_id=? AND seq>? ORDER BY seq", (MAX_RECORD_BYTES, sid, seq),
    )
    lines: list[str] = []
    last_seq = seq
    for r_seq, r_json, native_bytes in rows:
        if budget["rows"] <= 0 or budget["bytes"] <= 0 or time.monotonic() > budget["deadline"]:
            budget["complete"] = False
            break
        size = int(native_bytes or 0)
        if size <= MAX_RECORD_BYTES and size > budget["bytes"]:
            budget["complete"] = False
            break
        last_seq = r_seq
        budget["rows"] -= 1
        if size > MAX_RECORD_BYTES:
            cur.setdefault("withheld_trajectory", {})[str(r_seq)] = {"bytes": size, "payload_complete": False}
            log.warning("OpenClaw trajectory record withheld; source coverage is partial")
            continue
        budget["bytes"] -= size
        raw_text = _as_text(r_json)
        if not raw_text or '\"context.compiled\"' not in raw_text:
            continue
        obj = _loads(raw_text)
        if not isinstance(obj, dict) or obj.get("type") != "context.compiled":
            continue
        # The event's own ``seq`` restarts on every run attempt (it is always
        # 2 for context.compiled), and the daemon ids these rows by it. The
        # table's seq is unique per session; ``sourceSeq`` keeps the original.
        obj["seq"] = r_seq
        from clawmetry.openclaw_mirror_privacy import scrub_record
        lines.append(json.dumps(scrub_record(obj), separators=(",", ":")))
    if lines:
        _append_lines(fpath, lines)
    cur["tseq"] = last_seq
    return len(lines)


def _write_index(conn, out_dir: Path, state: dict, budget: dict, fingerprint) -> bool:
    """Publish a bounded, sanitized native index using durable keyset pages."""
    import tempfile
    from clawmetry.openclaw_mirror_privacy import policy_signature, scrub_record, mark_clean
    if not _table_exists(conn, "session_nodes"):
        return True
    catalog = _ensure_dict(state, "openclaw_mirror_index")
    key = str(out_dir.resolve())
    policy = policy_signature()
    saved = catalog.get(key)
    saved = saved if isinstance(saved, dict) else {}
    target = out_dir / "sessions.json"
    if saved.get("complete_fp") == list(fingerprint) and saved.get("policy") == policy and target.is_file():
        return True
    if budget["rows"] <= 0 or budget["bytes"] < MAX_RECORD_BYTES + 1:
        return False
    temp_name = saved.get("temp")
    for orphan in out_dir.glob(".cm-index-*"):
        if orphan.is_file() and orphan.name != temp_name:
            orphan.unlink()
    valid_temp = isinstance(temp_name, str) and Path(temp_name).name == temp_name and temp_name.startswith(".cm-index-")
    written_bytes = _safe_int(saved.get("written"), 0)
    if (saved.get("policy") != policy or not valid_temp or not (out_dir / temp_name).is_file()
            or written_bytes < 1 or (out_dir / temp_name).stat().st_size < written_bytes):
        descriptor, name = tempfile.mkstemp(prefix=".cm-index-", dir=out_dir)
        try:
            os.write(descriptor, b"{")
            os.fsync(descriptor)
        except Exception:
            os.close(descriptor)
            try:
                os.unlink(name)
            except OSError:
                pass
            raise
        os.close(descriptor)
        high = conn.execute(
            "SELECT MAX(session_key) FROM session_nodes WHERE typeof(session_key)='text'"
        ).fetchone()[0]
        saved = {"policy": policy, "temp": Path(name).name, "written": 1,
                 "after": "", "through": high if isinstance(high, str) else "", "any": False,
                 "source_fp": list(fingerprint)}
    temp = out_dir / saved["temp"]
    page_limit = min(256, budget["rows"], max(1, budget["bytes"] // MAX_RECORD_BYTES))
    after_key = saved.get("after") if isinstance(saved.get("after"), str) else ""
    through_key = saved.get("through") if isinstance(saved.get("through"), str) else ""
    if _table_exists(conn, "session_windows"):
        rows = conn.execute(
            "SELECT n.session_key, n.current_session_id,"
            " CASE WHEN length(CAST(n.entry_json AS BLOB)) <= ? THEN n.entry_json END,"
            " length(CAST(n.entry_json AS BLOB)), w.model, w.model_provider, w.chat_type,"
            " CASE WHEN length(CAST(w.display_name AS BLOB)) <= ? THEN w.display_name END, w.status"
            " FROM session_nodes n LEFT JOIN session_windows w ON w.session_id=n.current_session_id"
            " WHERE typeof(n.session_key)='text' AND n.session_key > ? AND n.session_key <= ?"
            " ORDER BY n.session_key LIMIT ?",
            (MAX_RECORD_BYTES, MAX_RECORD_BYTES, after_key, through_key, page_limit)).fetchall()
    else:
        rows = conn.execute(
            "SELECT n.session_key, n.current_session_id,"
            " CASE WHEN length(CAST(n.entry_json AS BLOB)) <= ? THEN n.entry_json END,"
            " length(CAST(n.entry_json AS BLOB)), NULL, NULL, NULL, NULL, NULL"
            " FROM session_nodes n"
            " WHERE typeof(n.session_key)='text' AND n.session_key > ? AND n.session_key <= ?"
            " ORDER BY n.session_key LIMIT ?",
            (MAX_RECORD_BYTES, after_key, through_key, page_limit)).fetchall()
    exhausted = len(rows) < page_limit
    with temp.open("r+b") as output:
        output.truncate(_safe_int(saved.get("written"), 1))
        output.seek(0, 2)
        for native_key, sid, raw, native_bytes, model, provider, chat_type, display, status in rows:
            if not isinstance(native_key, str) or not native_key:
                continue
            if not _is_safe_id(sid):
                log.warning("OpenClaw SQLite index entry has an unsafe native session identity")
                saved["after"] = native_key
                budget["rows"] -= 1
                continue
            raw_text = _as_text(raw) if raw else ""
            entry = _loads(raw_text) if raw_text else {}
            entry = entry if isinstance(entry, dict) else {}
            entry["sessionId"] = sid
            entry["sessionFile"] = str(out_dir / f"{sid}.jsonl")
            for field, part in (("model", model), ("modelProvider", provider), ("chatType", chat_type),
                                ("displayName", display), ("status", status)):
                if part and not entry.get(field):
                    entry[field] = part
            if int(native_bytes or 0) > MAX_RECORD_BYTES:
                entry["clawmetry.redaction"] = {"status": "partial", "withheld": ["native_index_entry_too_large"]}
                log.warning("Native index metadata withheld; structural session identity is preserved")
            text = json.dumps(native_key) + ":" + json.dumps(scrub_record(entry, index=True), separators=(",", ":"))
            encoded = (("," if saved["any"] else "") + text).encode()
            if len(encoded) > budget["bytes"]:
                exhausted = False
                break
            output.write(encoded)
            saved.update(after=native_key, any=True)
            budget["rows"] -= 1
            budget["bytes"] -= len(encoded)
        if saved.get("after") == through_key:
            exhausted = True
        if exhausted:
            output.write(b"}")
        output.flush()
        os.fsync(output.fileno())
        saved["written"] = output.tell()
    catalog[key] = saved
    if exhausted:
        os.replace(temp, target)
        catalog[key] = {"policy": policy, "complete_fp": saved["source_fp"]}
        mark_clean(target, state)
        return saved["source_fp"] == list(fingerprint)
    return False


def sync_mirror(openclaw_dir, state: dict, agent_id: str = "main", *, budget=None) -> str | None:
    """Bring the JSONL mirror for ``agent_id`` up to date.

    Returns the mirror sessions directory, or None when this install has no
    SQLite transcript store (or it cannot be read). Never raises. Cursors
    live in ``state["openclaw_sqlite_source_mirror"]``; the caller persists state.
    """
    if not _is_safe_id(agent_id):
        log.warning("OpenClaw SQLite mirror rejected an unsafe agent id")
        return None
    if not isinstance(state, dict):
        state = {}
    db = agent_db_path(openclaw_dir, agent_id)
    try:
        if not db.is_file():
            return None
        out_dir = mirror_sessions_dir(agent_id, openclaw_dir)
        from clawmetry.openclaw_mirror_privacy import owned_directory
        if not owned_directory(out_dir):
            log.warning("Native mirror refused an unsupported cache symlink")
            return None
        out_dir.mkdir(parents=True, exist_ok=True)
        from clawmetry.openclaw_mirror_privacy import migrate_cache, mark_clean
        if budget is None:
            budget = {"rows": MAX_ROWS_PER_PASS, "bytes": MAX_BYTES_PER_PASS,
                      "deadline": time.monotonic() + MAX_SECONDS_PER_PASS, "complete": True}
        budget.setdefault("bytes", MAX_BYTES_PER_PASS)
        if not migrate_cache(out_dir, state, budget):
            budget["complete"] = False
            return str(out_dir)
        fp = _fingerprint(db)
        source_key = str(db.resolve())
        fp_key = (source_key, str(out_dir.resolve()))
        if _fingerprints.get(fp_key) == fp and (out_dir / "sessions.json").is_file():
            return str(out_dir)
        cursors = _ensure_dict(_ensure_dict(state, _STATE_KEY), source_key)
        source_stat = db.stat()
        generations = _ensure_dict(state, "openclaw_sqlite_source_generation")
        old_source = generations.get(source_key)
        old_source = old_source if isinstance(old_source, dict) else {}
        incarnation = [source_stat.st_dev, source_stat.st_ino]
        generation = _safe_int(old_source.get("generation"), 0) + int(bool(old_source) and old_source.get("identity") != incarnation)
        generations[source_key] = {"identity": incarnation, "generation": generation}
        conn = _connect(db)
        try:
            conn.execute("BEGIN")  # one read snapshot for native rows and their checkpoints
            if not _table_exists(conn, "transcript_events"):
                return None
            has_traj = _table_exists(conn, "trajectory_runtime_events")
            has_windows = _table_exists(conn, "session_windows")
            written = 0
            budget.setdefault("bytes", MAX_BYTES_PER_PASS)
            turns = _ensure_dict(state, "openclaw_sqlite_session_turn")
            previous_sid = str(turns.get(source_key) or "")
            if has_windows:
                sids = [r[0] for r in conn.execute(
                    "SELECT session_id FROM session_windows WHERE session_id > ? ORDER BY session_id LIMIT ?",
                    (previous_sid, MAX_SESSIONS_PER_PASS))]
                if len(sids) < MAX_SESSIONS_PER_PASS:
                    sids.extend(r[0] for r in conn.execute(
                        "SELECT session_id FROM session_windows WHERE session_id <= ? ORDER BY session_id LIMIT ?",
                        (previous_sid, MAX_SESSIONS_PER_PASS - len(sids))))
            else:
                sids = [r[0] for r in conn.execute(
                    "SELECT DISTINCT session_id FROM transcript_events WHERE session_id > ? ORDER BY session_id LIMIT ?",
                    (previous_sid, MAX_SESSIONS_PER_PASS))]
                if len(sids) < MAX_SESSIONS_PER_PASS:
                    sids.extend(r[0] for r in conn.execute(
                        "SELECT DISTINCT session_id FROM transcript_events WHERE session_id <= ? ORDER BY session_id LIMIT ?",
                        (previous_sid, MAX_SESSIONS_PER_PASS - len(sids))))
            index_turns = _ensure_dict(state, "openclaw_mirror_index_turn")
            index_turn = _safe_int(index_turns.get(source_key), 0)
            index_turns[source_key] = index_turn + 1
            index_complete = False
            if index_turn % 4 == 0:
                index_complete = _write_index(conn, out_dir, state, budget, fp)
            visited = set()
            for sid in sids:
                if sid in visited:
                    continue
                if budget["rows"] <= 0 or budget["bytes"] <= 0 or time.monotonic() > budget["deadline"]:
                    budget["complete"] = False
                    break
                visited.add(sid)
                if not _is_safe_id(sid):
                    log.warning("OpenClaw SQLite session has an unsafe native file identity")
                    continue
                turns[source_key] = sid
                cur = _ensure_dict(cursors, sid)
                if cur.get("source_generation", generation) != generation:
                    cur.update(seq=-1, tseq=-1)
                cur["source_generation"] = generation
                import hashlib
                cur["source_locator_hash"] = hashlib.sha256(source_key.encode()).hexdigest()
                streams = [_mirror_transcript, _mirror_trajectory] if has_traj else [_mirror_transcript]
                stream_turn = _safe_int(cur.get("stream_turn"), 0) % len(streams)
                streams = streams[stream_turn:] + streams[:stream_turn]
                cur["stream_turn"] = (stream_turn + 1) % len(streams)
                for mirror_stream in streams:
                    quantum = dict(budget, rows=min(ROWS_PER_SESSION_TURN, budget["rows"]))
                    before_rows, before_bytes = quantum["rows"], quantum["bytes"]
                    try:
                        written += mirror_stream(conn, sid, out_dir, cur, quantum)
                        mark_clean(out_dir / (sid + ".jsonl"), state)
                        mark_clean(out_dir / (sid + ".trajectory.jsonl"), state)
                    except Exception:  # an app-cache failure must not starve sibling sources
                        quantum["complete"] = False
                        log.warning("OpenClaw mirror stream could not persist; its source cursor will retry")
                    budget["rows"] -= before_rows - quantum["rows"]
                    budget["bytes"] -= before_bytes - quantum["bytes"]
                    if not quantum["complete"]:
                        budget["complete"] = False
            # A bounded index page does not certify the full database complete.
            if len(sids) >= MAX_SESSIONS_PER_PASS:
                budget["complete"] = False
            if not index_complete:
                index_complete = _write_index(conn, out_dir, state, budget, fp)
            if not index_complete:
                budget["complete"] = False
        finally:
            conn.close()
        if budget["complete"]:
            _fingerprints[fp_key] = fp
        if written:
            log.info("openclaw: mirrored %d new SQLite transcript line(s) "
                     "for agent %s", written, agent_id)
        return str(out_dir)
    except Exception as e:  # noqa: BLE001 - a daemon sync pass must never raise
        log.warning("openclaw: SQLite transcript mirror failed: %s", e)
        return None
