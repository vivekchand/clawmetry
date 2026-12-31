"""OCSF bridge for the evidence pack (REQ-EVD-OCSF-001).

Both directions are format, so both are tested as format: the two
documented OpenShell sample events ingest into a pack that verifies,
a tamper inside that pack is caught and named, an incident emits in
the Detection Finding shape, and the round trip (incident to OCSF to
pack entry to verified pack) returns the emitted event unchanged.
Malformed input is skipped and counted, never fatal.
"""
from __future__ import annotations

import json
import os
import sys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from clawmetry import evidence_pack as ep  # noqa: E402
from clawmetry import ocsf_bridge as ob  # noqa: E402

SESSION = {"session_id": "openshell:sandbox-1", "runtime": "openshell",
           "node_id": "node-1", "owner": "vivek@clawmetry.com",
           "started_at": "2026-12-31T09:00:00Z",
           "ended_at": "2026-12-31T09:05:00Z"}
PINNED_AT = "2026-12-31T10:00:00Z"

# The two sample events from OpenShell's OCSF documentation: an
# allowed and a denied network connection, trimmed of no load-bearing
# field.
ALLOWED = {
    "class_uid": 4001, "class_name": "Network Activity",
    "category_uid": 4, "category_name": "Network Activity",
    "activity_id": 1, "activity_name": "Open",
    "type_uid": 400101, "type_name": "Network Activity: Open",
    "severity_id": 1, "severity": "Informational",
    "status_id": 1, "status": "Success",
    "time": 1775014138811,
    "message": "CONNECT allowed api.github.com:443",
    "metadata": {"product": {"name": "OpenShell Sandbox Supervisor",
                             "vendor_name": "OpenShell", "version": "0.1.4"},
                 "version": "1.8.0"},
    "action_id": 1, "action": "Allowed",
    "disposition_id": 1, "disposition": "Allowed",
    "dst_endpoint": {"domain": "api.github.com", "port": 443},
    "actor": {"process": {"name": "/usr/bin/curl", "pid": 57}},
    "firewall_rule": {"name": "github_api", "type": "opa", "version": "3"},
}
DENIED = {
    "class_uid": 4001, "class_name": "Network Activity",
    "category_uid": 4, "category_name": "Network Activity",
    "activity_id": 1, "activity_name": "Open",
    "type_uid": 400101, "type_name": "Network Activity: Open",
    "severity_id": 3, "severity": "Medium",
    "status_id": 2, "status": "Failure",
    "time": 1791996125789,
    "message": "Transparent TCP denied before relay: network connections "
               "not allowed by policy",
    "status_detail": "transparent_tcp_policy_denied",
    "metadata": {"version": "1.8.0",
                 "product": {"name": "OpenShell Sandbox Supervisor",
                             "vendor_name": "OpenShell", "version": "0.1.4"},
                 "profiles": ["security_control", "network_proxy",
                              "container", "host"],
                 "uid": "b885957d-124a-4af7-9eef-75cc410ff070"},
    "device": {"hostname": "docker-desktop", "type_id": 99,
               "type": "Sandbox",
               "container": {"name": "docs-deny",
                             "uid": "3949f6fc-2b84-45b2-a631-46debe41d84f"}},
    "dst_endpoint": {"domain": "github.com", "ip": "198.18.0.2",
                     "port": 443},
    "actor": {"process": {"name": "/usr/bin/curl", "pid": 2187,
                          "cmd_line": "curl https://github.com"}},
    "firewall_rule": {"name": "-", "type": "opa", "version": "3"},
    "action_id": 2, "action": "Denied",
    "disposition_id": 2, "disposition": "Blocked",
}


def _jsonl(events):
    return "".join(json.dumps(e) + "\n" for e in events)


def _build_pack(tmp_path, events, key=None):
    entries, skipped = ob.entries_from_ocsf_events(events)
    assert skipped == 0
    out = tmp_path / "pack"
    result = ep.build_pack(SESSION, entries, out, key=key,
                           pinned_at=PINNED_AT)
    return out, result


def _records(out):
    return [json.loads(line)
            for line in (out / "records.jsonl").read_text().splitlines()
            if line.strip()]


# ── ingest: parsing and acceptance ──────────────────────────────────────────

def test_documented_openshell_events_are_accepted():
    events, skipped = ob.parse_ocsf_jsonl(_jsonl([ALLOWED, DENIED]))
    assert skipped == 0
    assert [e["class_uid"] for e in events] == [4001, 4001]
    assert events[0]["action"] == "Allowed"
    assert events[1]["disposition"] == "Blocked"


def test_parse_skips_bad_lines_and_counts_them():
    text = "\n".join([
        json.dumps(ALLOWED),
        "",
        "this is not json",
        json.dumps({"hello": "world"}),
        json.dumps({"class_uid": "4001", "time": 1,
                    "metadata": {"version": "1.8.0"}}),
        json.dumps(DENIED),
    ])
    events, skipped = ob.parse_ocsf_jsonl(text)
    assert len(events) == 2
    assert skipped == 3


def test_entry_carries_provenance_and_producer_payload():
    entry = ob.ocsf_event_to_entry(DENIED, 2)
    assert entry["kind"] == "ocsf_event"
    assert entry["event_id"] == "ocsf-b885957d-124a-4af7-9eef-75cc410ff070"
    assert entry["ts"] == "2026-10-14T16:42:05.789000Z"
    payload = entry["payload"]
    assert payload["dst_endpoint"]["domain"] == "github.com"
    assert payload["firewall_rule"]["name"] == "-"
    prov = payload["provenance"]
    assert prov["basis"] == "measured"
    assert prov["source"] == "ocsf:OpenShell Sandbox Supervisor"
    assert prov["class_uid"] == 4001
    assert prov["ocsf_version"] == "1.8.0"


