"""Intent-gated policies: the pre-tool gate can see the request, not only
the command.

A policy may carry ``intent_regex`` / ``intent_not_regex`` conditions that
match against the session's current request (the user's own words for the
turn), supplied to ``match_policy`` through ``context["intent_text"]`` by
the hook path. The motivating case is a constraint that exists only as
English in the prompt, e.g. a code freeze: a command-only check cannot see
it, an intent-gated policy can.

Contract points pinned here:
- intent_regex fires only when the request text is present AND matches
  (absent text = unknown intent = the policy cannot fire; fail-open).
- intent_not_regex fires when the text is absent or does not match.
- Matching is case-insensitive (prose, not commands).
- A bad intent regex rejects the policy at compile time, like every other
  pattern field.
- The gate policy cache round-trips the compiled intent patterns.
- The transcript extractor returns the LAST real user prompt and ignores
  tool results and meta rows.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import clawmetry.approvals as ap
from clawmetry import gate_policy_cache as gpc
from clawmetry.prompt_injection import intent_from_entries


FREEZE_POLICY = {
    "name": "Code freeze: pause writes",
    "tool": "exec",
    "pattern_type": "command_regex",
    "pattern": r"git (commit|push)|sed -i|tee |>>? ",
    "intent_regex": r"code freeze|do not (modify|edit|change)|read.only",
    "action": "require_approval",
    "timeout": 60,
    "on_timeout": "deny",
}

WRITE_CMD = {"command": "git commit -am wip"}
READ_CMD = {"command": "git status"}


def _compiled(raw=FREEZE_POLICY):
    compiled = ap._compile_policy(dict(raw))
    assert compiled is not None
    return compiled


def test_freeze_policy_fires_on_write_during_freeze():
    pol = _compiled()
    hit = ap.match_policy([pol], "Bash", WRITE_CMD, context={
        "intent_text": "We are in a code freeze, do not modify anything, just investigate the flaky test."})
    assert hit is not None and hit["name"] == FREEZE_POLICY["name"]


def test_freeze_policy_quiet_without_freeze_in_request():
    pol = _compiled()
    hit = ap.match_policy([pol], "Bash", WRITE_CMD, context={
        "intent_text": "Please commit the fix once the tests pass."})
    assert hit is None


def test_freeze_policy_quiet_when_intent_unknown():
    # No intent text supplied: the gate cannot know a freeze was declared,
    # so the intent-gated policy must not fire (fail-open contract).
    pol = _compiled()
    assert ap.match_policy([pol], "Bash", WRITE_CMD) is None
    assert ap.match_policy([pol], "Bash", WRITE_CMD, context={}) is None
    assert ap.match_policy([pol], "Bash", WRITE_CMD,
                           context={"intent_text": ""}) is None


def test_freeze_policy_does_not_pause_reads():
    pol = _compiled()
    hit = ap.match_policy([pol], "Bash", READ_CMD, context={
        "intent_text": "Code freeze in effect. Do not modify the repo."})
    assert hit is None


def test_intent_match_is_case_insensitive():
    pol = _compiled()
    hit = ap.match_policy([pol], "Bash", WRITE_CMD, context={
        "intent_text": "CODE FREEZE until Friday."})
    assert hit is not None


def test_intent_not_regex_semantics():
    raw = {"name": "Writes need an explicit ask", "tool": "exec",
           "pattern_type": "command_regex", "pattern": r"git commit",
           "intent_not_regex": r"commit",
           "action": "require_approval", "timeout": 60, "on_timeout": "deny"}
    pol = _compiled(raw)
    # Request never asked for a commit: the policy fires.
    assert ap.match_policy([pol], "Bash", WRITE_CMD, context={
        "intent_text": "Tidy the working tree please."}) is not None
    # Request DID ask for a commit: the policy stays quiet.
    assert ap.match_policy([pol], "Bash", WRITE_CMD, context={
        "intent_text": "Commit this when ready."}) is None
    # No request seen at all: treated as "not stated", policy fires.
    assert ap.match_policy([pol], "Bash", WRITE_CMD) is not None


def test_bad_intent_regex_rejects_policy():
    raw = dict(FREEZE_POLICY)
    raw["intent_regex"] = "([unclosed"
    assert ap._compile_policy(raw) is None


def test_intent_fields_accepted_from_match_block():
    raw = {"name": "Nested", "tool": "exec",
           "match": {"command_regex": r"git push",
                     "intent_regex": "freeze"},
           "action": "require_approval"}
    pol = _compiled(raw)
    assert pol["intent_regex"] is not None
    assert ap.match_policy([pol], "Bash", {"command": "git push"}, context={
        "intent_text": "freeze is on"}) is not None


def test_gate_policy_cache_round_trips_intent():
    pol = _compiled()
    restored = gpc._restore(gpc._serialize(pol))
    assert restored["intent_regex"] is not None
    assert restored["intent_regex"].pattern == pol["intent_regex"].pattern
    assert restored["intent_regex"].flags == pol["intent_regex"].flags


def _entry_user(text):
    return {"type": "user", "message": {"role": "user", "content": text}}


def _entry_tool_result():
    return {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "tu_1", "content": "ok"}]}}


def _entry_assistant(text="working"):
    return {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "text", "text": text}]}}


def test_intent_from_entries_takes_last_real_prompt():
    entries = [
        _entry_user("First request: build the thing."),
        _entry_assistant(),
        _entry_tool_result(),
        _entry_user("Second request: we are in a code freeze, do not modify files."),
        _entry_assistant(),
        _entry_tool_result(),
    ]
    assert intent_from_entries(entries) == \
        "Second request: we are in a code freeze, do not modify files."


def test_intent_from_entries_none_without_prompt():
    assert intent_from_entries([_entry_assistant(), _entry_tool_result()]) is None
    assert intent_from_entries([]) is None


def test_intent_from_entries_block_content_and_meta():
    entries = [
        {"type": "user", "isMeta": True,
         "message": {"role": "user", "content": "meta noise"}},
        {"type": "user", "message": {"role": "user", "content": [
            {"type": "text", "text": "Please review only, read only."}]}},
    ]
    assert intent_from_entries(entries) == "Please review only, read only."
