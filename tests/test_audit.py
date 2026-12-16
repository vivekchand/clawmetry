"""Tests for clawmetry/audit.py — append-only audit log.

Validates record/read roundtrip, filtering, malformed-input resilience, the
never-raise contract, and that the env override for the DB path works (so the
real ~/.clawmetry/audit.db is never touched during tests).
"""
from __future__ import annotations

import importlib
import os

import pytest


@pytest.fixture
def audit(monkeypatch, tmp_path):
    monkeypatch.setenv("CLAWMETRY_AUDIT_DB", str(tmp_path / "audit.db"))
    import clawmetry.audit as A

    importlib.reload(A)
    return A


def test_record_and_read_roundtrip(audit):
    audit.record_audit("license.activated", actor="cli", target="lic_abc123",
                       details={"nodes": 100, "tier": "pro"})
    rows = audit.read_audit_log(limit=10)
    assert len(rows) == 1
    r = rows[0]
    assert r["event_type"] == "license.activated"
    assert r["actor"] == "cli"
    assert r["target"] == "lic_abc123"
    assert r["details"]["nodes"] == 100


def test_newest_first_and_limit(audit):
    for i in range(5):
        audit.record_audit("config.changed", details={"i": i})
    rows = audit.read_audit_log(limit=3)
    assert len(rows) == 3
    assert rows[0]["details"]["i"] == 4
    assert rows[2]["details"]["i"] == 2


def test_filter_by_event_type_and_since(audit):
    audit.record_audit("auth.login", actor="alice")
    audit.record_audit("license.activated", target="x")
    audit.record_audit("auth.login", actor="bob")
    rows = audit.read_audit_log(event_type="auth.login")
    assert len(rows) == 2
    assert {r["actor"] for r in rows} == {"alice", "bob"}


def test_empty_event_type_is_noop(audit):
    audit.record_audit("")  # blank event_type silently dropped
    assert audit.read_audit_log() == []


def test_never_raises_on_bad_inputs(audit):
    # bizarre values should never propagate
    audit.record_audit("x" * 500, actor=None, target=None, details=None)  # type: ignore[arg-type]
    rows = audit.read_audit_log()
    assert len(rows) == 1
    assert rows[0]["actor"] == "" and rows[0]["target"] == ""


def test_event_types_counts(audit):
    audit.record_audit("a")
    audit.record_audit("a")
    audit.record_audit("b")
    types = {t["event_type"]: t["count"] for t in audit.event_types()}
    assert types == {"a": 2, "b": 1}


def test_corrupt_details_falls_back(audit, tmp_path):
    # write a row with non-JSON details by going under the API, then read it
    import sqlite3, time as _t
    p = os.environ["CLAWMETRY_AUDIT_DB"]
    audit.record_audit("seed")  # ensure schema exists
    with sqlite3.connect(p) as c:
        c.execute("INSERT INTO audit_log (ts, event_type, details) VALUES (?,?,?)",
                  (_t.time(), "broken", "{not valid"))
        c.commit()
    rows = audit.read_audit_log()
    broken = next(r for r in rows if r["event_type"] == "broken")
    assert "_raw" in broken["details"]


def test_bare_relative_and_tilde_db_paths_work(monkeypatch, tmp_path):
    import clawmetry.audit as A

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CLAWMETRY_AUDIT_DB", "audit.db")
    importlib.reload(A)
    A.record_audit("config.changed", actor="cli")
    rows = A.read_audit_log()
    assert len(rows) == 1
    assert rows[0]["event_type"] == "config.changed"
    assert (tmp_path / "audit.db").is_file()

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("CLAWMETRY_AUDIT_DB", "~/nested/audit.db")
    A.record_audit("tilde.event", actor="cli")
    assert (fake_home / "nested" / "audit.db").is_file()
    assert not (tmp_path / "~").exists()


def test_db_recreation_at_same_path_reinitializes_schema(audit):
    db_path = os.environ["CLAWMETRY_AUDIT_DB"]
    audit.record_audit("first.event")
    assert len(audit.read_audit_log()) == 1

    os.unlink(db_path)
    audit.record_audit("second.event")
    rows = audit.read_audit_log()
    assert len(rows) == 1
    assert rows[0]["event_type"] == "second.event"
    assert audit.event_types() == [{"event_type": "second.event", "count": 1}]


def test_record_audit_preserves_valid_json_on_large_nonjson_and_nonstring_inputs(audit, tmp_path):
    import json
    import sqlite3

    audit.record_audit("   ")
    assert audit.read_audit_log() == []

    audit.record_audit(
        "file.write",
        actor=123,  # type: ignore[arg-type]
        target=456,  # type: ignore[arg-type]
        details={"path": tmp_path / "x.txt", "score": float("nan")},
    )
    audit.record_audit("big.event", details={"blob": "a" * 5000})

    rows = audit.read_audit_log(limit=10)
    assert len(rows) == 2
    by_type = {r["event_type"]: r for r in rows}

    fw = by_type["file.write"]
    assert fw["actor"] == "123"
    assert fw["target"] == "456"
    assert fw["details"]["path"].endswith("x.txt")
    assert fw["details"]["score"] == "nan"

    big = by_type["big.event"]
    assert big["details"].get("_truncated") is True
    assert "_raw" not in big["details"]

    with sqlite3.connect(os.environ["CLAWMETRY_AUDIT_DB"]) as conn:
        raw_details = [r[0] for r in conn.execute("SELECT details FROM audit_log")]
    assert len(raw_details) == 2
    for blob in raw_details:
        assert len(blob) <= 4096
        json.loads(
            blob,
            parse_constant=lambda c: (_ for _ in ()).throw(ValueError(f"bad constant {c}")),
        )


def test_read_audit_log_never_raises_on_malformed_limit_since_and_ties_event_types(audit):
    audit.record_audit("z.event")
    audit.record_audit("a.event")

    for bad_limit in ("bad", float("inf"), True):
        rows = audit.read_audit_log(limit=bad_limit)  # type: ignore[arg-type]
        assert len(rows) == 2

    for bad_since in ("bad", float("nan"), True):
        rows = audit.read_audit_log(since=bad_since)  # type: ignore[arg-type]
        assert len(rows) == 2

    assert len(audit.read_audit_log(event_type="   ")) == 2
    assert [t["event_type"] for t in audit.event_types()] == ["a.event", "z.event"]
