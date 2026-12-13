"""Strict scrub at the native mirror persistence boundary."""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)
_ENGINE_DIGEST = None
_ENVELOPE = frozenset({"id", "uuid", "parentId", "type", "timestamp", "ts",
    "sessionId", "sessionKey", "runId", "toolCallId", "toolUseId", "sourceSeq",
    "seq", "version", "schemaVersion", "traceSchema", "provider", "modelId",
    "modelApi", "model", "api", "runtime", "runtimeId"})
_MESSAGE = frozenset({"id", "role", "provider", "model", "api", "timestamp",
                      "stopReason", "stop_reason"})
_USAGE = frozenset({"input", "output", "totalTokens", "inputTokens", "outputTokens", "input_tokens", "output_tokens", "total_tokens", "cacheRead", "cacheWrite", "cache_read_input_tokens", "cache_creation_input_tokens", "cacheReadInputTokens", "cacheCreationInputTokens", "reasoningTokens", "reasoning_tokens", "cache_read_tokens", "cache_write_tokens"})
_BLOCK = frozenset({"type", "id", "tool_use_id", "toolUseId", "toolCallId", "name"})
_INDEX = frozenset({"sessionId", "sessionFile", "claudeCliSessionId", "spawnedBy",
    "parentSessionKey", "sessionKey", "agentId", "runtime", "runtimeId", "model",
    "provider", "modelProvider", "chatType", "status", "updatedAt", "createdAt",
    "startedAt", "lastInteractionAt", "sessionStartedAt", "totalTokens"})


def scrub_record(value, *, index=False):
    """Preserve native control identity; scrub all prose and nested tool data."""
    from clawmetry import redaction
    if redaction._disabled():
        return value
    reasons = []

    def scrub(part, key=""):
        try:
            cleaned, why = redaction.scrub_payload(part, key)
        except Exception:
            cleaned, why = redaction.WITHHELD_ERROR, ["error"]
        reasons.extend(why)
        def keys_only(item):
            if isinstance(item, dict):
                output = {}
                for name, child in item.items():
                    if isinstance(name, str):
                        try:
                            name, errors = redaction.scrub_payload(name)
                        except Exception:
                            name, errors = redaction.WITHHELD_ERROR, ["error"]
                        reasons.extend(errors)
                    output[name] = keys_only(child)
                return output
            if isinstance(item, list):
                return [keys_only(child) for child in item]
            return item
        return keys_only(cleaned)

    def fields(part, structural):
        if not isinstance(part, dict):
            return scrub(part)
        output = {}
        for key, item in part.items():
            clean_key = key if key in structural else scrub(key)
            if not isinstance(clean_key, str):
                clean_key = redaction.WITHHELD_ERROR
            output[clean_key] = (item if key in structural and isinstance(item, (str, int, float, bool, type(None)))
                                 else scrub(item, key))
        return output

    if not isinstance(value, dict):
        return scrub(value)
    special = {"cliSessionIds"} if index else {"message"}
    result = fields({key: part for key, part in value.items() if key not in special},
                    _INDEX if index else _ENVELOPE)
    if index and isinstance(value.get("cliSessionIds"), dict):
        result["cliSessionIds"] = {key: item for key, item in value["cliSessionIds"].items()
                                   if isinstance(key, str) and isinstance(item, str)}
    if not index and isinstance(value.get("message"), dict):
        message = value["message"]
        result["message"] = fields({key: part for key, part in message.items() if key not in {"content", "usage"}}, _MESSAGE)
        if isinstance(message.get("content"), list):
            result["message"]["content"] = [fields(block, _BLOCK if block.get("type") in
                {"toolCall", "tool_use", "toolResult", "tool_result"} else frozenset({"type"}))
                if isinstance(block, dict) else scrub(block) for block in message["content"]]
        elif "content" in message:
            result["message"]["content"] = scrub(message["content"], "content")
        if isinstance(message.get("usage"), dict):
            usage = message["usage"]
            clean_usage = {}
            for key, part in usage.items():
                if key in _USAGE and isinstance(part, (int, float)) and not isinstance(part, bool):
                    clean_usage[key] = part
                elif key == "cost" and isinstance(part, (int, float)):
                    clean_usage[key] = part
                elif key == "cost" and isinstance(part, dict):
                    costs = {}
                    for name, amount in part.items():
                        if name in {"total", "input", "output", "cacheRead", "cacheWrite"} and isinstance(amount, (int, float)):
                            costs[name] = amount
                        else:
                            cleaned = scrub({name: amount})
                            if isinstance(cleaned, dict):
                                costs.update(cleaned)
                    clean_usage[key] = costs
                else:
                    cleaned = scrub({key: part})
                    if isinstance(cleaned, dict):
                        clean_usage.update(cleaned)
            result["message"]["usage"] = clean_usage
        elif "usage" in message:
            result["message"]["usage"] = scrub(message["usage"], "usage")
    if reasons:
        result[redaction.REDACTION_MARKER_KEY] = {"status": "partial", "withheld": sorted(set(reasons))}
        log.warning("Native mirror fields withheld because strict redaction could not complete")
    return result


