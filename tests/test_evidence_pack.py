"""Signed evidence pack v1 for digital sessions (REQ-EVD-PACK-001).

A pack must verify as built, and every tamper must be caught and named:
an edited payload, a deleted record, a reordered pair, an edited
manifest, a wrong signing key. Provenance stamps and redaction are
part of the format, so they are tested as format.
"""
from __future__ import annotations

import json
import os
import sys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from clawmetry import evidence_pack as ep  # noqa: E402

SESSION = {"session_id": "claude_code:pack-1", "runtime": "claude_code",
           "node_id": "node-1", "owner": "vivek@clawmetry.com",
           "started_at": "2026-12-31T09:00:00Z",
           "ended_at": "2026-12-31T09:05:00Z"}
PINNED_AT = "2026-12-31T10:00:00Z"


def _entries():
    return ep.entries_from_session(
        SESSION,
        events=[
            {"id": "e1", "ts": "2026-12-31T09:00:01Z",
             "event_type": "tool_call",
             "data": {"tool": "Bash", "args": {"command": "git status"}}},
            {"id": "e2", "ts": "2026-12-31T09:00:02Z",
             "event_type": "tool_call",
             "data": {"tool": "Bash",
                      "args": {"command": "rm -rf /tmp/build"}}},
        ],
        approvals=[
            {"id": "a1", "decision": "approved", "decision_reason": "cleanup",
             "created_at": "2026-12-31T09:00:03Z"},
        ],
        incidents=[
            {"id": "i1", "kind": "stuck_loop", "severity": "warning",
             "ts": "2026-12-31T09:00:04Z"},
        ])


def _build(tmp_path, key=None):
    out = tmp_path / "pack"
    result = ep.build_pack(SESSION, _entries(), out, key=key,
                           pinned_at=PINNED_AT)
    return out, result


def _records(out):
    return [json.loads(line)
            for line in (out / "records.jsonl").read_text().splitlines()
            if line.strip()]


def _write_records(out, records):
    (out / "records.jsonl").write_bytes(
        b"".join(ep.canonical_json(r) + b"\n" for r in records))


def test_pack_verifies_as_built(tmp_path):
    out, result = _build(tmp_path)
    check = ep.verify_pack(out, receipt=result["receipt_sha256"])
    assert check["ok"], check["errors"]
    assert check["record_count"] == 5  # session + 2 events + approval + incident
    assert check["signature_checked"] is False
    assert any("no signed bundle" in w for w in check["warnings"])


def test_signed_pack_verifies_with_key_and_names_wrong_key(tmp_path):
    key_path = ep.generate_key(tmp_path / "device.key")
    key = ep.load_key(key_path)
    out, result = _build(tmp_path, key=key)
    check = ep.verify_pack(out, key=key, receipt=result["receipt_sha256"])
    assert check["ok"], check["errors"]
    assert check["signature_checked"] is True
    wrong = bytes(reversed(key))
    bad = ep.verify_pack(out, key=wrong)
    assert not bad["ok"]
    assert any("signature mismatch" in e for e in bad["errors"])


def test_manifest_shape_is_the_v1_pin(tmp_path):
    out, _result = _build(tmp_path)
    pin = json.loads((out / "manifest.json").read_text())
    assert pin["format"] == "clawmetry-session-manifest/v1"
    assert pin["source"] == "records"
    assert pin["session"]["kind"] == "digital"
    assert pin["session"]["session_id"] == SESSION["session_id"]
    assert pin["checks"] == {"chain": "pass", "signature": "na", "files": "na"}
    assert pin["records"][0]["seq"] == 1
    assert set(pin["records"][0]) == {"seq", "event_id", "hash", "content_sha256"}


def test_tampered_payload_is_detected_and_named(tmp_path):
    out, _result = _build(tmp_path)
    records = _records(out)
    records[2]["payload"]["data"]["args"]["command"] = "rm -rf /"
    _write_records(out, records)
    check = ep.verify_pack(out)
    assert not check["ok"]
    assert any("record 3" in e and "e2" in e and "hash mismatch" in e
               for e in check["errors"]), check["errors"]


def test_deleted_record_is_detected(tmp_path):
    out, _result = _build(tmp_path)
    records = _records(out)
    del records[1]
    _write_records(out, records)
    check = ep.verify_pack(out)
    assert not check["ok"]
    assert any("seq" in e or "prev_hash" in e for e in check["errors"])


def test_reordered_records_are_detected(tmp_path):
    out, _result = _build(tmp_path)
    records = _records(out)
    records[1], records[2] = records[2], records[1]
    _write_records(out, records)
    check = ep.verify_pack(out)
    assert not check["ok"]
    assert check["errors"]


def test_edited_manifest_fails_the_receipt(tmp_path):
    out, result = _build(tmp_path)
    pin = json.loads((out / "manifest.json").read_text())
    pin["session"]["session_id"] = "claude_code:someone-else"
    (out / "manifest.json").write_text(json.dumps(pin, indent=2) + "\n")
    check = ep.verify_pack(out, receipt=result["receipt_sha256"])
    assert not check["ok"]
    assert any("receipt mismatch" in e for e in check["errors"])


def test_provenance_stamps_land_on_approvals_and_incidents(tmp_path):
    out, _result = _build(tmp_path)
    by_kind = {r["kind"]: r for r in _records(out)}
    assert by_kind["approval"]["payload"]["provenance"] == {
        "basis": "measured", "source": "approval_record"}
    prov = by_kind["incident"]["payload"]["score_provenance"]
    assert prov["basis"] == "derived"
    assert prov["detector"] == "stuck_loop"
    assert by_kind["session"]["payload"]["runtime"] == "claude_code"


def test_secret_shaped_payload_text_is_redacted_before_chaining(tmp_path):
    entries = _entries()
    entries.append({"kind": "event", "event_id": "e-secret",
                    "payload": {"note": "key is sk-1234567890abcdefghijklmnop"}})
    out = tmp_path / "pack"
    ep.build_pack(SESSION, entries, out, pinned_at=PINNED_AT)
    raw = (out / "records.jsonl").read_text()
    assert "sk-1234567890abcdefghijklmnop" not in raw
    assert ep.verify_pack(out)["ok"]


def test_oversize_payload_becomes_a_digest_stub(tmp_path):
    big = {"blob": "x" * (ep.MAX_ENTRY_BYTES + 10)}
    entries = ep.entries_from_session(SESSION, events=[
        {"id": "big1", "event_type": "tool_result", "data": big}])
    stub = entries[1]["payload"]
    assert stub["truncated"] is True and len(stub["sha256"]) == 64
    out = tmp_path / "pack"
    ep.build_pack(SESSION, entries, out, pinned_at=PINNED_AT)
    assert ep.verify_pack(out)["ok"]


def test_cli_build_and_verify_round_trip(tmp_path):
    src = tmp_path / "export.json"
    src.write_text(json.dumps({"session": SESSION, "entries": _entries()}))
    out = tmp_path / "pack"
    assert ep._main(["build", "--input", str(src), "--out", str(out)]) == 0
    assert ep._main(["verify", str(out)]) == 0
    records = _records(out)
    records[0]["payload"]["owner"] = "mallory@example.com"
    _write_records(out, records)
    assert ep._main(["verify", str(out)]) == 1
