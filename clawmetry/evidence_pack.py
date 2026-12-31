"""Signed evidence pack v1 for digital sessions (REQ-EVD-PACK-001).

One session, one self-contained pack a third party can verify without a
ClawMetry account: the session's events, its approval records with
their provenance, and its detector incidents with provenance-labelled
scores, hash-chained into a journal and pinned by a
``clawmetry-session-manifest/v1`` manifest, with an HMAC-signed bundle
beside it.

The format is the edge evidence format, not a second one. The chain
rules are the edge journal's (``clawmetry_edge.journal``): canonical
JSON, ``hash`` over the record without the hash field, genesis of 64
zeroes. The manifest is the v1 pin with ``source: "records"`` (the
directory and robot projections live in ``session_manifest.py`` and the
edge repo). The bundle is the edge bundle shape: the pin, the records,
and an HMAC-SHA256 over the canonical pair, so the same verifier ideas
apply on both sides of the digital and physical line.

Honest limits, stated the same way the edge states them: the chain is
tamper-evident, not tamper-proof. Anyone holding the pack and the key
can rewrite and re-sign it, so the manifest receipt (the SHA-256 of
manifest.json) must be kept separately, and HMAC is symmetric: a
verifier needs the key through a trusted channel, or verifies the
chain only. A public-key signature scheme is a later slice.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from clawmetry.session_manifest import FORMAT as MANIFEST_FORMAT

PACK_FORMAT = "clawmetry-evidence-pack/v1"
GENESIS_HASH = "0" * 64
MAX_ENTRY_BYTES = 64 * 1024
_DIGEST = re.compile(r"[0-9a-f]{64}")
_UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?Z")
_METADATA_KEYS = ("agent_id", "task_id", "started_at", "ended_at")
_SIGNATURE_ALGORITHM = "HMAC-SHA256"


def canonical_json(data: Any) -> bytes:
    """The edge journal's canonical form. One form everywhere, on purpose."""
    return json.dumps(data, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True).encode("utf-8")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def record_hash(record: dict) -> str:
    body = {k: v for k, v in record.items() if k != "hash"}
    return hashlib.sha256(canonical_json(body)).hexdigest()


def _is_digest(value: Any) -> bool:
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


# ── keys (edge device-key shape: hex in a 0o600 file) ───────────────────────

def generate_key(path) -> Path:
    path = Path(path)
    if path.exists():
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, (secrets.token_bytes(32).hex() + "\n").encode("ascii"))
    finally:
        os.close(fd)
    os.chmod(path, 0o600)
    return path


def load_key(path) -> bytes:
    text = Path(path).read_bytes().decode("ascii").strip()
    key = bytes.fromhex(text)
    if len(key) < 16:
        raise ValueError("evidence pack key is too short")
    return key


# ── redaction ───────────────────────────────────────────────────────────────

def _redact_value(value: Any) -> Any:
    """Apply the ingest redactor (secrets, then PII) to every string."""
    from clawmetry.redaction import redact_text
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {k: _redact_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_value(v) for v in value]
    return value


# ── records ─────────────────────────────────────────────────────────────────

def _chain(entries: list) -> list:
    records = []
    prev_hash = GENESIS_HASH
    seen_ids = set()
    for seq, entry in enumerate(entries, 1):
        event_id = entry.get("event_id") or f"{entry['kind']}-{seq}"
        if event_id in seen_ids:
            raise ValueError(f"duplicate event_id {event_id!r}")
        seen_ids.add(event_id)
        record = {"seq": seq, "event_id": event_id, "kind": entry["kind"],
                  "payload": entry["payload"]}
        if entry.get("ts"):
            record["ts"] = entry["ts"]
        record["prev_hash"] = prev_hash
        record["hash"] = record_hash(record)
        prev_hash = record["hash"]
        records.append(record)
    return records


def _project_record(record: dict) -> dict:
    """The manifest projection of one record (edge project_record)."""
    body = {k: v for k, v in record.items() if k not in ("seq", "prev_hash", "hash")}
    return {"event_id": record["event_id"], "seq": record["seq"],
            "hash": record["hash"],
            "content_sha256": digest(canonical_json(body))}


def _sign(key: bytes, pin: dict, records: list) -> str:
    body = canonical_json({"manifest": pin, "records": records})
    return hmac.new(key, body, hashlib.sha256).hexdigest()


# ── entry assembly from store-shaped session data ───────────────────────────

