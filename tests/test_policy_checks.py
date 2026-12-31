"""Policy blast radius and the audited auto-approval tier
(REQ-GOV-PCHK-001).

The blast-radius cases are static and exact: a candidate whose
surface is already covered by the set in force reports no new
surface; a new host in an allow rule is a high finding naming the
host; a catch-all allow is high. The tier cases run over synthetic
history rows in the events-table shape (the same builders as
test_policy_replay.py): a narrow opted-in policy whose surface is
already covered and whose matches are rare and consistent earns a
record; each way the checks can fail defers to a human with the
reason named. The record is written into a real local store and
read back with its basis intact.
"""
from __future__ import annotations

import importlib
import os
import sys

import pytest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from clawmetry import policy_checks as pc  # noqa: E402


# ── history rows, events-table shape ────────────────────────────────────────

def _row(eid, sid, ts, tool_blocks, flavor="openclaw"):
    blocks = []
    for i, (name, args) in enumerate(tool_blocks):
        if flavor == "claude":
            blocks.append({"type": "tool_use", "id": f"{eid}-{i}",
                           "name": name, "input": args})
        else:
            blocks.append({"type": "toolCall", "id": f"{eid}-{i}",
                           "name": name, "arguments": args})
    return {"id": eid, "session_id": sid, "ts": ts,
            "event_type": "message",
            "data": {"type": "message",
                     "message": {"role": "assistant", "content": blocks}}}


def _history(matching, other, match_cmd="rm -rf /tmp/scratch"):
    """matching rows hit the candidate; other rows are ordinary calls."""
    rows = []
    for i in range(matching):
        rows.append(_row(f"m{i}", "claude_code:s1", "2026-06-01T00:00:00Z",
                         [("Bash", {"command": match_cmd})], flavor="claude"))
    for i in range(other):
        cmd = ["ls -la", "git status", "cat README.md"][i % 3]
        rows.append(_row(f"o{i}", "claude_code:s1", "2026-06-01T00:00:00Z",
                         [("Bash", {"command": cmd})], flavor="claude"))
    return rows


# ── blast radius ────────────────────────────────────────────────────────────

def test_blast_radius_covered_allow_rule_is_clean():
    existing = [{"name": "allow-status",
                 "match": {"tool": "exec", "command_regex": "git status"},
                 "action": "approve"}]
    candidate = {"name": "allow-status-again",
                 "match": {"tool": "exec", "command_regex": "git status"},
                 "action": "approve"}
    out = pc.blast_radius(candidate, existing)
    assert out["ok"] is True
    assert out["direction"] == "allows"
    assert out["new_surface"] == {"tools": [], "hosts": [], "paths": [],
                                  "destructive_verbs": []}
    assert out["clean"] is True
    assert out["policy_id"].startswith("sha256:")


def test_blast_radius_new_host_in_allow_rule_is_high():
    candidate = {"name": "allow-api",
                 "match": {"tool": "exec",
                           "command_regex": "curl https://api.example.com/v1"},
                 "action": "approve"}
    out = pc.blast_radius(candidate, [])
    assert out["new_surface"]["hosts"] == ["api.example.com"]
    highs = [f for f in out["findings"] if f["severity"] == "high"]
    assert any(f["kind"] == "new_hosts" for f in highs)
    assert out["clean"] is False


def test_blast_radius_catch_all_allow_is_high():
    candidate = {"name": "allow-all", "match": {}, "action": "approve"}
    out = pc.blast_radius(candidate, [])
    assert out["surface"]["matches_everything"] is True
    assert any(f["kind"] == "catch_all" and f["severity"] == "high"
               for f in out["findings"])
    assert out["clean"] is False


def test_blast_radius_gating_candidate_reports_pauses():
    candidate = {"name": "gate-deploys",
                 "match": {"tool": "exec", "command_regex": "kubectl apply"},
                 "action": "require_approval"}
    out = pc.blast_radius(candidate, [])
    assert out["direction"] == "pauses"
    assert out["new_surface"]["tools"] == ["exec"]
    # Newly pausing a tool is an operational note, not a grant.
    assert out["clean"] is True


def test_blast_radius_destructive_verb_in_gating_pattern_is_info():
    candidate = {"name": "gate-rm",
                 "match": {"tool": "exec", "command_regex": r"rm\s+-rf"},
                 "action": "require_approval"}
    out = pc.blast_radius(candidate, [])
    infos = [f for f in out["findings"]
             if f["kind"] == "covers_destructive_verbs"]
    assert infos and infos[0]["severity"] == "info"
    assert out["clean"] is True


def test_blast_radius_invalid_policy_returns_error():
    out = pc.blast_radius({"name": "bad",
                           "match": {"command_regex": "["}}, [])
    assert out["ok"] is False
    assert "invalid policy" in out["error"]


# ── the tier: basis ─────────────────────────────────────────────────────────

_EXISTING_GATE = {"name": "gate-rm-rf",
                  "match": {"tool": "exec", "command_regex": r"rm\s+-rf"},
                  "action": "require_approval"}
_CANDIDATE = {"name": "auto-tmp-cleanup", "auto_approve": True,
              "match": {"tool": "exec",
                        "command_regex": r"rm\s+-rf\s+/tmp"},
              "action": "require_approval"}


def test_basis_clean_for_narrow_covered_policy():
    basis = pc.auto_approval_basis(
        _CANDIDATE, [_EXISTING_GATE], _history(matching=2, other=98))
    assert basis["checks_clean"] is True, basis["reasons"]
    assert basis["replay"]["scanned_tool_calls"] == 100
    assert basis["replay"]["matches"] == 2
    assert basis["replay"]["by_tool"] == {"exec": 2}
    assert basis["blast_radius"]["new_surface"]["tools"] == []