def policy_signature():
    import hashlib
    import json
    from clawmetry import redaction
    global _ENGINE_DIGEST
    if _ENGINE_DIGEST is None:
        import marshal
        import re
        functions = [(name, marshal.dumps(part.__code__).hex()) for name, part in vars(redaction).items()
                     if callable(part) and getattr(part, "__module__", None) == redaction.__name__ and hasattr(part, "__code__")]
        patterns = [(name, part.pattern) for name, part in vars(redaction).items() if isinstance(part, re.Pattern)]
        _ENGINE_DIGEST = hashlib.sha256(json.dumps([sorted(functions), sorted(patterns)]).encode()).hexdigest()
    return hashlib.sha256(json.dumps({"version": 1, "engine": _ENGINE_DIGEST, "disabled": redaction._disabled(),
        "pii": redaction.pii_status()}, sort_keys=True).encode()).hexdigest()


def _prefix_digest(path, limit):
    import hashlib
    with path.open("rb") as stream:
        return hashlib.sha256(stream.read(limit)).hexdigest()


def _stamp(path):
    stat = path.stat()
    return [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns]


def mark_clean(path, state):
    from pathlib import Path
    path = Path(path)
    if path.is_file():
        state.setdefault("openclaw_mirror_privacy", {})[str(path.resolve())] = {
            "policy": policy_signature(), "complete": _stamp(path)}


def owned_directory(directory):
    from pathlib import Path
    from clawmetry.openclaw_sqlite import mirror_root
    base, directory = Path(mirror_root()).absolute(), Path(directory).absolute()
    try:
        relative = directory.relative_to(base)
    except ValueError:
        return False
    current = base
    if current.is_symlink():
        return False
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            return False
    return True