def entries_from_session(session: dict, events: Iterable[dict] = (),
                         approvals: Iterable[dict] = (),
                         incidents: Iterable[dict] = ()) -> list:
    """Assemble pack entries from a session and its recorded streams.

    The first entry is always the session identity block. Approvals are
    stamped as measured provenance (a recorded human decision) and
    detector incidents as derived (an exact rule over measured inputs),
    per clawmetry.provenance, unless the caller already stamped them.
    Entry payloads over the size bound are replaced by a digest stub:
    the gap stays visible in the chain instead of vanishing.
    """
    identity = {"session_id": session.get("session_id"),
                "runtime": session.get("runtime"),
                "node_id": session.get("node_id"),
                "owner": session.get("owner"),
                "started_at": session.get("started_at"),
                "ended_at": session.get("ended_at")}
    entries = [{"kind": "session", "payload": identity}]

    def _bounded(kind: str, payload: dict, event_id: str, ts: Any) -> dict:
        if len(canonical_json(payload)) > MAX_ENTRY_BYTES:
            payload = {"truncated": True,
                       "sha256": digest(canonical_json(payload)),
                       "event_type": payload.get("event_type")}
        entry = {"kind": kind, "payload": payload, "event_id": event_id}
        if ts:
            entry["ts"] = ts
        return entry

    for i, event in enumerate(events, 1):
        if not isinstance(event, dict):
            continue
        entries.append(_bounded("event", event,
                                str(event.get("id") or f"event-{i}"),
                                event.get("ts")))
    for i, approval in enumerate(approvals, 1):
        if not isinstance(approval, dict):
            continue
        payload = dict(approval)
        payload.setdefault("provenance",
                           {"basis": "measured", "source": "approval_record"})
        entries.append(_bounded("approval", payload,
                                str(approval.get("id") or f"approval-{i}"),
                                approval.get("created_at")))
    for i, incident in enumerate(incidents, 1):
        if not isinstance(incident, dict):
            continue
        payload = dict(incident)
        payload.setdefault("score_provenance", {
            "basis": "derived", "source": "clawmetry.detectors",
            "detector": incident.get("kind")})
        entries.append(_bounded("incident", payload,
                                str(incident.get("id") or f"incident-{i}"),
                                incident.get("ts")))
    return entries


# ── build ───────────────────────────────────────────────────────────────────

def _session_block(session: dict) -> dict:
    session_id = session.get("session_id")
    if not isinstance(session_id, str) or not session_id.strip():
        raise ValueError("session_id is required")
    metadata = {}
    for key in _METADATA_KEYS:
        value = session.get(key)
        if value is not None:
            metadata[key] = value
    return {"kind": "digital", "session_id": session_id, "site_ids": [],
            "robot_ids": [], "metadata": metadata}