def test_non_ocsf_objects_do_not_become_entries():
    assert ob.ocsf_event_to_entry({"class_uid": 4001}) is None
    assert ob.ocsf_event_to_entry("not a dict") is None
    entries, skipped = ob.entries_from_ocsf_events([ALLOWED, {"x": 1}])
    assert len(entries) == 1 and skipped == 1


def test_oversize_event_becomes_digest_stub():
    big = dict(ALLOWED)
    big["message"] = "x" * (ep.MAX_ENTRY_BYTES + 1024)
    entry = ob.ocsf_event_to_entry(big, 1)
    assert entry["payload"]["truncated"] is True
    assert entry["payload"]["class_uid"] == 4001
    assert len(entry["payload"]["sha256"]) == 64
    assert entry["payload"]["provenance"]["basis"] == "measured"


# ── ingest: the pack verifies, and a tamper is named ────────────────────────

def test_pack_of_ocsf_events_verifies(tmp_path):
    out, result = _build_pack(tmp_path, [ALLOWED, DENIED])
    assert result["record_count"] == 2
    verdict = ep.verify_pack(out)
    assert verdict["ok"], verdict["errors"]
    records = _records(out)
    assert [r["kind"] for r in records] == ["ocsf_event", "ocsf_event"]
    assert records[1]["payload"]["message"].startswith("Transparent TCP")


def test_signed_pack_of_ocsf_events_verifies_with_key(tmp_path):
    key_path = ep.generate_key(tmp_path / "key.hex")
    key = ep.load_key(key_path)
    out, _ = _build_pack(tmp_path, [ALLOWED], key=key)
    verdict = ep.verify_pack(out, key=key)
    assert verdict["ok"] and verdict["signature_checked"]


def test_tampered_ocsf_payload_is_detected_and_named(tmp_path):
    out, _ = _build_pack(tmp_path, [ALLOWED, DENIED])
    records = _records(out)
    records[1]["payload"]["dst_endpoint"]["domain"] = "evil.example.com"
    (out / "records.jsonl").write_text(
        "".join(json.dumps(r, sort_keys=True) + "\n" for r in records))
    verdict = ep.verify_pack(out)
    assert not verdict["ok"]
    named = [e for e in verdict["errors"]
             if "ocsf-b885957d" in e or "record 2" in e]
    assert named, verdict["errors"]


# ── emit: incidents as Detection Findings ───────────────────────────────────

INCIDENT = {
    "id": "inc-1", "kind": "stuck_loop", "session_id": "claude_code:abc",
    "runtime": "claude_code", "severity": "warning",
    "title": "claude_code looping: 5x identical Bash calls, no progress",
    "detail": "The agent repeated the same Bash call 5 times in a row.",
    "evidence": {"pattern": "identical", "tool": "Bash", "repeats": 5},
    "first_bad_step": 3, "ts": "2026-12-31T09:00:04Z",
    "frameworks": {"owasp_llm": ["LLM06"]},
}


def test_incident_emits_detection_finding_shape():
    finding = ob.incident_to_ocsf(INCIDENT)
    assert finding["class_uid"] == 2004
    assert finding["class_name"] == "Detection Finding"
    assert finding["category_uid"] == 2
    assert finding["type_uid"] == 200401
    assert finding["activity_id"] == 1
    assert finding["metadata"]["version"] == "1.8.0"
    assert finding["metadata"]["product"]["name"] == "ClawMetry"
    assert finding["metadata"]["uid"] == "inc-1"
    assert finding["finding_info"]["title"] == INCIDENT["title"]
    assert finding["finding_info"]["desc"] == INCIDENT["detail"]
    assert finding["time"] == 1798707604000
    claw = finding["unmapped"]["clawmetry"]
    assert claw["kind"] == "stuck_loop"
    assert claw["session_id"] == "claude_code:abc"
    assert claw["evidence"]["repeats"] == 5


def test_severity_mapping_is_honest():
    base = {"kind": "x", "title": "t", "detail": "d"}
    assert ob.incident_to_ocsf({**base, "severity": "info"})["severity_id"] == 1
    assert ob.incident_to_ocsf({**base, "severity": "warning"})["severity_id"] == 3
    assert ob.incident_to_ocsf({**base, "severity": "critical"})["severity_id"] == 5
    unknown = ob.incident_to_ocsf({**base, "severity": "banana"})
    assert unknown["severity_id"] == 0 and unknown["severity"] == "Unknown"
    missing = ob.incident_to_ocsf(base)
    assert missing["severity_id"] == 0 and "time" not in missing


def test_emitted_jsonl_is_one_finding_per_line():
    text = ob.incidents_to_ocsf_jsonl([INCIDENT, INCIDENT])
    lines = [json.loads(line) for line in text.splitlines()]
    assert len(lines) == 2
    assert all(line["class_uid"] == 2004 for line in lines)


# ── round trip: incident -> OCSF -> pack -> verified, payload intact ────────

def test_round_trip_incident_through_pack(tmp_path):
    finding = ob.incident_to_ocsf(INCIDENT)
    assert ob.is_ocsf_event(finding)
    out, _ = _build_pack(tmp_path, [finding])
    verdict = ep.verify_pack(out)
    assert verdict["ok"], verdict["errors"]
    payload = _records(out)[0]["payload"]
    assert payload["class_uid"] == 2004
    assert payload["finding_info"]["title"] == INCIDENT["title"]
    assert payload["unmapped"]["clawmetry"]["session_id"] == "claude_code:abc"
    assert payload["provenance"]["source"] == "ocsf:ClawMetry"
    # The emitted event survives the trip byte for byte in every field
    # the producer set; the pack adds only the provenance stamp.
    for key, value in finding.items():
        assert payload[key] == value
