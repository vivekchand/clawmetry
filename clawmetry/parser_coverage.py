"""Keep the latest parser counts for each runtime in the daemon's DuckDB store."""

import json
import logging
import re
from collections import Counter
from datetime import datetime, timezone

log = logging.getLogger(__name__)
DDL = """
CREATE TABLE IF NOT EXISTS parser_coverage (
    runtime VARCHAR PRIMARY KEY, counts JSON NOT NULL,
    last_attempt_at VARCHAR NOT NULL, last_success_at VARCHAR
)
"""
_FIELDS = ("files_seen", "files_parsed", "files_unchanged",
           "records_read", "records_parsed", "errors")
_REASONS = {"malformed", "withheld", "invalid", "filtered", "oversized", "unsupported"}


def _counts(values):
    counts = {key: values[key] for key in _FIELDS
              if type(values.get(key)) is int and values[key] >= 0}
    if "records_dropped" in values:
        drops = Counter()
        for reason, count in values["records_dropped"].items():
            if type(count) is int and count > 0:
                drops[reason if reason in _REASONS else "other"] += count
        counts["records_dropped"] = dict(drops)
        if drops["malformed"]:
            counts["errors"] = max(counts.get("errors", 0), drops["malformed"])
    return counts


def _parsed(row):
    return row.get("files_parsed", 0) or row.get("records_parsed", 0)


def status(row):
    """Classify a scan without treating skipped or unavailable input as a failure."""
    if not row:
        return "unknown"
    if row.get("errors"):
        return "partial" if _parsed(row) else "failed"
    if row.get("records_dropped"):
        return "partial"
    if _parsed(row):
        return "healthy"
    if row.get("files_seen") == row.get("files_unchanged", 0) or row.get("records_read") == 0:
        return "idle"
    return "unknown"


def record_scan(runtime, **counters):
    """Replace the scan counters atomically, retaining the last clean parse."""
    from clawmetry import local_store

    try:
        if not re.fullmatch(r"[a-z0-9_][a-z0-9_-]*", runtime):
            log.warning("Invalid parser runtime key")
            return
        counts = _counts(counters)
        now = datetime.now(timezone.utc).isoformat()
        success = now if _parsed(counts) and not counts.get("errors") else None
        store = local_store.get_store()
        with store._write_lock:
            store._conn.execute("""
                INSERT INTO parser_coverage VALUES (?, ?, ?, ?)
                ON CONFLICT (runtime) DO UPDATE SET
                    counts = excluded.counts, last_attempt_at = excluded.last_attempt_at,
                    last_success_at = coalesce(excluded.last_success_at, parser_coverage.last_success_at)
            """, [runtime, json.dumps(counts), now, success])
    except Exception:
        log.warning("Could not save parser coverage", exc_info=True)


def snapshot(store=None):
    """Return the latest observations with derived status, keyed by runtime."""
    from clawmetry import local_store

    try:
        if store is None:
            store = local_store.get_store()
        rows = store._fetch(
            "SELECT runtime, counts, last_attempt_at, last_success_at FROM parser_coverage", [])
        result = {}
        for runtime, raw, attempt, success in rows:
            counts = _counts(json.loads(raw))
            result[runtime] = dict(counts, last_attempt_at=attempt,
                                   last_success_at=success, status=status(counts))
        return result
    except Exception:
        log.warning("Could not read parser coverage", exc_info=True)
        return {}


class Scan:
    """Accumulate at the reader boundary. Never send source identities to the store."""

    def __init__(self, runtime):
        self.runtime = runtime
        self.counts = Counter(records_read=0, records_parsed=0, errors=0)
        self.parsed = set()
        self.unchanged = set()
        self.drops = Counter()

    def read(self, reader, *args, **kwargs):
        try:
            return reader(*args, **kwargs)
        except Exception:
            self.counts["errors"] += 1
            raise

    def sessions(self, adapter, limit):
        try:
            yield from adapter.list_sessions(limit=limit)
        except Exception:
            self.counts["errors"] += 1
            raise

    def events(self, adapter, session_id, limit):
        events = self.read(lambda: list(adapter.list_events(session_id, limit=limit)))
        self.counts["records_read"] += len(events)
        self.counts["records_parsed"] += len(events)
        return events

    def page(self, key, page, size):
        self.counts["records_read"] += page["records_read"]
        self.counts["records_parsed"] += len(page["records"])
        if page["records"]:
            self.parsed.add(key)
        elif not page["records_read"] and page["cursor"]["offset"] == size:
            self.unchanged.add(key)
        for item in page["coverage"]:
            self.drops[item["status"]] += 1
            if item["status"] == "malformed":
                self.counts["errors"] += 1

    def finish(self, files_seen=None):
        if files_seen is not None:
            self.counts.update(files_seen=files_seen, files_parsed=len(self.parsed),
                               files_unchanged=len(self.unchanged - self.parsed))
            self.counts["records_dropped"] = self.drops
        record_scan(self.runtime, **self.counts)


def heartbeat():
    """Only aggregate scan observations. No paths, content or rejection details."""
    fields = (*_FIELDS, "status", "last_attempt_at", "last_success_at")
    return {runtime: {k: row[k] for k in fields if k in row}
            for runtime, row in snapshot().items()
            if re.fullmatch(r"[a-z0-9_-]{1,64}", runtime)}