def migrate_cache(directory, state, budget):
    """Rewrite only sanitized bytes; source replacement is atomic and bounded."""
    import hashlib
    import json
    import os
    import tempfile
    from pathlib import Path
    from clawmetry import redaction
    from clawmetry.native_journal import checkpoint, matches, read_page, MAX_RECORD_BYTES
    if redaction._disabled():
        return True
    directory = Path(directory)
    if not owned_directory(directory):
        log.warning("Native cache migration refused an unsupported symlink or cache root")
        return False
    policy = policy_signature()
    catalog = state.setdefault("openclaw_mirror_privacy", {})
    files = sorted(path for path in directory.iterdir() if path.is_file() and not path.is_symlink() and
        (".jsonl" in path.name or path.name == "sessions.json") and not path.name.startswith(".cm-scrub-"))
    turns = state.setdefault("openclaw_mirror_privacy_turn", {})
    previous_name = str(turns.get(str(directory.resolve()), ""))
    ordered = [path for path in files if path.name > previous_name] + [path for path in files if path.name <= previous_name]
    referenced = {part.get("temp") for part in catalog.values() if isinstance(part, dict) and part.get("policy") == policy}
    for stage in directory.glob(".cm-scrub-*"):
        if stage.name not in referenced and stage.is_file():
            stage.unlink()
    complete = True
    for path in ordered:
        stamp = _stamp(path)
        key = str(path.resolve())
        previous = catalog.get(key) or {}
        if previous.get("policy") == policy and previous.get("complete") == stamp:
            continue
        complete = False
        import time
        if budget["rows"] <= 0 or budget["bytes"] < MAX_RECORD_BYTES + 1 or time.monotonic() >= budget["deadline"]:
            break
        turns[str(directory.resolve())] = path.name
        saved = previous if previous.get("policy") == policy else {}
        temp_name = saved.get("temp")
        if not isinstance(temp_name, str) or Path(temp_name).name != temp_name or not temp_name.startswith(".cm-scrub-"):
            temp_name = None
        temp = directory / temp_name if temp_name else None
        if temp is None or not temp.is_file() or temp.stat().st_size < int(saved.get("written", 0)):
            descriptor, temp_name = tempfile.mkstemp(prefix=".cm-scrub-", dir=directory)
            os.close(descriptor)
            temp = Path(temp_name)
            saved = {"policy": policy, "temp": temp.name, "written": 0, "cursor": {}}
        with temp.open("r+b") as output:
            output.truncate(int(saved.get("written", 0)))
            output.seek(0, 2)
            if path.name == "sessions.json":
                # Native-backed indexes are rebuilt from typed SQL columns.
                # An orphan legacy index still gets a fail-closed migration.
                output.seek(0)
                output.truncate()
                raw = path.read_bytes() if path.stat().st_size <= MAX_RECORD_BYTES else None
                try:
                    index = json.loads(raw) if raw is not None else None
                except (ValueError, RecursionError):
                    index = None
                if isinstance(index, dict):
                    clean = {native_key: scrub_record(entry, index=True)
                             for native_key, entry in index.items()}
                else:
                    clean = {"clawmetry.index_coverage": {"status": "withheld",
                        "reason": "legacy_index_exceeds_decode_budget_or_is_invalid",
                        "source_bytes": path.stat().st_size,
                        "source_locator_hash": hashlib.sha256(key.encode()).hexdigest(),
                        "source_prefix_digest": _prefix_digest(path, MAX_RECORD_BYTES),
                        "digest_algorithm": "sha256-prefix-1MiB", "identity_verified": False,
                        "payload_complete": False}}
                encoded = json.dumps(clean, separators=(",", ":")).encode()
                output.write(encoded)
                candidate = {"offset": path.stat().st_size,
                             "anchor": checkpoint(path, path.stat().st_size)}
                budget["rows"] -= 1
                budget["bytes"] -= len(raw or b"")
                coverage = []
            else:
                page = read_page(path, saved.get("cursor") or {}, records=min(256, budget["rows"]),
                                 byte_limit=min(budget["bytes"], 2 * 1024 * 1024))
                candidate = page["cursor"]
                # Source changes invalidate the old staging result, not history.
                if candidate.get("generation", 0) != (saved.get("cursor") or {}).get("generation", 0):
                    output.seek(0)
                    output.truncate()
                for record in page["records"]:
                    output.write(json.dumps(scrub_record(record), separators=(",", ":")).encode() + b"\n")
                coverage = page["coverage"]
                for item in coverage:
                    marker = {"type": "clawmetry.source.withheld", "clawmetry.source_coverage": dict(item,
                        source_locator_hash=hashlib.sha256(key.encode()).hexdigest(),
                        source_kind="legacy_app_cache")}
                    output.write(json.dumps(marker, separators=(",", ":")).encode() + b"\n")
                budget["rows"] -= page["records_read"]
                budget["bytes"] -= page["bytes_read"]
            output.flush()
            os.fsync(output.fileno())
            saved.update(cursor=candidate, written=output.tell())
        catalog[key] = saved
        if coverage:
            saved.setdefault("withheld", []).extend(coverage)
            log.warning("Legacy native mirror contains withheld records; full content coverage remains partial")
        if candidate.get("scan") or candidate["offset"] < path.stat().st_size:
            continue
        if not matches(path, candidate["anchor"], candidate["offset"]):
            continue
        os.replace(temp, path)
        catalog[key] = {"policy": policy, "complete": _stamp(path),
                        "withheld": saved.get("withheld", [])}
    return complete or all((catalog.get(str(path.resolve())) or {}).get("complete") == _stamp(path)
                           and (catalog.get(str(path.resolve())) or {}).get("policy") == policy for path in files)


def migrate_legacy_caches(root, state, budget):
    """Include historical profiles/agents even if their native store is gone."""
    import time
    from pathlib import Path
    from clawmetry.native_journal import MAX_RECORD_BYTES
    root = Path(root)
    if not root.is_dir() or root.is_symlink():
        return
    directories = sorted(path for path in root.glob("**/sessions") if path.is_dir() and owned_directory(path))
    previous = str(state.get("openclaw_mirror_legacy_turn", ""))
    directories = [path for path in directories if str(path) > previous] + [path for path in directories if str(path) <= previous]
    for directory in directories:
        if budget["rows"] <= 0 or budget["bytes"] < MAX_RECORD_BYTES + 1 or time.monotonic() >= budget["deadline"]:
            break
        state["openclaw_mirror_legacy_turn"] = str(directory)
        quantum = dict(budget, rows=min(256, budget["rows"]), bytes=min(2 * 1024 * 1024, budget["bytes"]))
        original_rows, original_bytes = quantum["rows"], quantum["bytes"]
        try:
            migrate_cache(directory, state, quantum)
        except Exception as exc:
            log.warning("Legacy native cache migration deferred (%s)", type(exc).__name__)
            quantum["rows"] = quantum["bytes"] = 0
        budget["rows"] -= original_rows - quantum["rows"]
        budget["bytes"] -= original_bytes - quantum["bytes"]