def build_pack(session: dict, entries: list, out_dir, *,
               key: Optional[bytes] = None, pinned_at: Optional[str] = None,
               redact: bool = True) -> dict:
    """Write a pack directory and return its summary (paths + receipt).

    Layout: ``records.jsonl`` (the chained journal), ``manifest.json``
    (the v1 pin) and ``bundle.json`` (pin + records + HMAC signature,
    present only when a key is given). The manifest receipt is the
    SHA-256 of manifest.json; keep it outside the pack.
    """
    prepared = []
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("kind") \
                or not isinstance(entry.get("payload"), dict):
            raise ValueError("each entry needs a kind and a dict payload")
        payload = _redact_value(entry["payload"]) if redact else entry["payload"]
        prepared.append({**entry, "payload": payload})
    records = _chain(prepared)
    journal_bytes = b"".join(canonical_json(r) + b"\n" for r in records)
    pin = {
        "format": MANIFEST_FORMAT,
        "pinned_at": pinned_at or _utcnow(),
        "source": "records",
        "session": _session_block(session),
        "checks": {"chain": "pass",
                   "signature": "pass" if key else "na",
                   "files": "na"},
        "records": [_project_record(r) for r in records],
        "chain_head": records[-1]["hash"] if records else GENESIS_HASH,
        "journal_sha256": digest(journal_bytes),
        "bundle_manifest_sha256": None,
        "bundle_signature_sha256": None,
        "files": [],
    }
    _validate_pin(pin)

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths = {"records": out / "records.jsonl", "manifest": out / "manifest.json"}
    with open(paths["records"], "wb") as fh:
        fh.write(journal_bytes)
    pin_bytes = canonical_json(pin) + b"\n"
    fd = os.open(paths["manifest"], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(pin_bytes)
        fh.flush()
        os.fsync(fd)
    result = {"paths": {k: str(v) for k, v in paths.items()},
              "receipt_sha256": digest(pin_bytes),
              "record_count": len(records),
              "chain_head": pin["chain_head"]}
    if key:
        bundle = {"manifest": pin, "records": records,
                  "signature": {"algorithm": _SIGNATURE_ALGORITHM,
                                "value": _sign(key, pin, records)}}
        bundle_path = out / "bundle.json"
        bundle_path.write_text(
            json.dumps(bundle, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        result["paths"]["bundle"] = str(bundle_path)
    return result


# ── validation ──────────────────────────────────────────────────────────────

def _require(ok: bool) -> None:
    if not ok:
        raise ValueError("invalid evidence pack manifest")


def _validate_pin(pin: Any) -> None:
    _require(isinstance(pin, dict))
    _require(set(pin) == {"format", "pinned_at", "session", "source", "checks",
                          "records", "chain_head", "journal_sha256",
                          "bundle_manifest_sha256", "bundle_signature_sha256",
                          "files"})
    _require(pin["format"] == MANIFEST_FORMAT)
    _require(pin["source"] == "records")
    _require(isinstance(pin["pinned_at"], str)
             and _UTC.fullmatch(pin["pinned_at"]) is not None)
    session = pin["session"]
    _require(isinstance(session, dict)
             and set(session) == {"kind", "session_id", "site_ids",
                                  "robot_ids", "metadata"})
    _require(session["kind"] == "digital")
    _require(isinstance(session["session_id"], str)
             and bool(session["session_id"].strip()))
    _require(session["site_ids"] == [] and session["robot_ids"] == [])
    metadata = session["metadata"]
    _require(isinstance(metadata, dict)
             and set(metadata) <= set(_METADATA_KEYS))
    for key, value in metadata.items():
        if key.endswith("_id"):
            _require(isinstance(value, str) and bool(value.strip()))
        else:
            _require(isinstance(value, str)
                     and _UTC.fullmatch(value) is not None)
    checks = pin["checks"]
    _require(isinstance(checks, dict)
             and set(checks) == {"chain", "signature", "files"})
    _require(checks["chain"] == "pass" and checks["files"] == "na"
             and checks["signature"] in ("pass", "na"))
    _require(pin["files"] == [])
    _require(pin["bundle_manifest_sha256"] is None
             and pin["bundle_signature_sha256"] is None)
    _require(_is_digest(pin["journal_sha256"]))
    records = pin["records"]
    _require(isinstance(records, list) and bool(records))
    seen = set()
    for pos, entry in enumerate(records, 1):
        _require(isinstance(entry, dict)
                 and set(entry) == {"seq", "event_id", "hash", "content_sha256"})
        _require(entry["seq"] == pos)
        _require(_is_digest(entry["hash"]) and _is_digest(entry["content_sha256"]))
        _require(isinstance(entry["event_id"], str)
                 and bool(entry["event_id"].strip()))
        _require(entry["event_id"] not in seen)
        seen.add(entry["event_id"])
    _require(pin["chain_head"] == records[-1]["hash"])


# ── verify ──────────────────────────────────────────────────────────────────

def _chain_errors(records: list) -> list:
    errors = []
    prev_hash = GENESIS_HASH
    for index, record in enumerate(records):
        label = f"record {index + 1} (event_id {record.get('event_id')!r})"
        if not isinstance(record, dict):
            errors.append(f"record {index + 1}: not an object")
            prev_hash = ""
            continue
        if record.get("seq") != index + 1:
            errors.append(f"{label}: seq is {record.get('seq')!r}, "
                          f"expected {index + 1}")
        if record.get("prev_hash") != prev_hash:
            errors.append(f"{label}: prev_hash does not match previous hash")
        try:
            actual = record_hash(record)
        except Exception:
            actual = None
        if record.get("hash") != actual:
            errors.append(f"{label}: hash mismatch, record was modified")
        prev_hash = record.get("hash", "")
    return errors


def verify_pack(pack_dir, *, key: Optional[bytes] = None,
                receipt: Optional[str] = None) -> dict:
    """Verify a pack directory. Errors name the record or field at fault.

    Checks the manifest structure, the hash chain, the manifest's record
    projections, the journal digest, the manifest receipt when given,
    and the bundle signature when a key is given. Without the key the
    signature is reported as unchecked, not as passed.
    """
    errors: list = []
    warnings: list = []
    out = Path(pack_dir)
    signature_checked = False

    manifest_path = out / "manifest.json"
    try:
        manifest_bytes = manifest_path.read_bytes()
        pin = json.loads(manifest_bytes.decode("utf-8"))
    except (OSError, ValueError) as exc:
        return {"ok": False, "errors": [f"cannot read manifest: {exc}"],
                "warnings": [], "record_count": 0, "chain_head": None,
                "signature_checked": False}
    if receipt is not None:
        if not _is_digest(receipt):
            errors.append("supplied receipt is not a SHA-256 digest")
        elif not hmac.compare_digest(digest(manifest_bytes), receipt):
            errors.append("manifest receipt mismatch, manifest was modified "
                          "or the receipt belongs to another pack")
    try:
        _validate_pin(pin)
    except ValueError:
        errors.append("manifest fails clawmetry-session-manifest/v1 "
                      "validation for source 'records'")
        pin = pin if isinstance(pin, dict) else {}

    records_path = out / "records.jsonl"
    records: list = []
    try:
        raw = records_path.read_bytes()
        for line in raw.decode("utf-8").splitlines():
            if line.strip():
                records.append(json.loads(line))
    except (OSError, ValueError) as exc:
        errors.append(f"cannot read records: {exc}")
        raw = b""
    errors.extend(_chain_errors(records))
    if records and pin.get("journal_sha256") != digest(raw):
        errors.append("journal_sha256 mismatch, records file was modified")
    projections = pin.get("records") or []
    if len(projections) != len(records):
        errors.append(f"manifest lists {len(projections)} records, "
                      f"records file holds {len(records)}")
    for pos, (entry, record) in enumerate(zip(projections, records), 1):
        if not isinstance(record, dict):
            continue
        label = f"manifest record {pos} (event_id {entry.get('event_id')!r})"
        if entry.get("event_id") != record.get("event_id"):
            errors.append(f"{label}: event_id does not match the records file")
        if entry.get("hash") != record.get("hash"):
            errors.append(f"{label}: hash does not match the records file")
        elif entry.get("content_sha256") != _project_record(record)["content_sha256"]:
            errors.append(f"{label}: content hash mismatch, record was modified")
    chain_head = records[-1].get("hash") if records and isinstance(records[-1], dict) \
        else GENESIS_HASH
    if pin.get("chain_head") not in (None, chain_head):
        errors.append("manifest chain_head does not match the records file")

    bundle_path = out / "bundle.json"
    if bundle_path.is_file():
        try:
            bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            errors.append(f"cannot read bundle: {exc}")
            bundle = None
        if bundle is not None:
            if bundle.get("manifest") != pin:
                errors.append("bundle manifest does not match manifest.json")
            bundle_records = bundle.get("records")
            if bundle_records != records:
                errors.append("bundle records do not match records.jsonl")
            signature = bundle.get("signature") or {}
            if signature.get("algorithm") != _SIGNATURE_ALGORITHM \
                    or not _is_digest(signature.get("value", "")):
                errors.append("bundle signature is missing or malformed")
            elif key is None:
                warnings.append("bundle signature was not checked "
                                "(no key supplied)")
            else:
                signature_checked = True
                expected = _sign(key, pin, records)
                if not hmac.compare_digest(expected, signature["value"]):
                    errors.append("signature mismatch, bundle was modified "
                                  "or key is wrong")
    else:
        warnings.append("pack has no signed bundle (bundle.json absent)")

    return {"ok": not errors, "errors": errors, "warnings": warnings,
            "record_count": len(records), "chain_head": chain_head,
            "signature_checked": signature_checked}


# ── command line ────────────────────────────────────────────────────────────

def _main(argv=None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        prog="clawmetry.evidence_pack",
        description="Build or verify a signed evidence pack v1.")
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build", help="build a pack from a session export JSON")
    b.add_argument("--input", required=True,
                   help='JSON file: {"session": {...}, "entries": [...]}')
    b.add_argument("--out", required=True, help="pack directory to create")
    b.add_argument("--key-file", default=None)
    b.add_argument("--no-redact", action="store_true")
    v = sub.add_parser("verify", help="verify a pack directory")
    v.add_argument("pack_dir")
    v.add_argument("--key-file", default=None)
    v.add_argument("--receipt", default=None)
    args = parser.parse_args(argv)

    if args.command == "build":
        data = json.loads(Path(args.input).read_text(encoding="utf-8"))
        key = load_key(args.key_file) if args.key_file else None
        result = build_pack(data["session"], data["entries"], args.out,
                            key=key, redact=not args.no_redact)
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    key = load_key(args.key_file) if args.key_file else None
    result = verify_pack(args.pack_dir, key=key, receipt=args.receipt)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(_main())
