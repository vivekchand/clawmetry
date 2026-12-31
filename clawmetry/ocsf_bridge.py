"""OCSF bridge for the evidence pack (REQ-EVD-OCSF-001).

Two directions over one format, the Open Cybersecurity Schema
Framework v1.8.0:

- Ingest. Producers such as NVIDIA OpenShell emit every allow and
  deny decision as an OCSF event, and their own documentation is
  plain that the record is not durable: a bounded in-memory buffer
  per sandbox, best-effort export. This module turns those events
  into evidence pack entries (``clawmetry.evidence_pack``), so the
  decisions land inside a hash-chained, signed, replayable pack
  instead of a SIEM's best-effort intake or nowhere.
- Emit. A ClawMetry detector incident becomes an OCSF Detection
  Finding (class 2004), so a SIEM that already consumes OCSF
  consumes ClawMetry incidents the same way.

Ingest proves a record was not edited after it was packed. It says
nothing about whether the producer's event was true, and this module
never repeats it as a finding of fact: the payload is the producer's
own record, stamped with measured provenance naming the producer.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from clawmetry import __version__ as _VERSION
from clawmetry.evidence_pack import MAX_ENTRY_BYTES, canonical_json, digest

OCSF_VERSION = "1.8.0"
DETECTION_FINDING_CLASS_UID = 2004

# OCSF severity_id: 0 Unknown, 1 Informational, 2 Low, 3 Medium,
# 4 High, 5 Critical, 99 Other. The map covers the severity words the
# detector estate emits; anything else maps to 0 (Unknown), never to
# an invented level.
_SEVERITY = {
    "info": (1, "Informational"),
    "informational": (1, "Informational"),
    "low": (2, "Low"),
    "warning": (3, "Medium"),
    "medium": (3, "Medium"),
    "high": (4, "High"),
    "critical": (5, "Critical"),
}


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def is_ocsf_event(event: Any) -> bool:
    """Narrow acceptance rule for ingest, per the product record.

    An event is a JSON object with an integer ``class_uid``, a
    ``metadata.version`` in the OCSF 1.x line, and an integer
    epoch-millisecond ``time``. Everything else is skipped by the
    callers and counted, never raised on.
    """
    if not isinstance(event, dict):
        return False
    if not _is_int(event.get("class_uid")):
        return False
    metadata = event.get("metadata")
    if not isinstance(metadata, dict):
        return False
    version = metadata.get("version")
    if not isinstance(version, str) or not version.startswith("1."):
        return False
    return _is_int(event.get("time"))


def parse_ocsf_jsonl(text: str) -> tuple:
    """Parse OCSF JSONL text. Returns (events, skipped_line_count).

    Blank lines are ignored without counting. A line that is not
    JSON, or is JSON but not an OCSF event by the rule above, is
    skipped and counted: a foreign line in a collected log must not
    stop a pack build.
    """
    events: list = []
    skipped = 0
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            parsed = json.loads(line)
        except ValueError:
            skipped += 1
            continue
        if is_ocsf_event(parsed):
            events.append(parsed)
        else:
            skipped += 1
    return events, skipped


def _product_name(event: dict) -> str:
    product = (event.get("metadata") or {}).get("product") or {}
    name = product.get("name")
    return name if isinstance(name, str) and name.strip() else "unknown"


def _event_uid(event: dict, seq: int) -> str:
    uid = (event.get("metadata") or {}).get("uid")
    if isinstance(uid, str) and uid.strip():
        return f"ocsf-{uid}"
    return f"ocsf-event-{seq}"


def _iso_from_epoch_ms(ms: int) -> Optional[str]:
    try:
        return datetime.fromtimestamp(ms / 1000, timezone.utc) \
            .isoformat().replace("+00:00", "Z")
    except (OverflowError, OSError, ValueError):
        return None


def ocsf_event_to_entry(event: dict, seq: int = 1) -> Optional[dict]:
    """One OCSF event as one evidence pack entry, or None if the
    event fails the acceptance rule.

    The payload is the producer's event, unchanged, plus a
    ``provenance`` stamp in the pack's vocabulary: basis ``measured``
    (a record the producer wrote), source naming the product, and the
    event class. A payload over the pack's entry bound is replaced
    by a digest stub, the same shape the pack uses elsewhere, so the
    omission stays visible in the chain.
    """
    if not is_ocsf_event(event):
        return None
    payload = dict(event)
    payload["provenance"] = {
        "basis": "measured",
        "source": f"ocsf:{_product_name(event)}",
        "class_uid": event["class_uid"],
        "class_name": event.get("class_name"),
        "ocsf_version": (event.get("metadata") or {}).get("version"),
    }
    entry = {"kind": "ocsf_event", "payload": payload,
             "event_id": _event_uid(event, seq)}
    ts = _iso_from_epoch_ms(event["time"])
    if ts:
        entry["ts"] = ts
    if len(canonical_json(payload)) > MAX_ENTRY_BYTES:
        entry["payload"] = {
            "truncated": True,
            "sha256": digest(canonical_json(payload)),
            "event_type": "ocsf_event",
            "class_uid": event["class_uid"],
            "provenance": payload["provenance"],
        }
    return entry


def entries_from_ocsf_events(events: Iterable[dict]) -> tuple:
    """Pack entries for a stream of OCSF events.

    Returns (entries, skipped_count). Events that fail the
    acceptance rule are skipped and counted, never raised on.
    """
    entries: list = []
    skipped = 0
    for i, event in enumerate(events, 1):
        entry = ocsf_event_to_entry(event, i)
        if entry is None:
            skipped += 1
        else:
            entries.append(entry)
    return entries, skipped


# ── emit: ClawMetry incidents as OCSF Detection Findings ────────────────────

def _epoch_ms(value: Any) -> Optional[int]:
    if _is_int(value):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value * 1000)
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    return None


def incident_to_ocsf(incident: dict) -> dict:
    """Map one detector incident to an OCSF Detection Finding.

    The finding carries the incident's title and detail as its title
    and description, its severity in OCSF's scale, and the ClawMetry
    linkage (session, runtime, detector kind, evidence, framework
    tags) under ``unmapped``, which is where OCSF puts fields the
    schema does not define.
    """
    if not isinstance(incident, dict):
        raise ValueError("incident must be a dict")
    severity_id, severity = _SEVERITY.get(
        str(incident.get("severity") or "").strip().lower(),
        (0, "Unknown"))
    finding: dict = {
        "class_uid": DETECTION_FINDING_CLASS_UID,
        "class_name": "Detection Finding",
        "category_uid": 2,
        "category_name": "Findings",
        "activity_id": 1,
        "activity_name": "Create",
        "type_uid": DETECTION_FINDING_CLASS_UID * 100 + 1,
        "type_name": "Detection Finding: Create",
        "severity_id": severity_id,
        "severity": severity,
        "status_id": 1,
        "status": "New",
        "metadata": {
            "version": OCSF_VERSION,
            "product": {"name": "ClawMetry", "vendor_name": "ClawMetry",
                        "version": _VERSION},
        },
        "finding_info": {
            "title": incident.get("title") or incident.get("kind") or "",
            "desc": incident.get("detail") or "",
        },
        "unmapped": {
            "clawmetry": {
                "kind": incident.get("kind"),
                "session_id": incident.get("session_id"),
                "runtime": incident.get("runtime"),
                "evidence": incident.get("evidence"),
                "frameworks": incident.get("frameworks"),
                "first_bad_step": incident.get("first_bad_step"),
            },
        },
    }
    ts = _epoch_ms(incident.get("ts"))
    if ts is not None:
        finding["time"] = ts
    if incident.get("id"):
        finding["metadata"]["uid"] = str(incident["id"])
        finding["finding_info"]["uid"] = str(incident["id"])
    return finding


def incidents_to_ocsf_jsonl(incidents: Iterable[dict]) -> str:
    """OCSF JSONL for a stream of incidents, one finding per line."""
    lines = []
    for incident in incidents:
        if isinstance(incident, dict):
            lines.append(json.dumps(incident_to_ocsf(incident),
                                    sort_keys=True))
    return "".join(line + "\n" for line in lines)


# ── command line ────────────────────────────────────────────────────────────

def _main(argv=None) -> int:
    import argparse

    from clawmetry import evidence_pack

    parser = argparse.ArgumentParser(
        prog="clawmetry.ocsf_bridge",
        description="Bridge OCSF v1.8.0 events and the evidence pack.")
    sub = parser.add_subparsers(dest="command", required=True)
    i = sub.add_parser("ingest",
                       help="build an evidence pack from OCSF JSONL")
    i.add_argument("--input", required=True, help="OCSF JSONL file")
    i.add_argument("--session", required=True,
                   help="JSON file with the pack's session identity")
    i.add_argument("--out", required=True, help="pack directory to create")
    i.add_argument("--key-file", default=None)
    e = sub.add_parser("emit",
                       help="write ClawMetry incidents as OCSF JSONL")
    e.add_argument("--input", required=True,
                   help="JSON file holding a list of incident dicts")
    args = parser.parse_args(argv)

    if args.command == "ingest":
        text = Path(args.input).read_text(encoding="utf-8")
        events, skipped_lines = parse_ocsf_jsonl(text)
        entries, skipped_events = entries_from_ocsf_events(events)
        session = json.loads(Path(args.session).read_text(encoding="utf-8"))
        key = evidence_pack.load_key(args.key_file) if args.key_file else None
        result = evidence_pack.build_pack(session, entries, args.out, key=key)
        result["ocsf_events_ingested"] = len(entries)
        result["ocsf_lines_skipped"] = skipped_lines + skipped_events
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    incidents = json.loads(Path(args.input).read_text(encoding="utf-8"))
    print(incidents_to_ocsf_jsonl(incidents), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
