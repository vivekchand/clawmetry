"""The intent record (REQ-EVD-INT-002).

Intent-gated policies fail open when the session's request text is
unavailable: enforcement is unchanged, but the evaluation must not pass
silently. ``policy_intent.intent_status`` names the state, and the
pre-tool hook handler records it: an ``intent_unknown`` audit event for
the call, and a ``_cm_intent`` stamp in any approval row the call parks.
When the request text is present, neither record claims blindness.
"""
from __future__ import annotations

import os
import sys

import pytest
from flask import Flask

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import clawmetry.approvals as ap  # noqa: E402
from clawmetry.policy_intent import intent_status  # noqa: E402

FREEZE = {
    "name": "Code freeze: pause writes",
    "tool": "exec",
    "pattern_type": "command_regex",
    "pattern": r"git (commit|push)",
    "intent_regex": r"code freeze|do not (modify|edit|change)",
    "action": "require_approval",
    "timeout": 60,
    "on_timeout": "deny",
}
NO_COMMIT_UNLESS_ASKED = {
    "name": "Pause commits unless asked",
    "tool": "exec",
    "pattern_type": "command_regex",
    "pattern": r"git commit",
    "intent_not_regex": r"commit",
    "action": "require_approval",
    "timeout": 60,
    "on_timeout": "deny",
}
PLAIN = {
    "name": "Pause all commits",
    "tool": "exec",
    "pattern_type": "command_regex",
    "pattern": r"git commit",
    "action": "require_approval",
    "timeout": 60,
    "on_timeout": "deny",
}


def _compiled(raw):
    compiled = ap._compile_policy(dict(raw))
    assert compiled is not None
    return compiled


# ── intent_status unit behaviour ────────────────────────────────────────────

def test_status_not_applicable_without_intent_conditions():
    assert intent_status(_compiled(PLAIN), None) == "not_applicable"
    assert intent_status(_compiled(PLAIN),
                         {"intent_text": "anything"}) == "not_applicable"


def test_status_unknown_when_text_absent_or_empty():
    pol = _compiled(FREEZE)
    assert intent_status(pol, None) == "unknown"
    assert intent_status(pol, {}) == "unknown"
    assert intent_status(pol, {"intent_text": ""}) == "unknown"
    assert intent_status(pol, {"intent_text": 42}) == "unknown"


def test_status_known_when_text_present():
    pol = _compiled(FREEZE)
    assert intent_status(pol, {"intent_text": "Code freeze is on"}) == "known"


# ── hook handler records ────────────────────────────────────────────────────

@pytest.fixture
def hook_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    import clawmetry.audit as audit_mod
    import clawmetry.entitlements as ent
    import routes.hooks as rh

    audits: list = []
    writes: list = []
    monkeypatch.setattr(
        audit_mod, "audit_event",
        lambda *a, **k: audits.append((a, k)))

    class _Ent:
        source = "test"

        @staticmethod
        def allows_feature(_name):
            return True

    monkeypatch.setattr(ent, "get_entitlement", lambda force=False: _Ent())
    monkeypatch.setattr(rh, "_ls_write",
                        lambda method, **kw: writes.append((method, kw)) or True)
    monkeypatch.setattr(rh, "_ls_read", lambda method, **kw: None)
    monkeypatch.setattr(rh, "_page_human", lambda approval: None)
    monkeypatch.setattr(rh, "_wait_on_row",
                        lambda *a, **k: rh._decided("allow", "test stub"))
    from routes.hooks import bp_hooks
    app = Flask(__name__)
    app.register_blueprint(bp_hooks)
    return app.test_client(), audits, writes, monkeypatch


def _post(client, **over):
    body = {"tool_name": "Bash", "tool_input": {"command": "git commit -am wip"},
            "session_id": "s1", "cwd": "/tmp", "tool_use_id": "tu1"}
    body.update(over)
    return client.post("/api/hooks/claude-code/pretooluse", json=body)


def _intent_audits(audits):
    return [k for _a, k in audits
            if k.get("result") == "intent_unknown"]


def test_hook_records_intent_unknown_when_policy_cannot_fire(hook_env):
    client, audits, _writes, monkeypatch = hook_env
    monkeypatch.setattr(ap, "load_policies",
                        lambda *a, **k: [_compiled(FREEZE)])
    resp = _post(client)  # no intent_text in the body
    # Enforcement is unchanged: no policy matched, native permissions apply.
    assert resp.get_json()["status"] == "no_op"
    hits = _intent_audits(audits)
    assert len(hits) == 1
    assert hits[0]["metadata"]["policies"] == [FREEZE["name"]]
    assert hits[0]["metadata"]["matched_policy"] is None


def test_hook_records_nothing_when_intent_is_known(hook_env):
    client, audits, _writes, monkeypatch = hook_env
    monkeypatch.setattr(ap, "load_policies",
                        lambda *a, **k: [_compiled(FREEZE)])
    resp = _post(client, intent_text="Please commit the fix once tests pass.")
    assert resp.get_json()["status"] == "no_op"
    assert _intent_audits(audits) == []


def test_parked_row_carries_the_intent_stamp(hook_env):
    client, audits, writes, monkeypatch = hook_env
    monkeypatch.setattr(ap, "load_policies",
                        lambda *a, **k: [_compiled(NO_COMMIT_UNLESS_ASKED)])
    resp = _post(client)  # no intent_text: the not-regex policy still fires
    assert resp.get_json()["status"] == "decided"
    parked = [kw["approval"] for method, kw in writes
              if method == "ingest_approval"]
    assert len(parked) == 1
    assert parked[0]["args"]["_cm_intent"] == {
        "status": "unknown", "policies": [NO_COMMIT_UNLESS_ASKED["name"]]}
    assert len(_intent_audits(audits)) == 1