def test_basis_blocked_by_new_surface():
    candidate = {"name": "auto-api-fetch", "auto_approve": True,
                 "match": {"tool": "exec",
                           "command_regex": r"curl\s+https://api\.example\.com"},
                 "action": "require_approval"}
    rows = _history(matching=2, other=98,
                    match_cmd="curl https://api.example.com/v1")
    basis = pc.auto_approval_basis(candidate, [_EXISTING_GATE], rows)
    assert basis["checks_clean"] is False
    assert any("covers surface" in r for r in basis["reasons"])


def test_basis_blocked_without_history():
    basis = pc.auto_approval_basis(_CANDIDATE, [_EXISTING_GATE], [])
    assert basis["checks_clean"] is False
    assert any("no historical tool calls" in r for r in basis["reasons"])


def test_basis_blocked_by_broad_match_rate():
    candidate = {"name": "auto-git", "auto_approve": True,
                 "match": {"tool": "exec", "command_regex": r"git\s+"},
                 "action": "require_approval"}
    existing = [{"name": "gate-git",
                 "match": {"tool": "exec", "command_regex": r"git\s+"},
                 "action": "require_approval"}]
    rows = []
    for i in range(50):
        rows.append(_row(f"g{i}", "claude_code:s1", "2026-06-01T00:00:00Z",
                         [("Bash", {"command": "git status"})],
                         flavor="claude"))
    for i in range(50):
        rows.append(_row(f"l{i}", "claude_code:s1", "2026-06-01T00:00:00Z",
                         [("Bash", {"command": "ls"})], flavor="claude"))
    basis = pc.auto_approval_basis(candidate, existing, rows)
    assert basis["checks_clean"] is False
    assert any("ceiling" in r for r in basis["reasons"])


# ── the tier: evaluation and the record ─────────────────────────────────────

def test_evaluate_clean_writes_audited_record():
    verdict = pc.evaluate_auto_approval(
        [_EXISTING_GATE, _CANDIDATE], "Bash",
        {"command": "rm -rf /tmp/scratch"}, _history(matching=2, other=98),
        session_id="claude_code:s1")
    assert verdict is not None
    assert verdict["auto_approved"] is True
    record = verdict["record"]
    assert record["status"] == "auto_approved"
    assert record["requestor_session_id"] == "claude_code:s1"
    assert "blast radius clean" in record["decision_reason"]
    assert "replay over 100" in record["decision_reason"]
    auto = record["args"]["_cm_auto"]
    assert auto["auto"] is True
    assert auto["policy"] == "auto-tmp-cleanup"
    assert auto["policy_id"] == verdict["basis"]["policy_id"]
    assert auto["blast_radius"]["clean"] is True
    assert auto["replay"]["matches"] == 2


def test_evaluate_matched_but_dirty_defers_with_reasons():
    verdict = pc.evaluate_auto_approval(
        [_EXISTING_GATE, _CANDIDATE], "Bash",
        {"command": "rm -rf /tmp/scratch"}, [],
        session_id="claude_code:s1")
    assert verdict is not None
    assert verdict["auto_approved"] is False
    assert verdict["record"] is None
    assert verdict["basis"]["reasons"]


def test_evaluate_ignores_policies_that_do_not_opt_in():
    plain = {"name": "gate-tmp",
             "match": {"tool": "exec",
                       "command_regex": r"rm\s+-rf\s+/tmp"},
             "action": "require_approval"}
    verdict = pc.evaluate_auto_approval(
        [plain], "Bash", {"command": "rm -rf /tmp/scratch"},
        _history(matching=2, other=98))
    assert verdict is None


def test_evaluate_no_match_returns_none():
    verdict = pc.evaluate_auto_approval(
        [_EXISTING_GATE, _CANDIDATE], "Bash", {"command": "ls -la"},
        _history(matching=2, other=98))
    assert verdict is None


# ── the record lands in a real store with its basis intact ──────────────────

@pytest.fixture
def real_store(tmp_path, monkeypatch):
    # The lint job names this file but does not install duckdb; the
    # store test runs where the dependency exists (moat-tests names
    # the file too) and skips, never errors, where it does not.
    pytest.importorskip("duckdb")
    monkeypatch.setenv("CLAWMETRY_LOCAL_STORE_PATH",
                       str(tmp_path / "checks.duckdb"))
    monkeypatch.setenv("CLAWMETRY_LOCAL_FLUSH_SECS", "0.05")
    monkeypatch.setenv("CLAWMETRY_LOCAL_FLUSH_BATCH", "1")
    sys.modules.pop("clawmetry.local_store", None)
    import clawmetry.local_store as ls
    importlib.reload(ls)
    ls.mark_writer_owner()
    store = ls.get_store()
    yield store
    try:
        store.close()
    except Exception:
        pass


def test_record_round_trips_through_the_store(real_store):
    verdict = pc.evaluate_auto_approval(
        [_EXISTING_GATE, _CANDIDATE], "Bash",
        {"command": "rm -rf /tmp/scratch"}, _history(matching=2, other=98),
        session_id="claude_code:s1")
    assert verdict["auto_approved"] is True
    assert pc.record_auto_approval(verdict["record"], store=real_store)
    rows = real_store.query_approvals(status="auto_approved", limit=10)
    mine = [r for r in rows if r["id"] == verdict["record"]["id"]]
    assert len(mine) == 1
    row = mine[0]
    assert row["decision_reason"] == verdict["record"]["decision_reason"]
    auto = row["args"]["_cm_auto"]
    assert auto["policy"] == "auto-tmp-cleanup"
    assert auto["replay"]["matches"] == 2
    assert auto["blast_radius"]["new_surface"]["hosts"] == []
