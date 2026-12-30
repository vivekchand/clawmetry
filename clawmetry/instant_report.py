"""Read local transcripts without starting ClawMetry services."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

from clawmetry.providers_pricing import estimate_event_cost_usd

MAX_LINE_BYTES = 4 * 1024 * 1024


def parse_time(value):
    """Normalize log times and CLI bounds to UTC. Naive times mean UTC."""
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return datetime.fromtimestamp(value, timezone.utc)
        if isinstance(value, str):
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (ValueError, OverflowError, OSError):
        pass
    return None


def _records(path):
    try:
        if not path.is_file():
            return
        with path.open("rb") as stream:
            while line := stream.readline(MAX_LINE_BYTES + 1):
                if len(line) > MAX_LINE_BYTES:
                    while line and not line.endswith(b"\n"):
                        line = stream.readline(MAX_LINE_BYTES)
                    continue
                try:
                    record = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if isinstance(record, dict):
                    yield record
    except OSError:
        return


def _files(root, folder, pattern):
    try:
        for parent, dirs, files in os.walk(root / folder):
            dirs.sort()
            for name in sorted(files):
                path = Path(parent) / name
                if path.match(pattern):
                    yield path
    except (OSError, RecursionError):
        return


def _count(value):
    if isinstance(value, str) and value.isdecimal() and len(value) <= 19:
        value = int(value)
    return value if type(value) is int and 0 <= value < 2**63 else 0


def _model(value):
    if isinstance(value, str) and value.isprintable():
        return value.strip()[:200] or "unknown"
    return "unknown"


class Tokens(NamedTuple):
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int = 0


@dataclass(frozen=True)
class Event:
    path: Path
    timestamp: datetime | None
    model: str
    usage: Tokens | None
    project: str | None = None


def scan_claude(root):
    seen = set()
    for path in _files(root, "projects", "*.jsonl"):
        for row in _records(path):
            msg = row.get("message")
            if not isinstance(msg, dict) or not isinstance(msg.get("usage"), dict):
                continue
            key = (msg.get("id"), row.get("requestId"))
            if all(isinstance(part, str) and part for part in key):
                if key in seen:
                    continue
                seen.add(key)
            usage = msg["usage"]
            tokens = Tokens(
                _count(usage.get("input_tokens", usage.get("inputTokens"))),
                _count(usage.get("output_tokens", usage.get("outputTokens"))),
                _count(usage.get("cache_read_input_tokens", usage.get("cacheReadInputTokens"))),
                _count(usage.get("cache_creation_input_tokens", usage.get("cacheCreationInputTokens"))),
            )
            cwd = row.get("cwd")
            yield Event(path, parse_time(row.get("timestamp")), _model(msg.get("model")),
                        tokens, cwd if isinstance(cwd, str) else None)


def _codex_tokens(data):
    if isinstance(data, dict) and data:
        return Tokens(_count(data.get("input_tokens")), _count(data.get("output_tokens")),
                      _count(data.get("cached_input_tokens")))
    return None


def scan_codex(root):
    for folder in ("sessions", "archived_sessions"):
        for path in _files(root, folder, "rollout-*.jsonl"):
            model = "unknown"
            previous = Tokens(0, 0, 0)
            for row in _records(path):
                payload = row.get("payload")
                if not isinstance(payload, dict):
                    continue
                if row.get("type") in ("session_meta", "turn_context"):
                    name = payload.get("model") or payload.get("model_id")
                    if name:
                        model = _model(name)
                    continue
                if row.get("type") != "event_msg" or payload.get("type") != "token_count":
                    continue
                info = payload.get("info")
                info = info if isinstance(info, dict) else {}
                last = _codex_tokens(info.get("last_token_usage"))
                total = _codex_tokens(info.get("total_token_usage"))
                # Maintain the baseline even for events outside the requested window.
                if total is not None:
                    if last is None and total != previous:
                        last = Tokens(*(max(0, a - b) for a, b in zip(total, previous)))
                    previous = total
                elif last is not None:
                    previous = Tokens(*(a + b for a, b in zip(previous, last)))
                yield Event(path, parse_time(row.get("timestamp")), model, last)


def _empty():
    return dict(sessions=0, turns=0, **Tokens(0, 0, 0)._asdict(),
                total_tokens=0, estimated_cost_usd=0.0)


def build_report(since=None, until=None):
    totals = _empty()
    by_runtime, by_model, by_day = {}, {}, {}
    scanners = (
        ("claude_code", scan_claude, "CLAUDE_CONFIG_DIR", "~/.claude"),
        ("codex", scan_codex, "CODEX_HOME", "~/.codex"),
    )
    for runtime, scan, variable, default in scanners:
        try:
            root = Path(os.environ.get(variable) or default).expanduser()
        except (RuntimeError, KeyError):
            continue
        previous_path = None
        for event in scan(root):
            ts = event.timestamp
            if ts and ((since and ts < since) or (until and ts > until)):
                continue
            group = by_runtime.setdefault(runtime, _empty())
            if previous_path != event.path:
                previous_path = event.path
                group["sessions"] += 1
                totals["sessions"] += 1
            usage = event.usage
            if usage is None:
                continue
            cost = estimate_event_cost_usd(event.model, *usage)
            # OpenAI includes cached reads in input. Anthropic reports them separately.
            tokens = sum(usage) if runtime == "claude_code" else sum(usage[:2])
            groups = [totals, group, by_model.setdefault(event.model, {})]
            if ts:
                groups.append(by_day.setdefault(ts.date().isoformat(), {}))
            for bucket in groups:
                bucket["total_tokens"] = bucket.get("total_tokens", 0) + tokens
                bucket["estimated_cost_usd"] = round(bucket.get("estimated_cost_usd", 0) + cost, 8)
            for bucket in (totals, group):
                bucket["turns"] += 1
                for field, count in usage._asdict().items():
                    bucket[field] += count

    return dict(provenance="estimated-from-local-logs", totals=totals,
                by_runtime=by_runtime, by_model=by_model, by_day=by_day)
